"""Security hardening tests (Phase 7).

Covers rate limiting, security headers, HSTS, CORS, production config
validation, JWT edge cases, error-shape safety and request-size limits.
Rate limiting runs against the in-memory fake injected by conftest.
"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.dependencies.rate_limit import RateLimiter
from app.main import create_app
from app.models.event import Event, EventStatus
from app.models.user import User, UserRole
from app.schemas.event import EventCreate
from app.services import event_service, user_service
from app.utils.security import (
    TOKEN_TYPE_ACCESS,
    create_access_token,
    create_refresh_token,
)

API = "/api/v1"
STRONG_SECRET = "x" * 48


def make_user(db: Session, role: UserRole = UserRole.USER) -> User:
    return user_service.create_user(
        db,
        email=f"{role.value}-{uuid4().hex[:8]}@example.com",
        password="password123",
        full_name="Test User",
        role=role,
    )


def bearer(user: User) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}


def future_event(db: Session, owner: User, capacity: int = 10) -> Event:
    start = datetime.now(UTC) + timedelta(days=30)
    data = EventCreate(
        title="Security Test Event",
        description="desc",
        venue="Venue",
        city="City",
        starts_at=start,
        ends_at=start + timedelta(hours=3),
        ticket_capacity=capacity,
    )
    event = event_service.create_event(db, data=data, organizer=owner)
    event_service.set_event_status(
        db, event=event, user=owner, target=EventStatus.PUBLISHED
    )
    return event_service.get_event(db, event.id)


@pytest.fixture
def env_settings(monkeypatch: pytest.MonkeyPatch):
    """Set env vars and clear the settings cache for the test duration."""

    def apply(**env: str) -> None:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

    yield apply
    get_settings.cache_clear()


# ---------- security headers ----------


async def test_security_headers_present(client: AsyncClient):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in resp.headers["permissions-policy"]
    assert "strict-transport-security" not in resp.headers


async def test_hsts_only_in_production(
    client: AsyncClient, env_settings, monkeypatch: pytest.MonkeyPatch
):
    env_settings(
        ENVIRONMENT="production",
        HSTS_MAX_AGE_SECONDS="31536000",
        JWT_SECRET_KEY=STRONG_SECRET,
    )
    resp = await client.get("/health")
    assert resp.headers["strict-transport-security"] == (
        "max-age=31536000; includeSubDomains"
    )


async def test_hsts_not_sent_in_development(
    client: AsyncClient, env_settings
):
    env_settings(ENVIRONMENT="development", HSTS_MAX_AGE_SECONDS="31536000")
    resp = await client.get("/health")
    assert "strict-transport-security" not in resp.headers


# ---------- rate limiting ----------


async def test_auth_rate_limit_returns_429(client: AsyncClient, env_settings):
    env_settings(RATE_LIMIT_AUTH_LIMIT="3", RATE_LIMIT_AUTH_WINDOW_SECONDS="60")
    for _ in range(3):
        resp = await client.post(
            f"{API}/auth/login",
            json={"email": "nobody@example.com", "password": "wrongpass1"},
        )
        assert resp.status_code == 401
    resp = await client.post(
        f"{API}/auth/login",
        json={"email": "nobody@example.com", "password": "wrongpass1"},
    )
    assert resp.status_code == 429
    assert int(resp.headers["retry-after"]) >= 1


async def test_auth_rate_limit_shared_across_xff_by_default(
    client: AsyncClient, env_settings
):
    """X-Forwarded-For must not let clients escape the IP bucket by default."""
    env_settings(RATE_LIMIT_AUTH_LIMIT="2", RATE_LIMIT_AUTH_WINDOW_SECONDS="60")
    for i in range(3):
        resp = await client.post(
            f"{API}/auth/login",
            json={"email": "nobody@example.com", "password": "wrongpass1"},
            headers={"X-Forwarded-For": f"10.0.0.{i}"},
        )
    assert resp.status_code == 429


async def test_auth_rate_limit_uses_xff_when_proxy_trusted(
    client: AsyncClient, env_settings
):
    env_settings(
        RATE_LIMIT_AUTH_LIMIT="2",
        RATE_LIMIT_AUTH_WINDOW_SECONDS="60",
        TRUST_PROXY_HEADERS="true",
    )
    payload = {"email": "nobody@example.com", "password": "wrongpass1"}
    for _ in range(2):
        await client.post(
            f"{API}/auth/login", json=payload, headers={"X-Forwarded-For": "1.1.1.1"}
        )
    resp = await client.post(
        f"{API}/auth/login", json=payload, headers={"X-Forwarded-For": "2.2.2.2"}
    )
    assert resp.status_code == 401  # different bucket, not limited
    resp = await client.post(
        f"{API}/auth/login", json=payload, headers={"X-Forwarded-For": "1.1.1.1"}
    )
    assert resp.status_code == 429


async def test_booking_rate_limit_per_user(
    client: AsyncClient, db: Session, env_settings
):
    env_settings(RATE_LIMIT_BOOKING_LIMIT="2", RATE_LIMIT_BOOKING_WINDOW_SECONDS="60")
    organizer = make_user(db, UserRole.ORGANIZER)
    event = future_event(db, organizer, capacity=10)
    user_a = make_user(db)
    user_b = make_user(db)

    async def book(user: User):
        return await client.post(
            f"{API}/bookings",
            json={"event_id": str(event.id), "quantity": 1},
            headers=bearer(user),
        )

    assert (await book(user_a)).status_code == 201
    assert (await book(user_a)).status_code == 201
    assert (await book(user_a)).status_code == 429
    # Different user has an independent bucket.
    assert (await book(user_b)).status_code == 201


class _ExplodingRedis:
    def incr(self, key: str) -> int:
        raise ConnectionError("redis down")

    def expire(self, key: str, seconds: int) -> bool:
        raise ConnectionError("redis down")


def test_rate_limiter_fails_open_by_default():
    limiter = RateLimiter(_ExplodingRedis(), fail_open=True)
    allowed, retry_after = limiter.hit("k", 1, 60)
    assert allowed is True and retry_after == 0


def test_rate_limiter_fails_closed_when_configured():
    from fastapi import HTTPException

    limiter = RateLimiter(_ExplodingRedis(), fail_open=False)
    with pytest.raises(HTTPException) as exc:
        limiter.hit("k", 1, 60)
    assert exc.value.status_code == 503


# ---------- CORS ----------


async def test_cors_no_headers_without_allowlist(client: AsyncClient):
    resp = await client.get("/health", headers={"Origin": "https://app.example.com"})
    assert "access-control-allow-origin" not in resp.headers


async def test_cors_allowlist(env_settings):
    env_settings(CORS_ALLOWED_ORIGINS="https://app.example.com")
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        resp = await c.get(
            "/health", headers={"Origin": "https://app.example.com"}
        )
        assert resp.headers["access-control-allow-origin"] == (
            "https://app.example.com"
        )
        resp = await c.get("/health", headers={"Origin": "https://evil.example.com"})
        assert "access-control-allow-origin" not in resp.headers
        preflight = await c.options(
            "/health",
            headers={
                "Origin": "https://app.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert preflight.status_code == 200
        assert "authorization" in preflight.headers[
            "access-control-allow-headers"
        ].lower()


# ---------- API docs ----------


async def test_openapi_bearer_scheme(client: AsyncClient):
    resp = await client.get("/openapi.json")
    assert resp.status_code == 200
    schemes = resp.json()["components"]["securitySchemes"]
    assert schemes["bearerAuth"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }


async def test_api_docs_can_be_disabled(env_settings):
    env_settings(API_DOCS_ENABLED="false")
    app = create_app()
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/docs")).status_code == 404
        assert (await c.get("/openapi.json")).status_code == 404


# ---------- production configuration ----------


def test_production_rejects_placeholder_secret():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            jwt_secret_key="change-me-in-production",
        )


def test_production_rejects_weak_secret():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="production", jwt_secret_key="short")


def test_production_rejects_debug():
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            environment="production",
            jwt_secret_key=STRONG_SECRET,
            debug=True,
        )


def test_production_accepts_strong_config():
    settings = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key=STRONG_SECRET,
    )
    assert settings.debug is False


def test_jwt_algorithm_restricted_to_hmac():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_algorithm="none")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_algorithm="RS256")


# ---------- JWT edge cases ----------


async def test_malformed_token_rejected(client: AsyncClient):
    resp = await client.get(
        f"{API}/auth/me", headers={"Authorization": "Bearer not-a-jwt"}
    )
    assert resp.status_code == 401


async def test_refresh_token_not_accepted_as_access(client: AsyncClient, db: Session):
    user = make_user(db)
    resp = await client.get(
        f"{API}/auth/me",
        headers={"Authorization": f"Bearer {create_refresh_token(user.id)}"},
    )
    assert resp.status_code == 401


async def test_token_signed_with_wrong_secret_rejected(
    client: AsyncClient, db: Session
):
    user = make_user(db)
    forged = jwt.encode(
        {
            "sub": str(user.id),
            "role": "user",
            "type": TOKEN_TYPE_ACCESS,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        "wrong-secret",
        algorithm="HS256",
    )
    resp = await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {forged}"}
    )
    assert resp.status_code == 401


async def test_expired_token_rejected(client: AsyncClient, db: Session):
    user = make_user(db)
    settings = get_settings()
    expired = jwt.encode(
        {
            "sub": str(user.id),
            "role": "user",
            "type": TOKEN_TYPE_ACCESS,
            "iat": datetime.now(UTC) - timedelta(hours=1),
            "exp": datetime.now(UTC) - timedelta(minutes=1),
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    resp = await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {expired}"}
    )
    assert resp.status_code == 401


async def test_token_with_non_uuid_sub_rejected(client: AsyncClient):
    settings = get_settings()
    bad = jwt.encode(
        {
            "sub": "not-a-uuid",
            "type": TOKEN_TYPE_ACCESS,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(minutes=5),
        },
        settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
    )
    resp = await client.get(
        f"{API}/auth/me", headers={"Authorization": f"Bearer {bad}"}
    )
    assert resp.status_code == 401


# ---------- error safety ----------


async def test_422_does_not_echo_submitted_password(client: AsyncClient):
    secret = "supersecretvalue123"
    resp = await client.post(
        f"{API}/auth/register",
        json={
            "email": "not-an-email",
            "password": secret,
            "full_name": "Test",
        },
    )
    assert resp.status_code == 422
    assert secret not in resp.text


async def test_error_responses_have_no_internals(client: AsyncClient):
    resp = await client.get(f"{API}/bookings/{uuid4()}")
    assert resp.status_code == 401
    assert "Traceback" not in resp.text
    assert "SELECT" not in resp.text


async def test_malformed_json_returns_422(client: AsyncClient):
    resp = await client.post(
        f"{API}/auth/login",
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 422


async def test_oversized_body_rejected(client: AsyncClient, env_settings):
    env_settings(MAX_REQUEST_BODY_BYTES="100")
    resp = await client.post(
        f"{API}/auth/login",
        json={"email": "a" * 200 + "@example.com", "password": "password123"},
    )
    assert resp.status_code == 413


async def test_chunked_body_size_limit(client: AsyncClient, env_settings):
    """Streaming (no Content-Length) bodies are buffered and enforced too."""
    env_settings(MAX_REQUEST_BODY_BYTES="100")

    async def chunks():
        yield b'{"email":"' + b"a" * 200 + b'@example.com","password":"x"}'

    resp = await client.post(
        f"{API}/auth/login",
        content=chunks(),
        headers={"Content-Type": "application/json"},
    )
    assert resp.status_code == 413


async def test_body_middleware_buffers_and_replays():
    """Unit-level: chunked body within the limit reaches the app intact."""
    from app.middleware.security import MaxRequestBodyMiddleware

    received = [
        {"type": "http.request", "body": b'{"a":', "more_body": True},
        {"type": "http.request", "body": b"1}", "more_body": False},
    ]
    sent_messages: list[dict] = []
    seen_bodies: list[bytes] = []

    async def receive():
        return received.pop(0)

    async def send(message):
        sent_messages.append(message)

    async def inner_app(scope, inner_receive, inner_send):
        message = await inner_receive()
        seen_bodies.append(message.get("body", b""))
        await inner_send({"type": "http.response.start", "status": 200, "headers": []})
        await inner_send({"type": "http.response.body", "body": b"ok"})

    middleware = MaxRequestBodyMiddleware(inner_app, max_bytes=100)
    scope = {"type": "http", "method": "POST", "headers": []}
    await middleware(scope, receive, send)
    assert seen_bodies == [b'{"a":1}']
    assert sent_messages[0]["status"] == 200


async def test_body_middleware_rejects_oversized_chunked():
    from app.middleware.security import MaxRequestBodyMiddleware

    received = [
        {"type": "http.request", "body": b"x" * 60, "more_body": True},
        {"type": "http.request", "body": b"y" * 60, "more_body": False},
    ]
    sent_messages: list[dict] = []
    app_called = False

    async def receive():
        return received.pop(0)

    async def send(message):
        sent_messages.append(message)

    async def inner_app(scope, inner_receive, inner_send):
        nonlocal app_called
        app_called = True

    middleware = MaxRequestBodyMiddleware(inner_app, max_bytes=100)
    scope = {"type": "http", "method": "POST", "headers": []}
    await middleware(scope, receive, send)
    assert app_called is False
    assert sent_messages[0]["status"] == 413
