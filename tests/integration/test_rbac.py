"""Role-based access control tests.

`require_roles` is exercised through a minimal FastAPI app that mounts
protected probe endpoints — the same dependency future event/booking/admin
routers will use.
"""

from collections.abc import Iterator

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy.orm import Session

from app.core.exceptions import DomainError
from app.db.session import get_db
from app.dependencies.auth import get_current_user, require_roles
from app.models.user import User, UserRole
from app.services import user_service
from app.utils.security import create_access_token

API = "/api/v1"


@pytest.fixture
def role_app(db: Session) -> FastAPI:
    test_app = FastAPI()

    @test_app.exception_handler(DomainError)
    def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=headers,
        )

    @test_app.get("/admin-only")
    def admin_only(user: User = Depends(require_roles(UserRole.ADMIN))):
        return {"ok": True, "role": user.role.value}

    @test_app.get("/organizer-or-admin")
    def organizer_or_admin(user: User = Depends(require_roles(UserRole.ORGANIZER, UserRole.ADMIN))):
        return {"ok": True, "role": user.role.value}

    @test_app.get("/any-authenticated")
    def any_auth(user: User = Depends(get_current_user)):
        return {"ok": True, "role": user.role.value}

    def override_get_db() -> Iterator[Session]:
        yield db

    test_app.dependency_overrides[get_db] = override_get_db
    return test_app


@pytest.fixture
async def role_client(role_app: FastAPI) -> AsyncClient:
    async with AsyncClient(
        transport=ASGITransport(app=role_app), base_url="http://test"
    ) as c:
        yield c


def make_user(db: Session, role: UserRole, email: str | None = None) -> User:
    return user_service.create_user(
        db,
        email=email or f"{role.value}-{id(object())}@example.com",
        password="password123",
        full_name=f"{role.value.title()} User",
        role=role,
    )


def bearer(user: User) -> dict[str, str]:
    # Token role claim intentionally mirrors what login would issue; the
    # dependency must still consult the DB record.
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}


async def test_admin_endpoint_rejects_user(role_client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    resp = await role_client.get("/admin-only", headers=bearer(user))
    assert resp.status_code == 403


async def test_admin_endpoint_rejects_organizer(role_client: AsyncClient, db: Session):
    org = make_user(db, UserRole.ORGANIZER)
    resp = await role_client.get("/admin-only", headers=bearer(org))
    assert resp.status_code == 403


async def test_admin_endpoint_allows_admin(role_client: AsyncClient, db: Session):
    admin = make_user(db, UserRole.ADMIN)
    resp = await role_client.get("/admin-only", headers=bearer(admin))
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"


async def test_organizer_endpoint_matrix(role_client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    org = make_user(db, UserRole.ORGANIZER)
    admin = make_user(db, UserRole.ADMIN)

    assert (await role_client.get("/organizer-or-admin", headers=bearer(user))).status_code == 403
    assert (await role_client.get("/organizer-or-admin", headers=bearer(org))).status_code == 200
    assert (await role_client.get("/organizer-or-admin", headers=bearer(admin))).status_code == 200


async def test_any_authenticated_allows_all_roles(role_client: AsyncClient, db: Session):
    for role in UserRole:
        user = make_user(db, role)
        resp = await role_client.get("/any-authenticated", headers=bearer(user))
        assert resp.status_code == 200


async def test_role_check_uses_db_record_not_jwt(role_client: AsyncClient, db: Session):
    """A USER whose DB row was promoted to ADMIN passes an admin check even
    though the JWT still claims 'user'."""
    user = make_user(db, UserRole.USER)
    token = create_access_token(user.id, "user")
    user.role = UserRole.ADMIN
    db.commit()
    resp = await role_client.get(
        "/admin-only", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200


async def test_deactivated_user_rejected(role_client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    user.is_active = False
    db.commit()
    resp = await role_client.get("/any-authenticated", headers=bearer(user))
    assert resp.status_code == 403


async def test_deleted_user_rejected(role_client: AsyncClient, db: Session):
    user = make_user(db, UserRole.USER)
    db.delete(user)
    db.commit()
    resp = await role_client.get("/any-authenticated", headers=bearer(user))
    assert resp.status_code == 401


async def test_missing_and_malformed_tokens(role_client: AsyncClient):
    assert (await role_client.get("/admin-only")).status_code == 401
    assert (
        await role_client.get("/admin-only", headers={"Authorization": "Bearer xyz"})
    ).status_code == 401
