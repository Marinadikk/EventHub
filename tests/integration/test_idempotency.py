"""Integration tests for Idempotency-Key on POST /bookings (Phase 6).

Run against real PostgreSQL (see tests/conftest.py).
"""

from uuid import uuid4

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.booking import Booking
from app.models.event import Event
from app.models.idempotency_key import IdempotencyKey
from app.models.user import UserRole
from tests.integration.test_bookings import bearer, future_event, make_user

API = "/api/v1"


def post_booking(
    client: AsyncClient, user, event_id, qty: int, key: str | None = None
):
    headers = bearer(user)
    if key:
        headers["Idempotency-Key"] = key
    return client.post(
        f"{API}/bookings",
        json={"event_id": str(event_id), "quantity": qty},
        headers=headers,
    )


async def test_idempotent_replay_returns_same_booking(
    client: AsyncClient, db: Session
):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)
    key = f"key-{uuid4().hex}"

    r1 = await post_booking(client, user, event.id, 2, key)
    r2 = await post_booking(client, user, event.id, 2, key)
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]

    # Inventory decremented exactly once.
    db.expire_all()
    assert db.get(Event, event.id).available_tickets == 8
    count = db.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == event.id)
    )
    assert count == 1


async def test_same_key_different_payload_409(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)
    key = f"key-{uuid4().hex}"

    assert (await post_booking(client, user, event.id, 2, key)).status_code == 201
    resp = await post_booking(client, user, event.id, 3, key)
    assert resp.status_code == 409


async def test_different_users_same_key_independent(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    u1 = make_user(db)
    u2 = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)
    key = "shared-key"

    r1 = await post_booking(client, u1, event.id, 1, key)
    r2 = await post_booking(client, u2, event.id, 1, key)
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] != r2.json()["id"]


async def test_no_key_creates_separate_bookings(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner, ticket_capacity=10)

    r1 = await post_booking(client, user, event.id, 1)
    r2 = await post_booking(client, user, event.id, 1)
    assert r1.json()["id"] != r2.json()["id"]


async def test_idempotency_record_stored(client: AsyncClient, db: Session):
    owner = make_user(db, UserRole.ORGANIZER)
    user = make_user(db)
    event = future_event(db, owner)
    key = f"key-{uuid4().hex}"
    await post_booking(client, user, event.id, 1, key)

    record = db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user.id, IdempotencyKey.key == key
        )
    )
    assert record is not None
    assert record.operation == "create_booking"
    assert record.response_status == 201
    assert record.response_body["status"] == "pending"
    assert record.expires_at > record.created_at
