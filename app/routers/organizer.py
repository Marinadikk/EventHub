from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError
from app.db.session import get_db
from app.dependencies.auth import require_roles
from app.models.booking import Booking, BookingStatus
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.schemas.booking import BookingWithUserOut
from app.schemas.event import EventListItem
from app.services import booking_service, event_service

router = APIRouter(prefix="/organizer", tags=["organizer"])


@router.get("/events", response_model=list[EventListItem])
def list_my_events(
    organizer_id: UUID | None = None,
    status: EventStatus | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> list[Event]:
    return event_service.list_organizer_events(
        db, user, organizer_id=organizer_id, status=status, limit=limit, offset=offset
    )


@router.get("/events/{event_id}/bookings", response_model=list[BookingWithUserOut])
def list_event_bookings(
    event_id: UUID,
    status: BookingStatus | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> list[Booking]:
    event = event_service.get_event(db, event_id)
    # Ownership enforced server-side: organizers only see their own
    # events' bookings; admins see any.
    if user.role != UserRole.ADMIN and event.organizer_id != user.id:
        raise ForbiddenError("You can only view bookings for your own events")
    return booking_service.list_event_bookings(
        db, event, status=status, limit=limit, offset=offset
    )
