"""Concurrency tests — real PostgreSQL, independent sessions per request.

These tests do NOT use the shared `db` fixture session: each HTTP request
gets its own SQLAlchemy session/connection via a get_db override backed by
TestingSessionLocal, so requests genuinely contend on row locks. Seed data
is committed and cleaned up explicitly.
"""

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.main import app
from app.models.booking import Booking, BookingStatus
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.schemas.event import EventCreate
from app.services import event_service, user_service
from app.utils.security import create_access_token
from tests.conftest import TestingSessionLocal

API = "/api/v1"


@pytest.fixture
async def conv_client() -> Iterator[AsyncClient]:
    """Client where every request opens a brand-new DB session."""

    def override_get_db() -> Iterator[Session]:
        session = TestingSessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def env() -> Iterator[dict]:
    """Committed seed data: organizer, N booker users, one published event.

    Everything is deleted on teardown so the shared test DB stays clean.
    """
    session = TestingSessionLocal()
    stamp = datetime.now().timestamp()
    organizer = user_service.create_user(
        session,
        email=f"org-{stamp}@example.com",
        password="password123",
        full_name="Organizer",
        role=UserRole.ORGANIZER,
    )
    bookers = [
        user_service.create_user(
            session,
            email=f"booker-{i}-{stamp}@example.com",
            password="password123",
            full_name=f"Booker {i}",
        )
        for i in range(6)
    ]
    start = datetime.now(UTC) + timedelta(days=30)
    event = event_service.create_event(
        session,
        data=EventCreate(
            title="Race Event",
            description="d",
            venue="v",
            city="c",
            starts_at=start,
            ends_at=start + timedelta(hours=2),
            ticket_capacity=1,  # overridden per test below
        ),
        organizer=organizer,
    )
    event_service.set_event_status(
        session, event=event, user=organizer, target=EventStatus.PUBLISHED
    )
    yield {
        "session": session,
        "organizer": organizer,
        "bookers": bookers,
        "event": event,
    }
    # Teardown: bookings (history cascades), event, then users.
    from app.models.booking_status_history import BookingStatusHistory

    booking_ids = select(Booking.id).where(Booking.event_id == event.id)
    session.query(BookingStatusHistory).filter(
        BookingStatusHistory.booking_id.in_(booking_ids)
    ).delete(synchronize_session=False)
    session.query(Booking).filter(Booking.event_id == event.id).delete(
        synchronize_session=False
    )
    session.query(Event).filter(Event.id == event.id).delete(
        synchronize_session=False
    )
    session.query(User).filter(
        User.id.in_([u.id for u in bookers] + [organizer.id])
    ).delete(synchronize_session=False)
    session.commit()
    session.close()


def set_capacity(session: Session, event_id, capacity: int) -> None:
    event = session.get(Event, event_id)
    event.ticket_capacity = capacity
    event.available_tickets = capacity
    session.commit()


def token(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}


async def book(conv_client: AsyncClient, user: User, event_id, qty: int):
    return await conv_client.post(
        f"{API}/bookings",
        json={"event_id": str(event_id), "quantity": qty},
        headers=token(user),
    )


