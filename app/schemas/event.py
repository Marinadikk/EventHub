from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.event import EventStatus


def _require_tz_aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValueError("Datetime must be timezone-aware")
    return value


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    description: str | None


class OrganizerBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: str


class _EventFields(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1)
    venue: str = Field(min_length=1, max_length=255)
    city: str = Field(min_length=1, max_length=120)
    starts_at: datetime
    ends_at: datetime
    ticket_capacity: int = Field(gt=0)
    category_id: UUID | None = None

    _check_tz = field_validator("starts_at", "ends_at")(_require_tz_aware)

    @model_validator(mode="after")
    def ends_after_starts(self) -> "_EventFields":
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be after starts_at")
        return self


class EventCreate(_EventFields):
    pass


class EventUpdate(BaseModel):
    """Partial update — every field optional; cross-field rules are
    enforced in the service once merged values are known."""

    title: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1)
    venue: str | None = Field(default=None, min_length=1, max_length=255)
    city: str | None = Field(default=None, min_length=1, max_length=120)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    ticket_capacity: int | None = Field(default=None, gt=0)
    category_id: UUID | None = None

    _check_tz = field_validator("starts_at", "ends_at")(
        lambda v: _require_tz_aware(v) if v is not None else v
    )


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    description: str
    venue: str
    city: str
    starts_at: datetime
    ends_at: datetime
    ticket_capacity: int
    available_tickets: int
    status: EventStatus
    category: CategoryOut | None
    organizer: OrganizerBrief
    created_at: datetime


class EventListItem(BaseModel):
    """Summary fields for list views — no description body."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    venue: str
    city: str
    starts_at: datetime
    ends_at: datetime
    ticket_capacity: int
    available_tickets: int
    status: EventStatus
    category: CategoryOut | None
