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

Phase 4+ specs remain as docstrings in `test_bookings.py`,
`test_expiration.py`, `test_rbac.py` (event ownership section) and
`tests/concurrent/test_booking_races.py`.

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
