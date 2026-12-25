# Testing plan

## Approach

- **Unit tests** (`tests/unit/`): pure logic — password hashing, JWT
  encode/decode, schema validation, state-transition guards. No DB.
- **Integration tests** (`tests/integration/`): API tests against real
  PostgreSQL (never SQLite). Each test runs inside an outer transaction
  that is rolled back afterwards (see `tests/conftest.py`).
- **Concurrent tests** (`tests/concurrent/`): race conditions with real
  threads/async tasks against real PostgreSQL.
- **Celery**: `task_always_eager` for most tests; the sweep task is invoked
  directly (synchronously) to test its logic deterministically.

## Running the tests

```bash
# Requires PostgreSQL (createdb eventhub_test) — see docker-compose.yml
# for the containerized setup.
cp .env.example .env
pip install -e ".[dev]"
DATABASE_URL=postgresql+psycopg://localhost:5432/eventhub_test \
  alembic upgrade head
pytest -v
```

`TEST_DATABASE_URL` overrides the test database (default
`postgresql+psycopg://localhost:5432/eventhub_test`). A secure
`JWT_SECRET_KEY` is set automatically for the test session.

## Implemented tests (Phase 2)

`tests/unit/test_security.py` — Argon2 hash/verify roundtrip, token
claims, token types, expiry.

`tests/integration/test_auth.py` — registration (success, email
normalization, duplicate → 409, invalid email/password → 422, role
self-assignment ignored, Argon2 storage), login (success, wrong password,
unknown email → identical 401), token claims/expiry/malformed/missing,
refresh (rotation, access-token rejection, garbage rejection), `/auth/me`
(valid, refresh-token rejection, DB-role freshness).

`tests/integration/test_rbac.py` — `require_roles` matrix via probe
endpoints: USER/ORGANIZER/ADMIN permissions, role read from DB record
(not stale JWT), deactivated/deleted user rejection, missing/malformed
tokens.

`tests/integration/test_events.py` (Phase 3, 38 tests) — event creation
(organizer/admin allowed, USER → 403, anonymous → 401, client-supplied
`organizer_id` ignored), validation (date ordering, timezone-awareness,
capacity, required fields, unknown category → 404), ownership
(cross-organizer edit/publish/delete → 403, admin override, USER → 403),
partial update with merged date validation, capacity reduction below sold
tickets → 409 with `available_tickets` recomputed, publish/unpublish
transitions and idempotency errors, public visibility (drafts hidden from
anonymous and non-owners, visible to owner/admin), search `q`, city and
date filters, pagination ordering and bounds, organizer event listing
(all statuses, status filter, admin sees all + `organizer_id` filter),
categories (public list, admin-only create, slug generation, duplicate →
409, event↔category link).

`tests/integration/test_bookings.py` (Phase 4, 13 tests) — booking
creation (success shape, ~15 min expiry, inventory decrement, history
row), role coverage (USER/ORGANIZER/ADMIN can all book), anonymous → 401,
quantity validation, draft/started event rejection, insufficient tickets
with unchanged inventory, nonexistent event → 404, client-supplied
`user_id` ignored, `/bookings/my` ownership + status filter, `/bookings/{id}`
visibility (owner/event-organizer/admin → 200, stranger → 404).

`tests/concurrent/test_booking_races.py` (Phase 4, 8 tests) — genuine
concurrency: each request gets an independent DB session/connection (the
`conv_client` fixture overrides `get_db` with per-request sessions) and
requests are fired with `asyncio.gather`. Seed data is committed and
cleaned up per test. Scenarios: last-ticket race (2 users/1 ticket),
5 tickets vs 6 bidders, combined quantities exceeding inventory,
12-request surge on 4 tickets, unpublished and started events rejecting
all comers with untouched inventory, duplicate submissions not
overselling, failed booking leaving zero trace. All assert final DB
state (counter, booking count, quantity sums), not just status codes.

`tests/integration/test_booking_lifecycle.py` (Phase 5, 15 tests) —
confirm (success, confirmed_at, no inventory change, history rows),
confirm rejection (after expiry, twice, on cancelled, non-owner → 404),
cancel (ticket release, double cancel → 409 + single release, overdue
pending still cancellable, non-owner → 404), expiration sweep (overdue
pending expires + releases, future pending untouched, confirmed and
cancelled never touched, idempotent re-run, expired booking cannot be
confirmed afterwards).

`tests/concurrent/test_booking_races.py` Phase 5 additions (6 tests) —
cancel-vs-expire (exactly one terminal transition, inventory restored
once, later sweep is a no-op), confirm-vs-cancel (one 200/one 409,
inventory correct for either winner), confirm-on-expired always rejected
even raced with the sweep, SKIP LOCKED proof (sweep skips a row locked by
another transaction and expires it on the next run), two concurrent sweep
workers expiring 4 bookings exactly once, sweep retry idempotency. The
sweep is invoked via `expire_pending_bookings_sweep(session)` on
independent sessions (`asyncio.to_thread`) — deterministic, no live Redis
required; the Celery wrapper only adds session management.

