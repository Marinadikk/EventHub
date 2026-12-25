"""Live-Redis rate limiter test.

Skipped when Redis is unreachable (e.g. local dev without Redis running);
executes for real in CI where the Redis service container is available.
"""

import time
import uuid

import pytest
import redis

from app.core.config import get_settings
from app.dependencies.rate_limit import RateLimiter


def _redis_client() -> redis.Redis | None:
    try:
        client = redis.Redis.from_url(
            get_settings().rate_limit_redis_url,
            socket_connect_timeout=1,
            socket_timeout=1,
        )
        client.ping()
        return client
    except (redis.RedisError, OSError):
        return None


@pytest.fixture
def live_redis() -> redis.Redis:
    client = _redis_client()
    if client is None:
        pytest.skip("Redis not reachable; live rate-limit test requires Redis")
    return client


def test_rate_limiter_against_real_redis(live_redis: redis.Redis) -> None:
    limiter = RateLimiter(live_redis, fail_open=False)
    key = f"audit-test-{uuid.uuid4()}"
    bucket = int(time.time()) // 60
    redis_key = f"rl:{key}:{bucket}"
    try:
        assert limiter.hit(key, 2, 60) == (True, 0)
        assert limiter.hit(key, 2, 60) == (True, 0)
        allowed, retry_after = limiter.hit(key, 2, 60)
        assert allowed is False
        assert 1 <= retry_after <= 60
        # Bucket key exists with a TTL covering the window.
        ttl = live_redis.ttl(redis_key)
        assert 0 < ttl <= 61
        # Independent keys have independent buckets.
        assert limiter.hit(f"{key}-other", 2, 60)[0] is True
    finally:
        for k in live_redis.scan_iter(f"rl:{key}*"):
            live_redis.delete(k)
