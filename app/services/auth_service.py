from uuid import UUID

import jwt
from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, ForbiddenError
from app.models.user import User
from app.schemas.auth import AuthResponse, TokenResponse
from app.schemas.user import UserOut
from app.services import user_service
from app.utils.security import (
    TOKEN_TYPE_REFRESH,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)

GENERIC_AUTH_ERROR = "Invalid email or password"


def issue_tokens(user: User) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user.id, user.role.value),
        refresh_token=create_refresh_token(user.id),
    )


def auth_response(user: User) -> AuthResponse:
    tokens = issue_tokens(user)
    return AuthResponse(user=UserOut.model_validate(user), **tokens.model_dump())


def register(db: Session, *, email: str, password: str, full_name: str) -> AuthResponse:
    user = user_service.create_user(
        db, email=email, password=password, full_name=full_name
    )
    return auth_response(user)


def authenticate(db: Session, *, email: str, password: str) -> AuthResponse:
    user = user_service.get_user_by_email(db, email)
    if user is None or not verify_password(password, user.password_hash):
        raise AuthenticationError(GENERIC_AUTH_ERROR)
    if not user.is_active:
        raise ForbiddenError("Account is deactivated")
    return auth_response(user)


def _decode_and_validate(token: str, expected_type: str) -> dict[str, object]:
    try:
        payload = decode_token(token)
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid or expired token") from exc
    if payload.get("type") != expected_type:
        raise AuthenticationError("Invalid token type")
    return payload


def refresh(db: Session, *, refresh_token: str) -> TokenResponse:
    payload = _decode_and_validate(refresh_token, TOKEN_TYPE_REFRESH)
    sub = payload.get("sub")
    if not isinstance(sub, str):
        raise AuthenticationError("Invalid or expired token")
    user = user_service.get_user_by_id(db, UUID(sub))
    if user is None or not user.is_active:
        raise AuthenticationError("Invalid or expired token")
    return issue_tokens(user)