`tests/integration/test_admin.py` (Phase 6, 12 tests) — organizer event
bookings (own → 200 with booker info, other organizer → 403, admin → 200,
status filter, USER → 403, anonymous → 401, nonexistent event → 404),
admin users (list + role/is_active filters, detail, 404), admin bookings
(list with user info, status filter, detail, 404), admin-only enforcement
(403 for USER/ORGANIZER, 401 anonymous), role changes (promotion enables
event creation, self-change → 409, last-admin protection, nonexistent →
404).

`tests/integration/test_idempotency.py` (Phase 6, 5 tests) — replay
returns identical booking without double-decrementing, same key +
different payload → 409, same key across users is independent, no key →
separate bookings, idempotency record persisted with expiry.

`tests/concurrent/test_booking_races.py` Phase 6 addition — two
simultaneous requests with the same `Idempotency-Key` on independent
sessions yield one booking, one decrement, identical response ids.

The Celery sweep now returns per-run counts
(`candidates`/`expired`/`skipped`/`failed`) and logs them; per-booking
exceptions are caught, logged with the booking id, and retried next run.

`tests/integration/test_security.py` (Phase 7, 27 tests) — security
headers on every response, HSTS gated to production, Redis rate limiting
(429 + `Retry-After`, per-IP auth bucket, per-user booking bucket,
X-Forwarded-For ignored unless `TRUST_PROXY_HEADERS`, fail-open/fail-closed
unit tests), CORS allowlist incl. preflight (via `create_app()` with
modified env), OpenAPI bearer scheme + docs toggle, production
`Settings` validation (placeholder/weak secret, debug, algorithm
allowlist), JWT edge cases (malformed, refresh-as-access, wrong secret,
expired, non-UUID sub), 422 input-echo stripping, oversized body → 413.
Rate limiting runs against an in-memory fake Redis injected by an
autouse conftest fixture — no live Redis needed.

`tests/integration/test_rate_limit_redis.py` — live-Redis limiter test;
skipped locally when Redis is unreachable, executes for real in CI
(where the Redis service container exists).

Phase 7 audit additions: chunked/streamed request bodies are buffered
and size-enforced (unit tests on the ASGI middleware plus an httpx
streaming request), and a `DELETE /events/{id}` vs `POST /bookings`
concurrency test proves the event-row lock prevents delete/booking
races (exactly one serialization wins, asserted against final DB state).

## Coverage by area

### Authentication

- Register: success, duplicate email (409), weak password (422), bad email (422).
- Login: success, wrong password (401 generic), unknown email (same 401), deactivated user (403).
- Refresh: success, expired token (401), access-token-as-refresh rejected (401).
- Storage: Argon2 hash in DB, never plaintext; hash verifies correctly.

### RBAC & ownership

- USER → event creation (403), admin endpoints (403), organizer endpoints (403).
- ORGANIZER → own events OK, others' events denied (403/404).
- ADMIN → user list, all bookings, role changes; cannot self-demote (409).
- Organizer sees bookings only for own events.

### Events

- CRUD validation (dates, capacity > 0).
- Publish: draft → published; re-publish (409); publish cancelled (409).
- Delete: only with zero bookings (409 otherwise).
- Capacity reduction below sold+pending → 409.
- Visibility: drafts hidden from public.

### Booking validation

- quantity ≤ 0 → 422; quantity > available → 409 with counter unchanged.
- Draft/cancelled event booking → 409.
- Client-supplied user_id/organizer_id ignored.

### Booking lifecycle

- Create → PENDING, `expires_at` ≈ +15 min, tickets deducted.
- Confirm before expiry → CONFIRMED + `confirmed_at`.
- Confirm after expiry → 409.
- Cancel → CANCELLED, tickets released.
- Terminal states immutable: confirm/cancel on confirmed/cancelled/expired → 409.
- History row written for every transition with correct old/new status.

### Expiration

- Sweep expires only overdue PENDING bookings.
- Confirmed bookings never expire; tickets never released by sweep.
- Sweep idempotent; concurrent/double sweep releases once.
- "Late sweep" scenario: manually backdate `expires_at`, run task → correct result.

### Concurrency (see `tests/concurrent/test_booking_races.py`)

Key scenarios:

1. **Last ticket race** — 2 users, 1 ticket: exactly one booking, one 409, `available_tickets = 0`. Repeat to catch flakes.
2. **Partial overlap** — available 3, two bookings of 2: one wins.
3. **Double-submit** — same user, rapid duplicate POST: capacity invariant holds.
4. **Confirm vs expire** — boundary race: exactly one wins, tickets released ≤ once.
5. **Cancel vs expire** — same guarantees.
6. **Double sweep** — no double release.
7. **Confirm vs cancel** — one wins.
8. **Create vs publish/cancel** — never books non-published event.

### Transaction integrity

- Forced failure mid-transaction (e.g., history insert fails) → full
  rollback: no booking row, counter unchanged.
- CHECK constraints verified directly against DB (bypass service layer).

## CI

GitHub Actions runs lint (ruff), type check (mypy), migrations, and the
full pytest suite against PostgreSQL + Redis services on every push/PR.
