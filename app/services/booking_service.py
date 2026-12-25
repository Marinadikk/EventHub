"""Booking creation and read operations.

Concurrency strategy (docs/technical-decisions.md):
- `create_booking` locks the event row with SELECT ... FOR UPDATE, so all
  reservations for one event serialize on that row.
- Status transitions (confirm/cancel/expire, Phase 5) will lock the
  booking row and use conditional UPDATEs so tickets are released once.
"""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.exceptions import (
    BookingStateError,
    ConflictError,
    InsufficientTicketsError,
    NotFoundError,
)
from app.models.booking import Booking, BookingStatus
from app.models.booking_status_history import BookingStatusHistory
from app.models.event import Event, EventStatus
from app.models.idempotency_key import IdempotencyKey
from app.models.user import User, UserRole
from app.schemas.booking import BookingCreate, BookingOut


def _booking_with_event(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(selectinload(Booking.event), selectinload(Booking.user))


IDEMPOTENCY_OPERATION = "create_booking"


def _request_fingerprint(data: BookingCreate) -> str:
    canonical = json.dumps(
        {"event_id": str(data.event_id), "quantity": data.quantity},
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _find_idempotency_record(
    db: Session, *, user: User, key: str
) -> IdempotencyKey | None:
    return db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == user.id,
            IdempotencyKey.operation == IDEMPOTENCY_OPERATION,
            IdempotencyKey.key == key,
        )
    )


def _idempotent_replay(record: IdempotencyKey) -> dict[str, Any]:
    return {"status_code": record.response_status, "body": record.response_body}


def create_booking(
    db: Session,
    *,
    user: User,
    data: BookingCreate,
    idempotency_key: str | None = None,
) -> Booking | dict[str, Any]:
    """Create a PENDING booking.

    Returns the Booking on success, or a replay dict
    ``{"status_code", "body"}`` when an Idempotency-Key replay applies.
    The idempotency record is written in the same transaction as the
    booking, so a replay can never observe a booking without its record
    or vice versa."""
    settings = get_settings()
    fingerprint = _request_fingerprint(data)

    if idempotency_key:
        existing = _find_idempotency_record(db, user=user, key=idempotency_key)
        if existing is not None:
            if existing.expires_at <= datetime.now(UTC):
                db.delete(existing)
                db.flush()
            elif existing.request_hash != fingerprint:
                raise ConflictError(
                    "Idempotency-Key was already used with a different request"
                )
            else:
                return _idempotent_replay(existing)

    # Lock the event row: all concurrent bookings for this event queue here.
    event: Event | None = db.scalar(
        select(Event).where(Event.id == data.event_id).with_for_update()
    )
    if event is None:
        raise NotFoundError("Event not found")
    if event.status != EventStatus.PUBLISHED:
        raise ConflictError("Event is not open for booking")
    now = datetime.now(UTC)
    if event.starts_at <= now:
        raise ConflictError("Event has already started")
    if data.quantity > event.available_tickets:
        raise InsufficientTicketsError(
            f"Only {event.available_tickets} tickets available"
        )

    event.available_tickets -= data.quantity

    booking = Booking(
        user_id=user.id,
        event_id=event.id,
        quantity=data.quantity,
        status=BookingStatus.PENDING,
        expires_at=now + timedelta(minutes=settings.booking_expiration_minutes),
    )
    db.add(booking)
    db.flush()  # populate booking.id
    db.add(
        BookingStatusHistory(
            booking_id=booking.id,
            old_status=None,
            new_status=BookingStatus.PENDING,
        )
    )

    response_body: dict[str, Any] | None = None
    if idempotency_key:
        # Serialize the response now (same transaction) so a replay returns
        # the original result even if the booking's status changes later.
        response_body = BookingOut.model_validate(booking).model_dump(mode="json")
        db.add(
            IdempotencyKey(
                user_id=user.id,
                operation=IDEMPOTENCY_OPERATION,
                key=idempotency_key,
                request_hash=fingerprint,
                response_status=201,
                response_body=response_body,
                expires_at=now + timedelta(hours=settings.idempotency_key_ttl_hours),
            )
        )

    try:
        db.commit()
    except IntegrityError:
        # A concurrent request with the same Idempotency-Key won the race:
        # our booking + decrement roll back, and we replay the winner's
        # stored response.
        db.rollback()
        if idempotency_key:
            winner = _find_idempotency_record(db, user=user, key=idempotency_key)
            if winner is not None and winner.request_hash == fingerprint:
                return _idempotent_replay(winner)
        raise

    return get_booking(db, booking.id)


