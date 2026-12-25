# EventHub

EventHub is a backend ticket booking platform for concerts, conferences,
festivals and other events. It provides user registration and JWT
authentication, role-based access control (USER / ORGANIZER / ADMIN), event
management, and a concurrency-safe booking lifecycle with automatic
expiration of unpaid reservations.

## Tech stack

- Python 3.12+, FastAPI
- PostgreSQL 16
- SQLAlchemy 2.0 + Alembic
- Pydantic v2
- JWT access/refresh tokens, Argon2 password hashing
- Celery + Redis for background tasks (booking expiration)
- pytest for testing
- Docker Compose for local development
- GitHub Actions for CI

## Quick start

```bash
cp .env.example .env
# edit .env if needed
docker compose up --build
```

Services:

| Service  | URL / port        | Purpose                     |
|----------|-------------------|-----------------------------|
| api      | http://localhost:8000 | FastAPI application      |
| worker   | —                 | Celery worker               |
| beat     | —                 | Celery beat scheduler       |
| db       | localhost:5432    | PostgreSQL                  |
| redis    | localhost:6379    | Celery broker               |

Migrations:

```bash
docker compose exec api alembic upgrade head
```

## Running tests

Tests run against real PostgreSQL (and Redis for the live rate-limit
test, which skips when Redis is unreachable). Point `TEST_DATABASE_URL`
at a scratch database — tests create tables via `create_all` and roll
each test back in a transaction:

```bash
pip install -e ".[dev]"
createdb eventhub_test   # once
pytest
```

Quality gates (same as CI): `ruff check .`, `mypy app`, `alembic upgrade head`.

## Authentication

EventHub uses JWT access + refresh tokens and Argon2id password hashing.
Tokens are obtained via `/api/v1/auth/login` (or `/register`) and sent as
`Authorization: Bearer <access_token>`.

```bash
# Register (role is always "user" — privileged roles cannot be self-assigned)
curl -X POST localhost:8000/api/v1/auth/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"jane@example.com","password":"min-8-chars","full_name":"Jane Doe"}'

# → 201 {"user": {...}, "access_token": "...", "refresh_token": "...", "token_type": "bearer"}

# Login
curl -X POST localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"jane@example.com","password":"min-8-chars"}'

# Authenticated request
curl localhost:8000/api/v1/auth/me \
  -H 'Authorization: Bearer <access_token>'

# Rotate tokens
curl -X POST localhost:8000/api/v1/auth/refresh \
  -H 'Content-Type: application/json' \
  -d '{"refresh_token":"<refresh_token>"}'
```

Access tokens expire after `ACCESS_TOKEN_EXPIRE_MINUTES` (default 15);
refresh tokens after `REFRESH_TOKEN_EXPIRE_DAYS` (default 7). Refresh
tokens are stateless — see `docs/technical-decisions.md` for the
revocation trade-off.

## Security

- **Rate limiting** — Redis fixed-window counters on
  `POST /auth/register|login|refresh` (per client IP) and
  `POST /bookings` (per user). Exceeding a limit returns `429` with a
  `Retry-After` header. Configure via `RATE_LIMIT_*` env vars; if Redis
  is unreachable the API fails open by default
  (`RATE_LIMIT_FAIL_OPEN=false` switches to fail-closed 503s). Set
  `TRUST_PROXY_HEADERS=true` only behind a proxy that sets
  `X-Forwarded-For`.
- **Headers** — every response carries `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` and a
  `Permissions-Policy`. HSTS is sent only when `ENVIRONMENT=production`
  and `HSTS_MAX_AGE_SECONDS > 0`.
- **CORS** — explicit origin allowlist via `CORS_ALLOWED_ORIGINS`
  (comma-separated). Empty means no CORS headers; never combine `*` with
  credentials.
- **Production config** — with `ENVIRONMENT=production` the app refuses
  to start unless `JWT_SECRET_KEY` is a non-placeholder secret of at
  least 32 characters and `DEBUG=false`. `JWT_ALGORITHM` is restricted to
  HS256/384/512.
- **Errors** — 422 responses strip submitted input values (passwords are
  never echoed), all errors use `{"detail": ...}`, and unhandled
  exceptions return a generic 500 without stack traces.
- **Body size** — request bodies are buffered up to
  `MAX_REQUEST_BODY_BYTES` (default 1 MiB) before routing, so both
  `Content-Length` and chunked transfer encoding are enforced; oversized
  requests get `413`.
- **Docs** — `/docs`, `/redoc` and `/openapi.json` are served by default;
  set `API_DOCS_ENABLED=false` to disable.

## Documentation

- [docs/architecture.md](docs/architecture.md) — system architecture and module layout
- [docs/database-schema.md](docs/database-schema.md) — ER diagram and table design
- [docs/booking-lifecycle.md](docs/booking-lifecycle.md) — booking state machine
- [docs/api-design.md](docs/api-design.md) — REST API specification
- [docs/technical-decisions.md](docs/technical-decisions.md) — concurrency, expiration, trade-offs
- [docs/implementation-roadmap.md](docs/implementation-roadmap.md) — phased delivery plan
- [docs/testing.md](docs/testing.md) — test plan and concurrency scenarios

## Project status

- **Phase 1–2:** architecture, database models, migrations, auth (JWT +
  Argon2), RBAC dependencies.
- **Phase 3:** event management — CRUD, publish/unpublish, categories,
  search/filters, organizer dashboard endpoints.
- **Phase 4:** booking creation with `SELECT ... FOR UPDATE` inventory
  locking, `/bookings/my` reads, and a real-concurrency test suite.
- **Phase 5:** full booking lifecycle — confirm/cancel endpoints and a
  Celery Beat expiration sweep (`FOR UPDATE SKIP LOCKED`, batched,
  idempotent), with race-condition tests on independent DB sessions.
- **Phase 6:** admin endpoints (users, bookings, role management with
  lockout protection), organizer booking views, `Idempotency-Key`
  support on booking creation, and worker observability logging.
- **Phase 7:** security hardening — Redis rate limiting, security
  headers, CORS allowlist, production config validation, request-size
  limits and sanitized error responses.
- Remaining: polish items (Phase 8).

## License

EventHub is distributed under the [MIT License](LICENSE).
