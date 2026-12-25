import json
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import booking_rate_limit
from app.models.booking import Booking, BookingStatus
from app.models.user import User
from app.schemas.booking import BookingCreate, BookingOut
from app.services import booking_service

router = APIRouter(prefix="/bookings", tags=["bookings"])


@router.post(
    "",
    status_code=201,
    response_model=BookingOut,
    dependencies=[Depends(booking_rate_limit)],
)
def create_booking(
    data: BookingCreate,
    idempotency_key: str | None = Header(default=None, max_length=255),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response | BookingOut:
    result = booking_service.create_booking(
        db, user=user, data=data, idempotency_key=idempotency_key
    )
    if isinstance(result, dict):
        # Idempotent replay: return the originally stored response verbatim.
        return Response(
            content=json.dumps(result["body"]),
            status_code=result["status_code"],
            media_type="application/json",
        )
    return BookingOut.model_validate(result)


@router.get("/my", response_model=list[BookingOut])
def list_my_bookings(
    status: BookingStatus | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[Booking]:
    return booking_service.list_my_bookings(
        db, user, status=status, limit=limit, offset=offset
    )


@router.get("/{booking_id}", response_model=BookingOut)
def get_booking(
    booking_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BookingOut:
    booking = booking_service.get_booking_for_user(db, booking_id, user)
    return BookingOut.model_validate(booking)


@router.post("/{booking_id}/confirm", response_model=BookingOut)
def confirm_booking(
    booking_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BookingOut:
    booking = booking_service.confirm_booking(db, booking_id=booking_id, user=user)
    return BookingOut.model_validate(booking)


@router.post("/{booking_id}/cancel", response_model=BookingOut)
def cancel_booking(
    booking_id: UUID,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> BookingOut:
    booking = booking_service.cancel_booking(db, booking_id=booking_id, user=user)
    return BookingOut.model_validate(booking)
