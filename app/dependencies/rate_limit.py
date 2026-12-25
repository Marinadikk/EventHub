"""Redis-backed fixed-window rate limiting.

Keys are namespaced per scope and identity (IP for anonymous endpoints,
user id for authenticated ones) and never contain tokens, emails or other
sensitive data. If Redis is unreachable the limiter fails open by default
(`RATE_LIMIT_FAIL_OPEN=true`) so an infrastructure outage cannot take down
login or booking; set it to false to fail closed with HTTP 503 instead.
"""

import logging
import time
from functools import lru_cache
from typing import Protocol

import jwt
import redis
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.utils.security import decode_token

logger = logging.getLogger(__name__)


class RedisLike(Protocol):
    """Minimal Redis surface used by the limiter (real client or test fake)."""

    def incr(self, key: str) -> int: ...
    def expire(self, key: str, seconds: int) -> bool: ...


class RateLimiter:
    def __init__(self, client: RedisLike, *, fail_open: bool = True) -> None:
        self._client = client
        self._fail_open = fail_open

    def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Record one hit. Returns (allowed, retry_after_seconds)."""
        bucket = int(time.time()) // window_seconds
        redis_key = f"rl:{key}:{bucket}"
        try:
            count = self._client.incr(redis_key)
            self._client.expire(redis_key, window_seconds + 1)
        except Exception:  # noqa: BLE001 - fail-open must catch any backend error
            logger.warning("Rate-limit backend unavailable; failing open")
            if self._fail_open:
                return True, 0
            raise HTTPException(
                status_code=503, detail="Rate limit service unavailable"
            )

        if count > limit:
            retry_after = (bucket + 1) * window_seconds - int(time.time())
            return False, max(retry_after, 1)
        return True, 0


def _client_ip(request: Request, settings: Settings) -> str:
    if settings.trust_proxy_headers:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            # Only consulted when TRUST_PROXY_HEADERS=true, i.e. the app is
            # known to sit behind a proxy that sets this header.
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


@lru_cache
def get_rate_limiter() -> RateLimiter:
    settings = get_settings()
    client = redis.Redis.from_url(
        settings.rate_limit_redis_url,
        socket_connect_timeout=1,
        socket_timeout=1,
    )
    return RateLimiter(client, fail_open=settings.rate_limit_fail_open)


def _rate_limited(retry_after: int) -> HTTPException:
    return HTTPException(
        status_code=429,
        detail="Rate limit exceeded",
        headers={"Retry-After": str(retry_after)},
    )


def _token_user_id(token: str | None) -> str | None:
    if not token:
        return None
    try:
        payload = decode_token(token)
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    return sub if isinstance(sub, str) else None


# Reads the bearer token without enforcing auth — the endpoint's own
# get_current_user dependency still performs full validation.
_bearer = HTTPBearer(auto_error=False, scheme_name="bearerAuth", bearerFormat="JWT")


def auth_rate_limit(request: Request) -> None:
    """Dependency: fixed-window limit per client IP for auth endpoints."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    allowed, retry_after = get_rate_limiter().hit(
        f"auth:{_client_ip(request, settings)}",
        settings.rate_limit_auth_limit,
        settings.rate_limit_auth_window_seconds,
    )
    if not allowed:
        raise _rate_limited(retry_after)


def booking_rate_limit(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    """Dependency: fixed-window limit on POST /bookings.

    Keyed by the JWT `sub` claim for authenticated callers (no extra DB
    lookup; the endpoint still validates the token fully) and by client IP
    for anonymous or invalid-token requests.
    """
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    token = credentials.credentials if credentials else None
    user_id = _token_user_id(token)
    identity = f"user:{user_id}" if user_id else f"ip:{_client_ip(request, settings)}"
    allowed, retry_after = get_rate_limiter().hit(
        f"booking:{identity}",
        settings.rate_limit_booking_limit,
        settings.rate_limit_booking_window_seconds,
    )
    if not allowed:
        raise _rate_limited(retry_after)
