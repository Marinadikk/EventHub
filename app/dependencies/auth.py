from collections.abc import Callable
from uuid import UUID

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, ForbiddenError
from app.db.session import get_db
from app.models.user import User, UserRole
from app.services import user_service
from app.utils.security import TOKEN_TYPE_ACCESS, decode_token

# HTTPBearer renders as a proper `bearerAuth` scheme in OpenAPI.
bearer_scheme = HTTPBearer(
    auto_error=False, scheme_name="bearerAuth", bearerFormat="JWT"
)


def _resolve_user(token: str, db: Session) -> User:
    try:
        payload = decode_token(token)
    except jwt.PyJWTError as exc:
        raise AuthenticationError("Invalid or expired token") from exc

    if payload.get("type") != TOKEN_TYPE_ACCESS:
        raise AuthenticationError("Invalid token type")

    sub = payload.get("sub")
    if not isinstance(sub, str):
        raise AuthenticationError("Invalid token subject")
    try:
        user_id = UUID(sub)
    except ValueError as exc:
        raise AuthenticationError("Invalid token subject") from exc

    user = user_service.get_user_by_id(db, user_id)
    if user is None:
        raise AuthenticationError("User not found")
    if not user.is_active:
        raise ForbiddenError("Account is deactivated")
    return user


def _credentials_token(
    credentials: HTTPAuthorizationCredentials | None,
) -> str | None:
    return credentials.credentials if credentials else None


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    token = _credentials_token(credentials)
    if token is None:
        raise AuthenticationError("Missing bearer token")
    return _resolve_user(token, db)


def get_current_user_optional(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    """Like get_current_user but returns None for anonymous requests.

    Used by public endpoints that expose extra data to authenticated users
    (e.g. draft-event visibility for their organizer)."""
    token = _credentials_token(credentials)
    if token is None:
        return None
    try:
        return _resolve_user(token, db)
    except AuthenticationError:
        return None


def require_roles(*roles: UserRole) -> Callable[[User], User]:
    """Dependency factory: allow only users whose DB role is in `roles`."""

    allowed = set(roles)

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise ForbiddenError("Insufficient permissions")
        return user

    return checker
