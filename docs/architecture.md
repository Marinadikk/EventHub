# Architecture

## Overview

EventHub is a modular monolith: a single FastAPI application plus Celery
workers, backed by PostgreSQL and Redis. The codebase is organized by
domain (auth, users, events, bookings) with a strict layering inside each
domain.

```mermaid
flowchart LR
    Client[Client] -->|HTTPS| API[FastAPI app]
    API --> DB[(PostgreSQL)]
    API -->|enqueue| Redis[(Redis broker)]
    Beat[Celery Beat] -->|schedule| Redis
    Worker[Celery Worker] -->|consume| Redis
    Worker --> DB
```

## Layers

Each feature module follows the same internal structure:

| Layer        | Responsibility                                              |
|--------------|-------------------------------------------------------------|
| `routers/`   | HTTP surface: routing, request parsing, response shaping.   |
| `schemas/`   | Pydantic request/response models and validation rules.      |
| `services/`  | Business logic and transactions (the only place where DB writes happen for a use-case). |
| `models/`    | SQLAlchemy ORM models (shared `app/models` package).        |
| `repositories/` (optional, added when needed) | Query helpers. For Phase 1–2 simple queries live in services. |

Cross-cutting concerns live in:

- `app/core/` — settings (`config.py`), exceptions.
- `app/dependencies/` — FastAPI dependencies: `get_db`, `get_current_user`, role guards (`require_role`).
- `app/utils/` — security helpers (Argon2 hashing, JWT encode/decode).
- `app/tasks/` — Celery app, beat schedule, background jobs.

## Request flow

0. Middleware: CORS (if configured) → security headers → request body
   size limit → routing.
1. Router receives the request and validates input via Pydantic schemas.
2. Dependencies resolve the DB session and the authenticated user from the
   JWT. The user ID always comes from the token — never from the request body.
   Sensitive endpoints additionally pass through Redis rate-limit
   dependencies before reaching the handler.
3. The service executes the business rule inside a single DB transaction.
   Concurrency-sensitive operations use `SELECT ... FOR UPDATE`.
4. The router returns a Pydantic response model; middleware adds security
   headers on the way out.

## Background processing

Booking expiration is handled by Celery + Redis:

- **Celery Beat** runs `expire_pending_bookings` every
  `BOOKING_EXPIRATION_SWEEP_INTERVAL` seconds (default 60 s).
- The task is a *sweep*: it finds all `PENDING` bookings whose
  `expires_at` has passed and expires them. Because `expires_at` is
  persisted on each booking, a late or missed sweep only delays expiry —
  bookings never get lost.
- Expiry goes through the same status-transition service as the API, so
  ticket release happens exactly once and is recorded in
  `booking_status_history`.

See [technical-decisions.md](technical-decisions.md) for the reasoning.

## Directory structure

```
eventhub/
├── app/
│   ├── core/            # config, exceptions
│   ├── db/              # base, session, alembic/
│   ├── models/          # SQLAlchemy models (users, categories, events, bookings, history)
│   ├── schemas/         # Pydantic DTOs
│   ├── services/        # business logic & transactions
│   ├── routers/         # HTTP endpoints
│   ├── dependencies/    # auth, DB & rate-limit dependencies
│   ├── middleware/      # security headers, request body limit
│   ├── tasks/           # Celery app, beat schedule, booking_tasks
│   ├── utils/           # security helpers
│   └── main.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── concurrent/      # race-condition tests (real PostgreSQL)
├── docs/
├── docker-compose.yml   # api, worker, beat, db, redis
├── Dockerfile
├── alembic.ini
└── pyproject.toml
```

## Roles and permissions

| Capability                        | USER | ORGANIZER | ADMIN |
|-----------------------------------|:----:|:---------:|:-----:|
| Browse published events           |  ✓   |     ✓     |   ✓   |
| Book / manage own bookings        |  ✓   |     ✓     |   ✓   |
| Create / edit own events          |      |     ✓     |   ✓   |
| Publish own events                |      |     ✓     |   ✓   |
| View bookings for own events      |      |     ✓     |   ✓   |
| Manage users / change roles       |      |           |   ✓   |
| View all bookings                 |      |           |   ✓   |

Organizers can only touch events where `events.organizer_id` equals their
own user id — enforced in the service layer with row filtering plus an
ownership check before any mutation.
