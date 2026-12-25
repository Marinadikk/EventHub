"""Integration tests for booking confirm/cancel/expire (Phase 5).

Run against real PostgreSQL (see tests/conftest.py).
"""

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.booking_status_history import BookingStatusHistory
from app.models.event import Event
from app.models.user import User, UserRole
from app.tasks.booking_tasks import expire_pending_bookings_sweep
from tests.integration.test_bookings import bearer, future_event, make_user

API = "/api/v1"


async def make_booking(client: AsyncClient, db: Session, user: User, qty: int = 1):
    owner = make_user(db, UserRole.ORGANIZER)
    event = future_event(db, owner, ticket_capacity=10)
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": qty},
        headers=bearer(user),
    )
    assert resp.status_code == 201
    return resp.json(), event


def backdate_expiry(db: Session, booking_id: str) -> None:
    booking = db.get(Booking, booking_id)
    booking.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.commit()


def available(db: Session, event_id) -> int:
    db.expire_all()
    return db.get(Event, event_id).available_tickets


def history(db: Session, booking_id: str) -> list[BookingStatusHistory]:
    return list(
        db.scalars(
            select(BookingStatusHistory)
            .where(BookingStatusHistory.booking_id == booking_id)
            .order_by(BookingStatusHistory.changed_at)
        )
    )


# ---------- confirm ----------


async def test_confirm_success(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user, qty=2)

    resp = await client.post(
        f"{API}/bookings/{body['id']}/confirm", headers=bearer(user)
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "confirmed"
    assert resp.json()["confirmed_at"] is not None
    # Tickets stay deducted — confirmation does not touch inventory.
    assert available(db, event.id) == 8

    rows = history(db, body["id"])
    assert [r.new_status for r in rows] == [
        BookingStatus.PENDING,
        BookingStatus.CONFIRMED,
    ]


async def test_confirm_after_expiry_rejected(client: AsyncClient, db: Session):
    user = make_user(db)
    body, _ = await make_booking(client, db, user)
    backdate_expiry(db, body["id"])

    resp = await client.post(
        f"{API}/bookings/{body['id']}/confirm", headers=bearer(user)
    )
    assert resp.status_code == 409
    assert db.get(Booking, body["id"]).status == BookingStatus.PENDING


async def test_confirm_twice_rejected(client: AsyncClient, db: Session):
    user = make_user(db)
    body, _ = await make_booking(client, db, user)
    url = f"{API}/bookings/{body['id']}/confirm"
    assert (await client.post(url, headers=bearer(user))).status_code == 200
    assert (await client.post(url, headers=bearer(user))).status_code == 409


async def test_confirm_cancelled_rejected(client: AsyncClient, db: Session):
    user = make_user(db)
    body, _ = await make_booking(client, db, user)
    await client.post(f"{API}/bookings/{body['id']}/cancel", headers=bearer(user))
    resp = await client.post(
        f"{API}/bookings/{body['id']}/confirm", headers=bearer(user)
    )
    assert resp.status_code == 409


async def test_confirm_non_owner_404(client: AsyncClient, db: Session):
    user = make_user(db)
    stranger = make_user(db)
    body, _ = await make_booking(client, db, user)
    resp = await client.post(
        f"{API}/bookings/{body['id']}/confirm", headers=bearer(stranger)
    )
    assert resp.status_code == 404


# ---------- cancel ----------


async def test_cancel_releases_tickets(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user, qty=3)

    resp = await client.post(
        f"{API}/bookings/{body['id']}/cancel", headers=bearer(user)
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "cancelled"
    assert available(db, event.id) == 10

    rows = history(db, body["id"])
    assert [r.new_status for r in rows] == [
        BookingStatus.PENDING,
        BookingStatus.CANCELLED,
    ]


async def test_double_cancel_rejected(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    url = f"{API}/bookings/{body['id']}/cancel"
    assert (await client.post(url, headers=bearer(user))).status_code == 200
    assert (await client.post(url, headers=bearer(user))).status_code == 409
    # Tickets released exactly once.
    assert available(db, event.id) == 10


async def test_cancel_expired_pending_still_works(client: AsyncClient, db: Session):
    """If the sweep hasn't run yet, a user can still cancel an overdue
    pending booking and release tickets."""
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    backdate_expiry(db, body["id"])

    resp = await client.post(
        f"{API}/bookings/{body['id']}/cancel", headers=bearer(user)
    )
    assert resp.status_code == 200
    assert available(db, event.id) == 10


async def test_cancel_non_owner_404(client: AsyncClient, db: Session):
    user = make_user(db)
    stranger = make_user(db)
    body, _ = await make_booking(client, db, user)
    resp = await client.post(
        f"{API}/bookings/{body['id']}/cancel", headers=bearer(stranger)
    )
    assert resp.status_code == 404


# ---------- expiration sweep ----------


async def test_sweep_expires_overdue_pending(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user, qty=2)
    backdate_expiry(db, body["id"])

    counts = expire_pending_bookings_sweep(db)
    assert counts["expired"] == 1

    booking = db.get(Booking, body["id"])
    assert booking.status == BookingStatus.EXPIRED
    assert available(db, event.id) == 10
    rows = history(db, body["id"])
    assert rows[-1].new_status == BookingStatus.EXPIRED


async def test_sweep_ignores_future_pending(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    assert expire_pending_bookings_sweep(db)["expired"] == 0
    assert db.get(Booking, body["id"]).status == BookingStatus.PENDING
    assert available(db, event.id) == 9


async def test_sweep_never_touches_confirmed(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    await client.post(f"{API}/bookings/{body['id']}/confirm", headers=bearer(user))
    backdate_expiry(db, body["id"])

    assert expire_pending_bookings_sweep(db)["expired"] == 0
    booking = db.get(Booking, body["id"])
    assert booking.status == BookingStatus.CONFIRMED
    assert available(db, event.id) == 9  # confirmed tickets stay sold


async def test_sweep_never_touches_cancelled(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    await client.post(f"{API}/bookings/{body['id']}/cancel", headers=bearer(user))
    backdate_expiry(db, body["id"])

    assert expire_pending_bookings_sweep(db)["expired"] == 0
    assert db.get(Booking, body["id"]).status == BookingStatus.CANCELLED
    assert available(db, event.id) == 10


async def test_sweep_idempotent(client: AsyncClient, db: Session):
    user = make_user(db)
    body, event = await make_booking(client, db, user)
    backdate_expiry(db, body["id"])

    assert expire_pending_bookings_sweep(db)["expired"] == 1
    assert expire_pending_bookings_sweep(db)["expired"] == 0
    assert available(db, event.id) == 10
    terminal = [
        r for r in history(db, body["id"]) if r.new_status == BookingStatus.EXPIRED
    ]
    assert len(terminal) == 1


async def test_expired_booking_cannot_be_confirmed_after_sweep(
    client: AsyncClient, db: Session
):
    user = make_user(db)
    body, _ = await make_booking(client, db, user)
    backdate_expiry(db, body["id"])
    expire_pending_bookings_sweep(db)

    resp = await client.post(
        f"{API}/bookings/{body['id']}/confirm", headers=bearer(user)
    )
    assert resp.status_code == 409
