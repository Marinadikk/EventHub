from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.dependencies.auth import get_current_user
from app.dependencies.rate_limit import auth_rate_limit
from app.models.user import User
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
)
from app.schemas.user import UserOut
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/register",
    status_code=201,
    response_model=AuthResponse,
    dependencies=[Depends(auth_rate_limit)],
)
def register(data: RegisterRequest, db: Session = Depends(get_db)) -> AuthResponse:
    return auth_service.register(
        db, email=data.email, password=data.password, full_name=data.full_name
    )


@router.post("/login", response_model=AuthResponse, dependencies=[Depends(auth_rate_limit)])
def login(data: LoginRequest, db: Session = Depends(get_db)) -> AuthResponse:
    return auth_service.authenticate(
        db, email=data.email, password=data.password
    )


@router.post("/refresh", response_model=TokenResponse, dependencies=[Depends(auth_rate_limit)])
def refresh(data: RefreshRequest, db: Session = Depends(get_db)) -> TokenResponse:
    return auth_service.refresh(db, refresh_token=data.refresh_token)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)) -> User:
    return user
