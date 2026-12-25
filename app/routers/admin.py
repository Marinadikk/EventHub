from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.db.session import get_db
from app.dependencies.auth import require_roles
from app.models.booking import Booking, BookingStatus
from app.models.user import User, UserRole
from app.schemas.booking import BookingWithUserOut
from app.schemas.user import UserOut, UserRoleUpdate
from app.services import booking_service, user_service

router = APIRouter(prefix="/admin", tags=["admin"])
admin_only = require_roles(UserRole.ADMIN)


@router.get("/users", response_model=list[UserOut])
def list_users(
    role: UserRole | None = None,
    is_active: bool | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[User]:
    return user_service.list_users(
        db, role=role, is_active=is_active, limit=limit, offset=offset
    )


@router.get("/users/{user_id}", response_model=UserOut)
def get_user(
    user_id: UUID,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
) -> User:
    target = user_service.get_user_by_id(db, user_id)
    if target is None:
        raise NotFoundError("User not found")
    return target


@router.patch("/users/{user_id}/role", response_model=UserOut)
def change_user_role(
    user_id: UUID,
    data: UserRoleUpdate,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
) -> User:
    target = user_service.get_user_by_id(db, user_id)
    if target is None:
        raise NotFoundError("User not found")
    return user_service.change_role(db, target=target, new_role=data.role, actor=user)


@router.get("/bookings", response_model=list[BookingWithUserOut])
def list_bookings(
    status: BookingStatus | None = None,
    event_id: UUID | None = None,
    user_id: UUID | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
) -> list[Booking]:
    return booking_service.list_all_bookings(
        db,
        status=status,
        event_id=event_id,
        user_id=user_id,
        limit=limit,
        offset=offset,
    )


@router.get("/bookings/{booking_id}", response_model=BookingWithUserOut)
def get_booking(
    booking_id: UUID,
    user: User = Depends(admin_only),
    db: Session = Depends(get_db),
) -> Booking:
    return booking_service.get_booking(db, booking_id)
