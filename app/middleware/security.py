"""HTTP security middleware: response headers and request body limits."""

import json
from collections.abc import Awaitable, Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings

_BODY_METHODS = {"POST", "PUT", "PATCH"}
_INVALID_CONTENT_LENGTH = -1

CallNext = Callable[[Request], Awaitable[Response]]


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds baseline security headers to every response.

    HSTS is only emitted when ENVIRONMENT=production and
    HSTS_MAX_AGE_SECONDS > 0, so local HTTP development is unaffected.
    No CSP is set: this is an API-only backend returning JSON; the only
    HTML surface is the auto-generated Swagger UI which ships its own
    assets and would be broken by a restrictive policy.
    """

    async def dispatch(self, request: Request, call_next: CallNext) -> Response:
        response = await call_next(request)
        settings = get_settings()
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=()"
        )
        if (
            settings.environment == "production"
            and settings.hsts_max_age_seconds > 0
        ):
            response.headers["Strict-Transport-Security"] = (
                f"max-age={settings.hsts_max_age_seconds}; includeSubDomains"
            )
        return response


class MaxRequestBodyMiddleware:
    """Pure ASGI middleware enforcing a maximum request body size.

    Unlike a Content-Length-only check, this buffers the body (bounded by
    the limit) before dispatching, so it also covers chunked transfer
    encoding and dishonest Content-Length values. Buffered bodies are
    replayed to the application, which is safe here because no endpoint
    consumes request streams. Memory use is capped at `max_bytes`.
    """

    def __init__(self, app: ASGIApp, max_bytes: int | None = None) -> None:
        self.app = app
        self._max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") not in _BODY_METHODS:
            await self.app(scope, receive, send)
            return

        limit = (
            self._max_bytes
            if self._max_bytes is not None
            else get_settings().max_request_body_bytes
        )

        declared = self._content_length(scope)
        if declared == _INVALID_CONTENT_LENGTH:
            await self._reject(send, 400, "Invalid Content-Length")
            return
        if declared is not None and declared > limit:
            await self._reject(send, 413, "Request body too large")
            return

        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            body += message.get("body", b"")
            if len(body) > limit:
                await self._reject(send, 413, "Request body too large")
                return
            more = message.get("more_body", False)

        sent = False

        async def replay_receive() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {
                    "type": "http.request",
                    "body": bytes(body),
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    def _content_length(scope: Scope) -> int | None:
        for name, value in scope.get("headers") or []:
            if name == b"content-length":
                try:
                    return int(value)
                except ValueError:
                    return _INVALID_CONTENT_LENGTH
        return None

    @staticmethod
    async def _reject(send: Send, status: int, detail: str) -> None:
        payload = json.dumps({"detail": detail}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(payload)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": payload})
