"""Application entrypoint."""

import logging

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import get_settings
from app.core.exceptions import DomainError
from app.middleware.security import MaxRequestBodyMiddleware, SecurityHeadersMiddleware
from app.routers import admin as admin_router
from app.routers import auth as auth_router
from app.routers import bookings as bookings_router
from app.routers import categories as categories_router
from app.routers import events as events_router
from app.routers import organizer as organizer_router

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    docs_enabled = settings.api_docs_enabled

    app = FastAPI(
        title="EventHub API",
        version="0.1.0",
        description=(
            "Ticket booking platform for concerts, conferences and festivals. "
            "JSON API; authenticate with `Authorization: Bearer <access_token>` "
            "obtained from POST /auth/login or /auth/refresh."
        ),
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
        debug=settings.debug,
        openapi_tags=[
            {
                "name": "auth",
                "description": (
                    "Registration, login and token refresh. "
                    "Common errors: 401 invalid credentials/token, "
                    "403 deactivated account, 422 validation, 429 rate limit."
                ),
            },
            {
                "name": "events",
                "description": (
                    "Public event catalog plus organizer/admin event management. "
                    "Common errors: 401 unauthenticated, 403 insufficient role "
                    "or foreign ownership, 404 not found, 409 invalid state "
                    "transition, 422 validation."
                ),
            },
            {
                "name": "bookings",
                "description": (
                    "Ticket reservation lifecycle: create (PENDING), confirm, "
                    "cancel; pending bookings expire automatically. "
                    "Common errors: 401, 403 not owner, 404, 409 invalid status "
                    "or expired, 422, 429 rate limit."
                ),
            },
            {
                "name": "organizer",
                "description": (
                    "Organizer-scoped views of own events and their bookings. "
                    "Common errors: 401, 403, 404."
                ),
            },
            {
                "name": "categories",
                "description": (
                    "Event categories. Listing is public; creation is admin-only."
                ),
            },
            {
                "name": "admin",
                "description": (
                    "Administrator user and booking management. "
                    "Common errors: 401, 403 non-admin, 404, 409 last-admin "
                    "protection, 422."
                ),
            },
        ],
    )

    app.add_middleware(MaxRequestBodyMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=settings.cors_allow_credentials,
            allow_methods=settings.cors_methods,
            allow_headers=settings.cors_headers,
        )

    app.include_router(auth_router.router, prefix=settings.api_prefix)
    app.include_router(bookings_router.router, prefix=settings.api_prefix)
    app.include_router(admin_router.router, prefix=settings.api_prefix)
    app.include_router(events_router.router, prefix=settings.api_prefix)
    app.include_router(organizer_router.router, prefix=settings.api_prefix)
    app.include_router(categories_router.router, prefix=settings.api_prefix)

    @app.exception_handler(DomainError)
    def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=headers,
        )

    @app.exception_handler(StarletteHTTPException)
    def http_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        # Normalize error shape and never echo internal exception text.
        detail = exc.detail if isinstance(exc.detail, str) else "Request failed"
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": detail},
            headers=dict(exc.headers or {}),
        )

    @app.exception_handler(RequestValidationError)
    def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Strip `input`/`ctx.input` values so submitted secrets (e.g. passwords)
        # are never echoed back in 422 responses.
        errors = []
        for err in exc.errors():
            err = dict(err)
            err.pop("input", None)
            ctx = err.get("ctx")
            if isinstance(ctx, dict):
                ctx = {k: v for k, v in ctx.items() if k != "input"}
                err["ctx"] = ctx
            errors.append(err)
        return JSONResponse(
            status_code=422, content=jsonable_encoder({"detail": errors})
        )

    @app.exception_handler(Exception)
    def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        # Catch-all: never leak stack traces or internals to clients.
        logger.exception("Unhandled error: %s", exc)
        return JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
