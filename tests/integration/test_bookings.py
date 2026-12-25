"""Integration tests for booking creation and reads (Phase 4).

Run against real PostgreSQL (see tests/conftest.py).
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.booking import Booking, BookingStatus
from app.models.booking_status_history import BookingStatusHistory
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.services import event_service, user_service
from app.utils.security import create_access_token

API = "/api/v1"


def make_user(db: Session, role: UserRole = UserRole.USER) -> User:
    return user_service.create_user(
        db,
        email=f"{role.value}-{uuid4().hex[:8]}@example.com",
        password="password123",
        full_name=f"{role.value.title()} User",
        role=role,
    )


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}


def future_event(db: Session, owner: User, **kw) -> Event:
    """Create + publish an event directly via services (bypasses API)."""
    from app.schemas.event import EventCreate

    start = kw.pop("starts_at", datetime.now(UTC) + timedelta(days=30))
    data = EventCreate(
        title=kw.pop("title", "Test Event"),
        description="desc",
        venue="Venue",
        city="City",
        starts_at=start,
        ends_at=start + timedelta(hours=3),
        ticket_capacity=kw.pop("ticket_capacity", 10),
        **kw,
    )
    event = event_service.create_event(db, data=data, organizer=owner)
    event_service.set_event_status(
        db, event=event, user=owner, target=EventStatus.PUBLISHED
    )
    return event_service.get_event(db, event.id)


# ---------- creation ----------


async def test_create_booking_success(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)

    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 3},
        headers=bearer(user),
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "pending"
    assert body["quantity"] == 3
    assert body["event"]["id"] == str(event.id)
    assert "user_id" not in body and "password" not in resp.text

    expires = datetime.fromisoformat(body["expires_at"])
    delta = expires - datetime.now(UTC)
    assert timedelta(minutes=14) < delta < timedelta(minutes=16)

    db.expire_all()
    refreshed = db.get(Event, event.id)
    assert refreshed.available_tickets == 7

    booking = db.scalar(select(Booking).where(Booking.id == body["id"]))
    assert booking.user_id == user.id
    history = db.scalars(
        select(BookingStatusHistory).where(
            BookingStatusHistory.booking_id == booking.id
        )
    ).all()
    assert len(history) == 1
    assert history[0].old_status is None
    assert history[0].new_status == BookingStatus.PENDING


async def test_create_booking_any_authenticated_role(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    admin = make_user(db, UserRole.ADMIN)
    org2 = make_user(db, UserRole.ORGANIZER)
    event = future_event(db, owner, ticket_capacity=10)
    for actor in (admin, org2):
        resp = await client.post(
            f"{API}/bookings",
            json={"event_id": str(event.id), "quantity": 1},
            headers=bearer(actor),
        )
        assert resp.status_code == 201


async def test_create_booking_anonymous_rejected(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    event = future_event(db, owner)
    resp = await client.post(
        f"{API}/bookings", json={"event_id": str(event.id), "quantity": 1}
    )
    assert resp.status_code == 401


async def test_quantity_must_be_positive(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner)
    for qty in (0, -3):
        resp = await client.post(
            f"{API}/bookings",
            json={"event_id": str(event.id), "quantity": qty},
            headers=bearer(user),
        )
        assert resp.status_code == 422


async def test_book_draft_event_rejected(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    # Create but do NOT publish.
    from app.schemas.event import EventCreate

    start = datetime.now(UTC) + timedelta(days=10)
    event = event_service.create_event(
        db,
        data=EventCreate(
            title="Draft", description="d", venue="v", city="c",
            starts_at=start, ends_at=start + timedelta(hours=1),
            ticket_capacity=5,
        ),
        organizer=owner,
    )
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 1},
        headers=bearer(user),
    )
    assert resp.status_code == 409


async def test_book_started_event_rejected(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    start = datetime.now(UTC) - timedelta(days=1)
    event = future_event(db, owner, starts_at=start)
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 1},
        headers=bearer(user),
    )
    assert resp.status_code == 409


async def test_insufficient_tickets(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=2)
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 3},
        headers=bearer(user),
    )
    assert resp.status_code == 409
    db.expire_all()
    assert db.get(Event, event.id).available_tickets == 2
    count = db.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 0


async def test_nonexistent_event_404(client: AsyncClient, db: Session):
    user = make_user(db)
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(uuid4()), "quantity": 1},
        headers=bearer(user),
    )
    assert resp.status_code == 404


async def test_client_cannot_supply_user_id(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    other = make_user(db)
    event = future_event(db, owner)
    resp = await client.post(
        f"{API}/bookings",
        json={
            "event_id": str(event.id),
            "quantity": 1,
            "user_id": str(other.id),
        },
        headers=bearer(user),
    )
    assert resp.status_code == 201
    booking = db.scalar(select(Booking).where(Booking.id == resp.json()["id"]))
    assert booking.user_id == user.id


# ---------- reads ----------


async def test_list_my_bookings(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    other = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)
    for qty in (1, 2):
        await client.post(
            f"{API}/bookings",
            json={"event_id": str(event.id), "quantity": qty},
            headers=bearer(user),
        )
    await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 1},
        headers=bearer(other),
    )

    resp = await client.get(f"{API}/bookings/my", headers=bearer(user))
    assert resp.status_code == 200
    assert len(resp.json()) == 2
    assert all(b["quantity"] in (1, 2) for b in resp.json())

    resp_other = await client.get(f"{API}/bookings/my", headers=bearer(other))
    assert len(resp_other.json()) == 1


async def test_list_my_bookings_status_filter(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)
    await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 1},
        headers=bearer(user),
    )
    resp = await client.get(
        f"{API}/bookings/my", params={"status": "confirmed"}, headers=bearer(user)
    )
    assert resp.json() == []


async def test_get_booking_visibility(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    stranger = make_user(db)
    admin = make_user(db, UserRole.ADMIN)
    event = future_event(db, owner)
    resp = await client.post(
        f"{API}/bookings",
        json={"event_id": str(event.id), "quantity": 1},
        headers=bearer(user),
    )
    booking_id = resp.json()["id"]

    assert (
        await client.get(f"{API}/bookings/{booking_id}", headers=bearer(user))
    ).status_code == 200
    # Event organizer may view bookings for their event.
    assert (
        await client.get(f"{API}/bookings/{booking_id}", headers=bearer(owner))
    ).status_code == 200
    assert (
        await client.get(f"{API}/bookings/{booking_id}", headers=bearer(admin))
    ).status_code == 200
    # Unrelated user gets 404 (existence not leaked).
    assert (
        await client.get(f"{API}/bookings/{booking_id}", headers=bearer(stranger))
    ).status_code == 404
    assert (await client.get(f"{API}/bookings/{uuid4()}", headers=bearer(user))).status_code == 404


async def test_my_bookings_anonymous_rejected(client: AsyncClient):
    assert (await client.get(f"{API}/bookings/my")).status_code == 401
