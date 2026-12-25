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
alembic upgrade head
```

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

## Documentation

- [docs/architecture.md](docs/architecture.md) — system architecture and module layout
- [docs/database-schema.md](docs/database-schema.md) — ER diagram and table design
- [docs/booking-lifecycle.md](docs/booking-lifecycle.md) — booking state machine
- [docs/api-design.md](docs/api-design.md) — REST API specification
- [docs/technical-decisions.md](docs/technical-decisions.md) — concurrency, expiration, trade-offs
- [docs/implementation-roadmap.md](docs/implementation-roadmap.md) — phased delivery plan
- [docs/testing.md](docs/testing.md) — test plan and concurrency scenarios

## Project status

Phase 1: project architecture and technical specification. The database
models, configuration, and documentation are in place; API endpoints and
the expiration worker are implemented in subsequent phases.
