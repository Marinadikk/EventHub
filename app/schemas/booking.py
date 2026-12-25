from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.booking import BookingStatus


class BookingCreate(BaseModel):
    event_id: UUID
    quantity: int = Field(gt=0)


class EventBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    starts_at: datetime


class UserBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: str
    email: str


class BookingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event: EventBrief
    quantity: int
    status: BookingStatus
    expires_at: datetime
    confirmed_at: datetime | None
    created_at: datetime


class BookingWithUserOut(BookingOut):
    """Booking view for organizers/admins — includes the booker's identity."""

    user: UserBrief