def list_my_bookings(
    db: Session,
    user: User,
    *,
    status: BookingStatus | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[Booking]:
    stmt = _booking_with_event(select(Booking).where(Booking.user_id == user.id))
    if status is not None:
        stmt = stmt.where(Booking.status == status)
    stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def _booking_with_user(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(selectinload(Booking.user), selectinload(Booking.event))


def list_event_bookings(
    db: Session,
    event: Event,
    *,
    status: BookingStatus | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[Booking]:
    """Bookings for one event — organizer/admin view (includes booker info)."""
    stmt = _booking_with_user(select(Booking).where(Booking.event_id == event.id))
    if status is not None:
        stmt = stmt.where(Booking.status == status)
    stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def list_all_bookings(
    db: Session,
    *,
    status: BookingStatus | None = None,
    event_id: UUID | None = None,
    user_id: UUID | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[Booking]:
    """Admin view: all bookings with optional filters."""
    stmt = _booking_with_user(select(Booking))
    if status is not None:
        stmt = stmt.where(Booking.status == status)
    if event_id is not None:
        stmt = stmt.where(Booking.event_id == event_id)
    if user_id is not None:
        stmt = stmt.where(Booking.user_id == user_id)
    stmt = stmt.order_by(Booking.created_at.desc(), Booking.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def get_booking(db: Session, booking_id: UUID) -> Booking:
    stmt = _booking_with_event(select(Booking).where(Booking.id == booking_id))
    booking: Booking | None = db.scalar(stmt)
    if booking is None:
        raise NotFoundError("Booking not found")
    return booking


def get_booking_for_user(db: Session, booking_id: UUID, user: User) -> Booking:
    """Owner, the event's organizer, or an admin may view a booking.
    Everyone else gets 404 so booking existence is not leaked."""
    booking = get_booking(db, booking_id)
    is_owner = booking.user_id == user.id
    is_event_organizer = booking.event.organizer_id == user.id
    if not (is_owner or is_event_organizer or user.role == UserRole.ADMIN):
        raise NotFoundError("Booking not found")
    return booking


# ---------------------------------------------------------------------------
# Lifecycle transitions (Phase 5)
#
# Locking order is always: booking row first, then event row. No operation
# ever locks an event row and then a booking row, so deadlocks between
# lifecycle paths are impossible. Booking creation and event PATCH lock the
# event row only and never touch booking rows.
# ---------------------------------------------------------------------------


def _lock_booking(
    db: Session, booking_id: UUID, *, skip_locked: bool = False
) -> Booking | None:
    stmt = select(Booking).where(Booking.id == booking_id).with_for_update(
        skip_locked=skip_locked
    )
    return db.scalar(stmt)


def _lock_event(db: Session, event_id: UUID) -> Event:
    event: Event | None = db.scalar(
        select(Event).where(Event.id == event_id).with_for_update()
    )
    if event is None:
        raise NotFoundError("Event not found")
    return event


def _record_transition(
    db: Session, booking: Booking, new_status: BookingStatus
) -> None:
    db.add(
        BookingStatusHistory(
            booking_id=booking.id,
            old_status=booking.status,
            new_status=new_status,
        )
    )


def _require_owner(booking: Booking, user: User) -> None:
    if booking.user_id != user.id:
        raise NotFoundError("Booking not found")


def confirm_booking(db: Session, *, booking_id: UUID, user: User) -> Booking:
    """PENDING -> CONFIRMED. Tickets stay deducted (already reserved)."""
    booking = _lock_booking(db, booking_id)
    if booking is None:
        raise NotFoundError("Booking not found")
    _require_owner(booking, user)
    if booking.status != BookingStatus.PENDING:
        raise BookingStateError("Only pending bookings can be confirmed")
    if booking.expires_at <= datetime.now(UTC):
        raise BookingStateError("Booking has expired")

    booking.status = BookingStatus.CONFIRMED
    booking.confirmed_at = datetime.now(UTC)
    _record_transition(db, booking, BookingStatus.CONFIRMED)
    db.commit()
    return get_booking(db, booking.id)


def cancel_booking(db: Session, *, booking_id: UUID, user: User) -> Booking:
    """PENDING -> CANCELLED. Releases reserved tickets exactly once."""
    booking = _lock_booking(db, booking_id)
    if booking is None:
        raise NotFoundError("Booking not found")
    _require_owner(booking, user)
    if booking.status != BookingStatus.PENDING:
        raise BookingStateError("Only pending bookings can be cancelled")

    _transition_to_terminal(db, booking, BookingStatus.CANCELLED)
    db.commit()
    return get_booking(db, booking.id)


def expire_booking(db: Session, booking_id: UUID) -> bool:
    """PENDING -> EXPIRED (worker path). Returns True if a transition
    happened. Uses SKIP LOCKED so a concurrent user confirm/cancel is
    never blocked; the loser is rechecked after the lock attempt."""
    booking = _lock_booking(db, booking_id, skip_locked=True)
    if booking is None:
        return False  # locked by another transaction or already gone
    if booking.status != BookingStatus.PENDING:
        db.commit()  # release the row lock; nothing to change
        return False

    _transition_to_terminal(db, booking, BookingStatus.EXPIRED)
    db.commit()
    return True


def _transition_to_terminal(
    db: Session, booking: Booking, target: BookingStatus
) -> None:
    """Shared release path for CANCELLED and EXPIRED: status + history +
    inventory release, all under the booking and event row locks."""
    booking.status = target
    _record_transition(db, booking, target)

    event = _lock_event(db, booking.event_id)
    event.available_tickets += booking.quantity
    # CHECK (available_tickets <= ticket_capacity) guarantees we can never
    # release more than was reserved.