async def test_last_ticket_race(env, conv_client):
    """Two users, one ticket: exactly one booking wins."""
    set_capacity(env["session"], env["event"].id, 1)
    u1, u2 = env["bookers"][0], env["bookers"][1]

    r1, r2 = await asyncio.gather(
        book(conv_client, u1, env["event"].id, 1),
        book(conv_client, u2, env["event"].id, 1),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 0
    count = s.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 1
    s.close()


async def test_multiple_bidders_limited_inventory(env, conv_client):
    """5 tickets, 6 users x 1 ticket: exactly 5 succeed."""
    set_capacity(env["session"], env["event"].id, 5)
    results = await asyncio.gather(
        *[book(conv_client, u, env["event"].id, 1) for u in env["bookers"]]
    )
    codes = sorted(r.status_code for r in results)
    assert codes.count(201) == 5
    assert codes.count(409) == 1

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 0
    assert event.ticket_capacity - event.available_tickets == 5
    total_qty = s.scalar(
        select(func.coalesce(func.sum(Booking.quantity), 0)).where(
            Booking.event_id == event.id,
            Booking.status == BookingStatus.PENDING,
        )
    )
    assert total_qty == 5
    s.close()


async def test_combined_quantities_cannot_exceed(env, conv_client):
    """3 tickets; user A wants 2, user B wants 2 -> only one wins."""
    set_capacity(env["session"], env["event"].id, 3)
    u1, u2 = env["bookers"][0], env["bookers"][1]
    r1, r2 = await asyncio.gather(
        book(conv_client, u1, env["event"].id, 2),
        book(conv_client, u2, env["event"].id, 2),
    )
    assert sorted([r1.status_code, r2.status_code]) == [201, 409]

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 1
    s.close()


async def test_inventory_never_negative_under_surge(env, conv_client):
    """10 simultaneous requests for 4 tickets: exactly 4 succeed."""
    set_capacity(env["session"], env["event"].id, 4)
    users = env["bookers"] * 2  # 12 attempts
    results = await asyncio.gather(
        *[book(conv_client, u, env["event"].id, 1) for u in users]
    )
    assert sum(1 for r in results if r.status_code == 201) == 4

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 0
    assert event.available_tickets >= 0
    s.close()


async def test_unpublished_event_rejects_all(env, conv_client):
    """Draft event: every concurrent booking fails, inventory untouched."""
    # Reset event back to draft.
    env["session"].get(Event, env["event"].id).status = EventStatus.DRAFT
    env["session"].commit()
    set_capacity(env["session"], env["event"].id, 5)

    results = await asyncio.gather(
        *[book(conv_client, u, env["event"].id, 1) for u in env["bookers"][:3]]
    )
    assert all(r.status_code == 409 for r in results)

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 5
    count = s.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 0
    s.close()


async def test_started_event_rejects_all(env, conv_client):
    """Event whose starts_at is in the past cannot be booked."""
    event = env["session"].get(Event, env["event"].id)
    event.starts_at = datetime.now(UTC) - timedelta(hours=1)
    env["session"].commit()
    set_capacity(env["session"], env["event"].id, 5)

    results = await asyncio.gather(
        *[book(conv_client, u, env["event"].id, 1) for u in env["bookers"][:3]]
    )
    assert all(r.status_code == 409 for r in results)

    s = TestingSessionLocal()
    assert s.get(Event, env["event"].id).available_tickets == 5
    s.close()


async def test_duplicate_submissions_do_not_oversell(env, conv_client):
    """Same user fires 8 identical requests for 3 tickets."""
    set_capacity(env["session"], env["event"].id, 3)
    user = env["bookers"][0]
    results = await asyncio.gather(
        *[book(conv_client, user, env["event"].id, 1) for _ in range(8)]
    )
    assert sum(1 for r in results if r.status_code == 201) == 3
    assert sum(1 for r in results if r.status_code == 409) == 5

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 0
    count = s.scalar(
        select(func.count(Booking.id)).where(
            Booking.event_id == event.id,
            Booking.user_id == user.id,
        )
    )
    assert count == 3
    s.close()


async def test_failed_booking_rolls_back_inventory(env, conv_client):
    """An over-quantity request leaves inventory and booking table untouched."""
    set_capacity(env["session"], env["event"].id, 2)
    user = env["bookers"][0]
    resp = await book(conv_client, user, env["event"].id, 5)
    assert resp.status_code == 409

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 2
    count = s.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 0
    s.close()


# ---------------------------------------------------------------------------
# Phase 5: lifecycle races (confirm / cancel / expire)
# ---------------------------------------------------------------------------

from app.tasks.booking_tasks import expire_pending_bookings_sweep


def run_sweep() -> int:
    """Run the expiration sweep on its own independent session (worker sim)."""
    s = TestingSessionLocal()
    try:
        return expire_pending_bookings_sweep(s)["expired"]
    finally:
        s.close()


async def make_pending(conv_client, env, user, qty: int = 1) -> dict:
    resp = await book(conv_client, user, env["event"].id, qty)
    assert resp.status_code == 201, resp.text
    return resp.json()


def expire_booking_row(session: Session, booking_id) -> None:
    b = session.get(Booking, booking_id)
    b.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    session.commit()


def terminal_transitions(session: Session, booking_id) -> int:
    from app.models.booking_status_history import BookingStatusHistory

    return session.scalar(
        select(func.count(BookingStatusHistory.id)).where(
            BookingStatusHistory.booking_id == booking_id,
            BookingStatusHistory.new_status.in_(
                [BookingStatus.CONFIRMED, BookingStatus.CANCELLED, BookingStatus.EXPIRED]
            ),
        )
    )


async def test_cancel_vs_expire_race(env, conv_client):
    """Expired pending booking: user cancel and worker sweep race.
    Exactly one transition wins; tickets released exactly once."""
    set_capacity(env["session"], env["event"].id, 5)
    user = env["bookers"][0]
    booking = await make_pending(conv_client, env, user, qty=2)
    expire_booking_row(env["session"], booking["id"])

    await asyncio.gather(
        conv_client.post(
            f"{API}/bookings/{booking['id']}/cancel", headers=token(user)
        ),
        asyncio.to_thread(run_sweep),
    )

    s = TestingSessionLocal()
    final = s.get(Booking, booking["id"])
    event = s.get(Event, env["event"].id)
    # Exactly one of cancel/expire won; inventory fully restored either way.
    assert final.status in (BookingStatus.CANCELLED, BookingStatus.EXPIRED)
    assert event.available_tickets == 5
    assert terminal_transitions(s, booking["id"]) == 1
    s.close()

    # A later sweep must not change anything.
    assert await asyncio.to_thread(run_sweep) == 0
    s = TestingSessionLocal()
    assert s.get(Event, env["event"].id).available_tickets == 5
    s.close()


async def test_confirm_vs_cancel_race(env, conv_client):
    """Same user confirms and cancels simultaneously: one wins."""
    set_capacity(env["session"], env["event"].id, 5)
    user = env["bookers"][0]
    booking = await make_pending(conv_client, env, user, qty=2)

    confirm_resp, cancel_resp = await asyncio.gather(
        conv_client.post(
            f"{API}/bookings/{booking['id']}/confirm", headers=token(user)
        ),
        conv_client.post(
            f"{API}/bookings/{booking['id']}/cancel", headers=token(user)
        ),
    )
    codes = sorted([confirm_resp.status_code, cancel_resp.status_code])
    assert codes == [200, 409]

    s = TestingSessionLocal()
    final = s.get(Booking, booking["id"])
    event = s.get(Event, env["event"].id)
    if final.status == BookingStatus.CONFIRMED:
        assert event.available_tickets == 3  # stays deducted
    else:
        assert final.status == BookingStatus.CANCELLED
        assert event.available_tickets == 5  # released once
    assert terminal_transitions(s, booking["id"]) == 1
    s.close()


async def test_confirm_expired_booking_always_rejected(env, conv_client):
    """Once expires_at passes, confirm loses to expiration by design —
    even when fired concurrently with the sweep."""
    set_capacity(env["session"], env["event"].id, 5)
    user = env["bookers"][0]
    booking = await make_pending(conv_client, env, user)
    expire_booking_row(env["session"], booking["id"])

    confirm_resp, _ = await asyncio.gather(
        conv_client.post(
            f"{API}/bookings/{booking['id']}/confirm", headers=token(user)
        ),
        asyncio.to_thread(run_sweep),
    )
    assert confirm_resp.status_code == 409

    # The concurrent sweep may have skipped the booking while confirm held
    # its row lock (SKIP LOCKED by design); the next sweep expires it.
    for _ in range(3):
        if await asyncio.to_thread(run_sweep):
            break

    s = TestingSessionLocal()
    assert s.get(Booking, booking["id"]).status == BookingStatus.EXPIRED
    assert s.get(Event, env["event"].id).available_tickets == 5
    s.close()


async def test_sweep_skips_locked_booking(env, conv_client):
    """SKIP LOCKED: a booking row locked by another transaction is not
    expired by the sweep — the sweep never blocks user operations."""
    set_capacity(env["session"], env["event"].id, 5)
    user = env["bookers"][0]
    booking = await make_pending(conv_client, env, user)
    expire_booking_row(env["session"], booking["id"])

    # Session A holds the booking row lock (simulates an in-flight
    # confirm/cancel transaction).
    lock_session = TestingSessionLocal()
    locked = lock_session.scalar(
        select(Booking).where(Booking.id == booking["id"]).with_for_update()
    )
    assert locked is not None

    # Sweep on another session must skip it, not wait.
    assert await asyncio.to_thread(run_sweep) == 0
    s = TestingSessionLocal()
    assert s.get(Booking, booking["id"]).status == BookingStatus.PENDING
    s.close()

    # Release the lock; next sweep expires it normally.
    lock_session.rollback()
    lock_session.close()
    assert await asyncio.to_thread(run_sweep) == 1
    s = TestingSessionLocal()
    assert s.get(Booking, booking["id"]).status == BookingStatus.EXPIRED
    s.close()


async def test_multiple_workers_no_double_release(env, conv_client):
    """Two sweep workers running concurrently expire each booking once."""
    set_capacity(env["session"], env["event"].id, 10)
    bookings = [
        await make_pending(conv_client, env, env["bookers"][i], qty=1)
        for i in range(4)
    ]
    for b in bookings:
        expire_booking_row(env["session"], b["id"])

    results = await asyncio.gather(
        asyncio.to_thread(run_sweep), asyncio.to_thread(run_sweep)
    )
    assert sum(results) == 4  # each booking expired exactly once total

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 10
    for b in bookings:
        assert terminal_transitions(s, b["id"]) == 1
    s.close()


async def test_sweep_retry_is_idempotent(env, conv_client):
    """Re-running the sweep (worker retry / duplicate delivery) is a no-op."""
    set_capacity(env["session"], env["event"].id, 5)
    booking = await make_pending(conv_client, env, env["bookers"][0])
    expire_booking_row(env["session"], booking["id"])

    assert await asyncio.to_thread(run_sweep) == 1
    assert await asyncio.to_thread(run_sweep) == 0
    assert await asyncio.to_thread(run_sweep) == 0

    s = TestingSessionLocal()
    assert s.get(Event, env["event"].id).available_tickets == 5
    assert terminal_transitions(s, booking["id"]) == 1
    s.close()


async def test_concurrent_same_idempotency_key(env, conv_client):
    """Two simultaneous requests with the same Idempotency-Key produce
    exactly one booking and one inventory decrement; both clients get the
    same booking id back."""
    set_capacity(env["session"], env["event"].id, 5)
    user = env["bookers"][0]
    key = f"conc-{datetime.now().timestamp()}"

    async def keyed_book():
        return await conv_client.post(
            f"{API}/bookings",
            json={"event_id": str(env["event"].id), "quantity": 2},
            headers={**token(user), "Idempotency-Key": key},
        )

    r1, r2 = await asyncio.gather(keyed_book(), keyed_book())
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    assert event.available_tickets == 3  # decremented exactly once
    count = s.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 1
    s.close()


async def test_delete_event_vs_booking_race(env, conv_client):
    """DELETE /events/{id} and POST /bookings serialize on the event row
    lock. Exactly one ordering wins: either the booking commits first and
    the delete is rejected (409), or the delete commits first and the
    booking gets 404. No 500s, no booking left referencing a deleted event.
    """
    set_capacity(env["session"], env["event"].id, 5)

    book_resp, delete_resp = await asyncio.gather(
        book(conv_client, env["bookers"][0], env["event"].id, 1),
        conv_client.delete(
            f"{API}/events/{env['event'].id}", headers=token(env["organizer"])
        ),
    )

    assert book_resp.status_code in (201, 404)
    assert delete_resp.status_code in (204, 409)
    # The two outcomes must be consistent with a single serialization.
    assert not (book_resp.status_code == 201 and delete_resp.status_code == 204)

    s = TestingSessionLocal()
    event = s.get(Event, env["event"].id)
    booking_count = s.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == env["event"].id)
    )
    if event is None:
        assert booking_count == 0
    else:
        assert booking_count == (1 if book_resp.status_code == 201 else 0)
    s.close()
