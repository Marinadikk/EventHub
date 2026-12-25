from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError
from app.db.session import get_db
from app.dependencies.auth import (
    get_current_user_optional,
    require_roles,
)
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.schemas.event import (
    EventCreate,
    EventListItem,
    EventOut,
    EventUpdate,
)
from app.services import event_service

router = APIRouter(prefix="/events", tags=["events"])


@router.get("", response_model=list[EventListItem])
def list_events(
    q: str | None = Query(default=None, max_length=255),
    category_id: UUID | None = None,
    city: str | None = Query(default=None, max_length=120),
    starts_after: datetime | None = None,
    starts_before: datetime | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[Event]:
    return event_service.list_published_events(
        db,
        q=q,
        category_id=category_id,
        city=city,
        starts_after=starts_after,
        starts_before=starts_before,
        limit=limit,
        offset=offset,
    )


@router.get("/{event_id}", response_model=EventOut)
def get_event(
    event_id: UUID,
    user: User | None = Depends(get_current_user_optional),
    db: Session = Depends(get_db),
) -> EventOut:
    event = event_service.get_event(db, event_id)
    if event.status != EventStatus.PUBLISHED:
        is_privileged = user is not None and (
            user.role == UserRole.ADMIN or event.organizer_id == user.id
        )
        if not is_privileged:
            raise ForbiddenError("Event is not published")
    return EventOut.model_validate(event)


@router.post("", status_code=201, response_model=EventOut)
def create_event(
    data: EventCreate,
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> EventOut:
    event = event_service.create_event(db, data=data, organizer=user)
    return EventOut.model_validate(event)


@router.patch("/{event_id}", response_model=EventOut)
def update_event(
    event_id: UUID,
    data: EventUpdate,
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> EventOut:
    event = event_service.get_event(db, event_id)
    updated = event_service.update_event(db, event=event, data=data, user=user)
    return EventOut.model_validate(updated)


@router.delete("/{event_id}", status_code=204)
def delete_event(
    event_id: UUID,
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> None:
    event = event_service.get_event(db, event_id)
    event_service.delete_event(db, event=event, user=user)


@router.post("/{event_id}/publish", response_model=EventOut)
def publish_event(
    event_id: UUID,
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> EventOut:
    event = event_service.get_event(db, event_id)
    updated = event_service.set_event_status(
        db, event=event, user=user, target=EventStatus.PUBLISHED
    )
    return EventOut.model_validate(updated)


@router.post("/{event_id}/unpublish", response_model=EventOut)
def unpublish_event(
    event_id: UUID,
    user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN)),
    db: Session = Depends(get_db),
) -> EventOut:
    event = event_service.get_event(db, event_id)
    updated = event_service.set_event_status(
        db, event=event, user=user, target=EventStatus.DRAFT
    )
    return EventOut.model_validate(updated)
