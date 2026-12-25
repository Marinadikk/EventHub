# Implementation roadmap

## Phase 1 — Architecture & specification ✅

- [x] Project structure, config, Docker Compose, CI workflow
- [x] SQLAlchemy models for all tables
- [x] Alembic setup
- [x] Documentation (this folder)
- [x] Booking lifecycle & concurrency design

## Phase 2 — Foundation & auth

- [ ] `app/schemas/` — user, auth, event, booking DTOs
- [ ] `app/services/` — user service, auth service
- [ ] `app/routers/auth.py`, `app/routers/users.py` (admin user mgmt)
- [ ] `app/dependencies/auth.py` — `get_current_user`, `require_role`
- [ ] Exception handlers mapping `DomainError` → HTTP
- [ ] Tests: registration, login, refresh, password hashing, role guards

**Exit criteria:** full auth flow works; CI green.

## Phase 3 — Events

- [ ] Event schemas, service, router (CRUD + publish)
- [ ] Category seeding / admin management
- [ ] Ownership enforcement (`organizer_id` from JWT, never from body)
- [ ] Tests: CRUD permissions, publish transitions, capacity edits,
      visibility rules

**Exit criteria:** organizers manage only their own events; public can
browse published events.

## Phase 4 — Bookings (core)

- [ ] Booking schemas, service (`create_booking`, `transition_booking`),
      router
- [ ] Row-locking implementation (`FOR UPDATE`)
- [ ] `booking_status_history` writes on every transition
- [ ] `/bookings/my`, `/bookings/{id}`, confirm, cancel
- [ ] Organizer bookings view
- [ ] Tests: validation rules, ownership, lifecycle transitions,
      insufficient tickets

**Exit criteria:** booking lifecycle works end-to-end for sequential
requests.

## Phase 5 — Expiration worker

- [ ] `expire_pending_bookings` Celery task (sweep with SKIP LOCKED)
- [ ] Beat schedule configuration
- [ ] Idempotency + retry handling
- [ ] Tests: expiration transitions, ticket release, confirm-vs-expire
      race, duplicate sweep runs

**Exit criteria:** pending bookings expire and release tickets reliably.

## Phase 6 — Concurrency & hardening

- [ ] Concurrent test suite (`tests/concurrent/`) against real PostgreSQL
- [ ] Load spot-checks (last-ticket race, confirm/expire race)
- [ ] Admin endpoints completion (`/admin/bookings`, role changes)
- [ ] Rate limiting on auth endpoints, security headers
- [ ] Observability: structured logging, request IDs, basic metrics

**Exit criteria:** all race-condition tests pass; no overselling possible.

## Phase 7 — Polish

- [ ] OpenAPI review, schema polish
- [ ] README quickstart verification from clean clone
- [ ] Optional: pagination cursors, event search, image upload
