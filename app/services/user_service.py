from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError
from app.models.user import User, UserRole
from app.utils.security import hash_password


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_id(db: Session, user_id: UUID) -> User | None:
    return db.get(User, user_id)


def get_user_by_email(db: Session, email: str) -> User | None:
    stmt = select(User).where(User.email == normalize_email(email))
    return db.scalar(stmt)


def create_user(
    db: Session,
    *,
    email: str,
    password: str,
    full_name: str,
    role: UserRole = UserRole.USER,
) -> User:
    normalized = normalize_email(email)
    if get_user_by_email(db, normalized) is not None:
        raise ConflictError("Email is already registered")

    user = User(
        email=normalized,
        password_hash=hash_password(password),
        full_name=full_name.strip(),
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def list_users(
    db: Session,
    *,
    role: UserRole | None = None,
    is_active: bool | None = None,
    limit: int = 20,
    offset: int = 0,
) -> list[User]:
    stmt = select(User)
    if role is not None:
        stmt = stmt.where(User.role == role)
    if is_active is not None:
        stmt = stmt.where(User.is_active == is_active)
    stmt = stmt.order_by(User.created_at.desc(), User.id.asc())
    stmt = stmt.limit(limit).offset(offset)
    return list(db.scalars(stmt))


def _count_active_admins_locked(db: Session) -> int:
    """Count active admins while holding row locks on them, so two
    concurrent demotions cannot both observe count > 1 and leave zero
    admins."""
    admin_ids = db.scalars(
        select(User.id)
        .where(User.role == UserRole.ADMIN, User.is_active.is_(True))
        .with_for_update()
    ).all()
    return len(admin_ids)


def change_role(db: Session, *, target: User, new_role: UserRole, actor: User) -> User:
    """Admin role management with safety guards.

    - An admin cannot change their own role (prevents accidental lockout).
    - The last active admin cannot be demoted.
    - Role changes apply to deactivated users too; deactivation itself is
      managed separately and always blocks authentication regardless of
      role.
    """
    if target.id == actor.id:
        raise ConflictError("You cannot change your own role")
    if (
        target.role == UserRole.ADMIN
        and new_role != UserRole.ADMIN
        and _count_active_admins_locked(db) <= 1
    ):
        raise ConflictError("Cannot demote the last active administrator")
    target.role = new_role
    db.commit()
    db.refresh(target)
    return target
