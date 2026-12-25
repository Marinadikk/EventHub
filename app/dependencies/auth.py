from collections.abc import Callable
from uuid import UUID

import jwt
from fastapi import Depends
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.orm import Session

from app.core.exceptions import AuthenticationError, ForbiddenError
from app.db.session import get_db
from app.models.user import User, UserRole
from app.services import user_service
from app.utils.security import TOKEN_TYPE_ACCESS, decode_token

# tokenUrl points at the login endpoint for OpenAPI/docs purposes; the
# actual login accepts JSON, clients still send `Authorization: Bearer`.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    if token is None:
        raise AuthenticationError("Missing bearer token")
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


def require_roles(*roles: UserRole) -> Callable[[User], User]:
    """Dependency factory: allow only users whose DB role is in `roles`."""

    allowed = set(roles)

    def checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed:
            raise ForbiddenError("Insufficient permissions")
        return user

    return checker
