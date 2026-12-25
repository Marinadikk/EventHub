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

## Phase 3 — Events ✅

- [x] Event schemas, service, router (CRUD + publish/unpublish)
- [x] Category endpoints (public list, admin create)
- [x] Ownership enforcement (`organizer_id` from JWT, never from body)
- [x] `GET /organizer/events` with status/organizer filters
- [x] Tests: CRUD permissions, publish transitions, capacity edits,
      visibility rules, search/filter/pagination

**Exit criteria:** organizers manage only their own events; public can
browse published events. ✅ (73 tests passing)

## Phase 5 — Lifecycle & expiration ✅

- [x] Booking schemas, service (`create_booking`, `confirm_booking`,
      `cancel_booking`, `expire_booking`), router
- [x] Row-locking implementation (`FOR UPDATE` on event at creation,
      booking at transitions)
- [x] `booking_status_history` writes on every transition
- [x] `/bookings/my`, `/bookings/{id}`, confirm, cancel
- [x] Organizer bookings view *(deferred — see Phase 6)*
- [x] Tests: validation rules, ownership, lifecycle transitions,
      insufficient tickets

**Exit criteria:** booking lifecycle works end-to-end. ✅

## Phase 5 — Lifecycle & expiration ✅

- [x] `confirm_booking` / `cancel_booking` service + endpoints (owner only)
- [x] `expire_pending_bookings` Celery sweep task (batches of 200,
      `FOR UPDATE SKIP LOCKED` per booking, per-booking transactions)
- [x] Beat schedule configuration (60s default)
- [x] Idempotency + retry handling (conditional status recheck under lock)
- [x] Tests: confirm/cancel/expire transitions, ticket release exactly
      once, cancel-vs-expire, confirm-vs-cancel, confirm-vs-expire,
      SKIP LOCKED behavior, multiple workers, sweep retry — all with
      independent DB sessions (115 tests passing)

**Exit criteria:** pending bookings expire and release tickets reliably.
✅

## Phase 6 — Administration & reliability ✅

- [x] `GET /organizer/events/{id}/bookings` (ownership-enforced, filters)
- [x] Admin endpoints: user list/detail/role change, booking list/detail
- [x] Role-change guards: no self-change, last-admin protection
- [x] `Idempotency-Key` on `POST /bookings` (new table + migration,
      unique constraint, transactional replay)
- [x] Celery sweep observability: per-run counts + structured logging,
      per-booking failure isolation
- [x] Concurrent idempotency test on independent sessions

**Exit criteria:** admin tooling complete, booking creation idempotent,
worker observable. ✅ (135 tests passing)

## Phase 7 — Security hardening ✅

- [x] Redis fixed-window rate limiting on `/auth/*` (per IP) and
      `POST /bookings` (per user), fail-open with opt-in fail-closed
- [x] Security headers middleware (nosniff, DENY, Referrer-Policy,
      Permissions-Policy, env-gated HSTS)
- [x] Configurable CORS allowlist (no wildcard+credentials)
- [x] Production config validation (strong JWT secret, debug off,
      HMAC-only algorithms)
- [x] Request body size limit, sanitized 422s, normalized error shape,
      catch-all 500 handler
- [x] OpenAPI metadata, bearerAuth scheme, docs toggle
- [x] Non-root container user, healthchecks, `.dockerignore`
- [x] 27 security tests

**Exit criteria:** rate limiting, headers, CORS, prod config and error
safety verified by tests. ✅ (162 tests passing)

## Phase 8 — Polish

- [ ] README quickstart verification from clean clone
- [ ] Optional: pagination cursors, event search, image upload
