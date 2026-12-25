from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.models.booking import Booking, BookingStatus
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.schemas.event import EventCreate, EventUpdate
from app.services import category_service


def _with_relations(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(
        selectinload(Event.category),
        selectinload(Event.organizer),
    )


def get_event(db: Session, event_id: UUID) -> Event:
    stmt = _with_relations(select(Event).where(Event.id == event_id))
    event: Event | None = db.scalar(stmt)
    if event is None:
        raise NotFoundError("Event not found")
    return event


def list_published_events(
    db: Session,
    *,
    q: str | None = None,
    category_id: UUID | None = None,
    city: str | None = None,
    starts_after: datetime | None = None,
    starts_before: datetime | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[Event]:
    stmt = _with_relations(select(Event).where(Event.status == EventStatus.PUBLISHED))
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Event.title.ilike(pattern),
                Event.description.ilike(pattern),
            )
        )
    if category_id is not None:
        stmt = stmt.where(Event.category_id == category_id)
    if city:
        stmt = stmt.where(Event.city.ilike(f"%{city.strip()}%"))
    if starts_after is not None:
        stmt = stmt.where(Event.starts_at >= starts_after)
    if starts_before is not None:
        stmt = stmt.where(Event.starts_at <= starts_before)
    # Stable ordering: soonest first, id as deterministic tiebreaker.
    stmt = stmt.order_by(Event.starts_at.asc(), Event.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def list_organizer_events(
    db: Session,
    user: User,
    *,
    organizer_id: UUID | None = None,
    status: EventStatus | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[Event]:
    """Organizers see their own events (all statuses). Admins may filter
    by organizer_id or see everything."""
    stmt = _with_relations(select(Event))
    if user.role != UserRole.ADMIN:
        stmt = stmt.where(Event.organizer_id == user.id)
    elif organizer_id is not None:
        stmt = stmt.where(Event.organizer_id == organizer_id)
    if status is not None:
        stmt = stmt.where(Event.status == status)
    stmt = stmt.order_by(Event.created_at.desc(), Event.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def _ensure_category_exists(db: Session, category_id: UUID | None) -> None:
    if category_id is not None:
        category_service.get_category(db, category_id)


def create_event(db: Session, *, data: EventCreate, organizer: User) -> Event:
    _ensure_category_exists(db, data.category_id)
    event = Event(
        title=data.title.strip(),
        description=data.description.strip(),
        venue=data.venue.strip(),
        city=data.city.strip(),
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        ticket_capacity=data.ticket_capacity,
        available_tickets=data.ticket_capacity,
        status=EventStatus.DRAFT,
        organizer_id=organizer.id,
        category_id=data.category_id,
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return get_event(db, event.id)


def _check_write_access(user: User, event: Event) -> None:
    if user.role == UserRole.ADMIN:
        return
    if event.organizer_id != user.id:
        raise ForbiddenError("You can only manage your own events")


def _ensure_editable(event: Event) -> None:
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("Cancelled events cannot be modified")


def update_event(db: Session, *, event: Event, data: EventUpdate, user: User) -> Event:
    _check_write_access(user, event)
    _ensure_editable(event)

    # Lock the event row so capacity edits serialize with concurrent
    # booking creation (which also takes FOR UPDATE on this row).
    event = _lock_event_row(db, event.id)

    _ensure_category_exists(db, data.category_id)

    starts_at = data.starts_at if data.starts_at is not None else event.starts_at
    ends_at = data.ends_at if data.ends_at is not None else event.ends_at
    if ends_at <= starts_at:
        raise ConflictError("ends_at must be after starts_at")

    # A published event with live reservations cannot be moved into the
    # past — pending/confirmed bookings would become unbookable/unconfirmable.
    if (
        data.starts_at is not None
        and event.status == EventStatus.PUBLISHED
        and starts_at <= datetime.now(UTC)
    ):
        active_bookings = db.scalar(
            select(func.count(Booking.id)).where(
                Booking.event_id == event.id,
                Booking.status.in_(
                    [BookingStatus.PENDING, BookingStatus.CONFIRMED]
                ),
            )
        )
        if active_bookings:
            raise ConflictError(
                "Cannot move a published event with active bookings into the past"
            )

    sold = event.ticket_capacity - event.available_tickets
    if data.ticket_capacity is not None:
        if data.ticket_capacity < sold:
            raise ConflictError(
                "ticket_capacity cannot be less than already-booked tickets"
            )
        # Keep available = capacity - sold so the CHECK constraints hold.
        event.available_tickets = data.ticket_capacity - sold
        event.ticket_capacity = data.ticket_capacity

    for field in (
        "title",
        "description",
        "venue",
        "city",
        "starts_at",
        "ends_at",
        "category_id",
    ):
        value = getattr(data, field)
        if value is not None:
            setattr(event, field, value.strip() if isinstance(value, str) else value)

    db.commit()
    db.refresh(event)
    return get_event(db, event.id)


def _lock_event_row(db: Session, event_id: UUID) -> Event:
    """Re-fetch the event under SELECT ... FOR UPDATE so mutations serialize
    with booking creation (which locks the same row)."""
    locked: Event | None = db.scalar(
        select(Event).where(Event.id == event_id).with_for_update()
    )
    if locked is None:
        raise NotFoundError("Event not found")
    return locked


def delete_event(db: Session, *, event: Event, user: User) -> None:
    _check_write_access(user, event)
    _ensure_editable(event)
    # Lock the event row: a concurrent booking creation holds the same
    # lock, so the booking recount below cannot miss an in-flight insert.
    locked = _lock_event_row(db, event.id)
    booking_count = db.scalar(
        select(func.count(Booking.id)).where(Booking.event_id == locked.id)
    )
    if booking_count:
        raise ConflictError(
            "Event has bookings and cannot be deleted; unpublish it instead"
        )
    db.delete(locked)
    db.commit()


def set_event_status(
    db: Session, *, event: Event, user: User, target: EventStatus
) -> Event:
    _check_write_access(user, event)
    if event.status == EventStatus.CANCELLED:
        raise ConflictError("Cancelled events cannot be modified")
    if event.status == target:
        raise ConflictError(f"Event is already {target.value}")
    # Take the same row lock as booking creation so a status flip cannot
    # interleave with an in-flight reservation on this event.
    locked = _lock_event_row(db, event.id)
    locked.status = target
    db.commit()
    db.refresh(locked)
    return get_event(db, locked.id)
