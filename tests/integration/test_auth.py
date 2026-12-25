"""Integration tests for registration, login, JWT and /auth/me.

Run against real PostgreSQL (see tests/conftest.py).
"""

import time
from uuid import uuid4

import jwt
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.user import User, UserRole
from app.utils.security import decode_token

API = "/api/v1"


def unique_email() -> str:
    return f"user-{uuid4().hex[:8]}@example.com"


async def register(
    client: AsyncClient,
    email: str | None = None,
    password: str = "password123",
    full_name: str = "Test User",
    **extra,
) -> dict:
    payload = {
        "email": email or unique_email(),
        "password": password,
        "full_name": full_name,
        **extra,
    }
    resp = await client.post(f"{API}/auth/register", json=payload)
    return resp


async def login(client: AsyncClient, email: str, password: str):
    return await client.post(
        f"{API}/auth/login", json={"email": email, "password": password}
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ---------- registration ----------


async def test_register_success(client: AsyncClient):
    resp = await register(client)
    assert resp.status_code == 201
    body = resp.json()
    assert body["user"]["role"] == "user"
    assert body["user"]["email"].startswith("user-")
    assert body["token_type"] == "bearer"
    assert body["access_token"] and body["refresh_token"]
    assert "password" not in body["user"]
    assert "password_hash" not in resp.text


async def test_register_normalizes_email(client: AsyncClient, db: Session):
    resp = await register(client, email="  MiXeD@Example.COM  ")
    assert resp.status_code == 201
    assert resp.json()["user"]["email"] == "mixed@example.com"
    stored = db.scalar(select(User).where(User.email == "mixed@example.com"))
    assert stored is not None


async def test_register_duplicate_email(client: AsyncClient):
    email = unique_email()
    assert (await register(client, email=email)).status_code == 201
    resp = await register(client, email=email.upper())
    assert resp.status_code == 409


async def test_register_rejects_invalid_email(client: AsyncClient):
    resp = await register(client, email="not-an-email")
    assert resp.status_code == 422


async def test_register_rejects_short_password(client: AsyncClient):
    resp = await register(client, password="short")
    assert resp.status_code == 422


async def test_register_ignores_client_supplied_role(client: AsyncClient, db: Session):
    resp = await register(client, role="admin", user_id=str(uuid4()))
    assert resp.status_code == 201
    assert resp.json()["user"]["role"] == "user"
    user = db.scalar(select(User).where(User.email == resp.json()["user"]["email"]))
    assert user.role == UserRole.USER


async def test_password_is_hashed_not_plaintext(client: AsyncClient, db: Session):
    password = "sup3r-secret-pass"
    resp = await register(client, password=password)
    assert resp.status_code == 201
    user = db.scalar(
        select(User).where(User.id == resp.json()["user"]["id"])
    )
    assert user.password_hash != password
    assert user.password_hash.startswith("$argon2")


# ---------- login ----------


async def test_login_success(client: AsyncClient):
    email = unique_email()
    await register(client, email=email, password="password123")
    resp = await login(client, email=email.upper(), password="password123")
    assert resp.status_code == 200
    assert resp.json()["access_token"]


async def test_login_wrong_password(client: AsyncClient):
    email = unique_email()
    await register(client, email=email, password="password123")
    resp = await login(client, email=email, password="wrong-password")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password"


async def test_login_unknown_email_same_error(client: AsyncClient):
    resp = await login(client, email=unique_email(), password="password123")
    assert resp.status_code == 401
    assert resp.json()["detail"] == "Invalid email or password"


# ---------- tokens ----------


async def test_access_token_claims(client: AsyncClient):
    resp = await register(client)
    payload = decode_token(resp.json()["access_token"])
    assert payload["type"] == "access"
    assert payload["sub"] == resp.json()["user"]["id"]
    assert payload["role"] == "user"
    assert payload["exp"] > payload["iat"]


async def test_refresh_token_type_and_no_role(client: AsyncClient):
    resp = await register(client)
    payload = decode_token(resp.json()["refresh_token"])
    assert payload["type"] == "refresh"
    assert "role" not in payload


def test_expired_token_rejected():
    settings = get_settings()
    token = jwt.encode(
        {
            "sub": str(uuid4()),
            "role": "user",
            "type": "access",
            "iat": int(time.time()) - 7200,
            "exp": int(time.time()) - 3600,
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token)


async def test_malformed_token_rejected(client: AsyncClient):
    resp = await client.get(f"{API}/auth/me", headers=bearer("garbage.token.here"))
    assert resp.status_code == 401


async def test_missing_token_rejected(client: AsyncClient):
    resp = await client.get(f"{API}/auth/me")
    assert resp.status_code == 401
    assert resp.headers.get("www-authenticate") == "Bearer"


# ---------- refresh ----------


async def test_refresh_issues_new_pair(client: AsyncClient):
    resp = await register(client)
    refresh_token = resp.json()["refresh_token"]
    resp2 = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": refresh_token}
    )
    assert resp2.status_code == 200
    body = resp2.json()
    payload = decode_token(body["access_token"])
    assert payload["type"] == "access"
    assert payload["sub"] == resp.json()["user"]["id"]
    # The rotated refresh token must also be a valid refresh token.
    new_refresh = decode_token(body["refresh_token"])
    assert new_refresh["type"] == "refresh"


async def test_refresh_rejects_access_token(client: AsyncClient):
    resp = await register(client)
    resp2 = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": resp.json()["access_token"]}
    )
    assert resp2.status_code == 401


async def test_refresh_rejects_garbage(client: AsyncClient):
    resp = await client.post(
        f"{API}/auth/refresh", json={"refresh_token": "not-a-jwt"}
    )
    assert resp.status_code == 401


# ---------- /auth/me ----------


async def test_me_with_valid_token(client: AsyncClient):
    resp = await register(client, full_name="Me User")
    me = await client.get(
        f"{API}/auth/me", headers=bearer(resp.json()["access_token"])
    )
    assert me.status_code == 200
    assert me.json()["full_name"] == "Me User"
    assert me.json()["role"] == "user"
    assert "password_hash" not in me.text


async def test_me_with_refresh_token_rejected(client: AsyncClient):
    resp = await register(client)
    me = await client.get(
        f"{API}/auth/me", headers=bearer(resp.json()["refresh_token"])
    )
    assert me.status_code == 401


async def test_me_after_role_change_uses_db_role(client: AsyncClient, db: Session):
    """Role checks read the DB record, not the (stale) JWT claim."""
    resp = await register(client)
    user = db.scalar(
        select(User).where(User.id == resp.json()["user"]["id"])
    )
    user.role = UserRole.ADMIN
    db.commit()
    me = await client.get(
        f"{API}/auth/me", headers=bearer(resp.json()["access_token"])
    )
    assert me.status_code == 200
    assert me.json()["role"] == "admin"
