"""Shared pytest fixtures.

Integration tests run against real PostgreSQL (TEST_DATABASE_URL or the
default local `eventhub_test` database). Each test runs inside an outer
transaction that is rolled back afterwards, so tests are isolated without
dropping tables. Celery tasks run eagerly unless a test needs the broker.
"""

import os
from collections.abc import Iterator

os.environ.setdefault(
    "JWT_SECRET_KEY", "eventhub-test-secret-key-32bytes-minimum!!"
)
os.environ.setdefault("ENVIRONMENT", "test")

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.db.base import Base
from app.db.session import get_db
from app.dependencies import rate_limit as rate_limit_module
from app.dependencies.rate_limit import RateLimiter
from app.main import app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://localhost:5432/eventhub_test",
)

engine = create_engine(TEST_DATABASE_URL)
TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


@pytest.fixture(scope="session", autouse=True)
def create_tables() -> Iterator[None]:
    Base.metadata.create_all(engine)
    yield


@pytest.fixture
def db() -> Iterator[Session]:
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(
        bind=connection, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
async def client(db: Session) -> Iterator[AsyncClient]:
    def override_get_db() -> Iterator[Session]:
        yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            yield c
    finally:
        app.dependency_overrides.clear()


class _FakeRedis:
    """In-memory stand-in for the Redis commands used by RateLimiter."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key: str, seconds: int) -> bool:
        return True

    def clear(self) -> None:
        self.counts.clear()


@pytest.fixture(autouse=True)
def fake_rate_limiter(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeRedis]:
    """Route all rate limiting through an in-memory fake, reset per test."""
    fake = _FakeRedis()
    limiter = RateLimiter(fake, fail_open=True)
    monkeypatch.setattr(
        rate_limit_module, "get_rate_limiter", lambda: limiter
    )
    yield fake
    fake.clear()


@pytest.fixture
def auth_headers() -> dict[str, str]:
    """Placeholder — tests build real headers via register/login helpers."""
    return {}
