# Technical decisions

## 1. Concurrency strategy for bookings

**Decision:** pessimistic row-level locking with `SELECT ... FOR UPDATE`
on the `events` row during booking creation, and on the `bookings` row
during status transitions.

### Booking creation

```sql
BEGIN;
SELECT id, available_tickets, status
FROM events
WHERE id = :event_id
FOR UPDATE;                      -- serialize all bookings for this event

-- application checks status = 'published', computes new availability
UPDATE events
SET available_tickets = available_tickets - :qty
WHERE id = :event_id
  AND available_tickets >= :qty;  -- atomic guard

INSERT INTO bookings (...) VALUES (...);
INSERT INTO booking_status_history (...);
COMMIT;
```

Every concurrent booking for the same event queues on the event row lock.
Each transaction sees the *committed* result of the previous one, so the
`available_tickets >= :qty` predicate is evaluated against fresh data.
Overselling is impossible; the `CHECK (available_tickets >= 0)`
constraint is a final safety net.

### Status transitions

```sql
SELECT ... FROM bookings WHERE id = :id FOR UPDATE;
-- verify status = 'pending' (and expires_at > now() for confirm)
UPDATE bookings SET status = :new WHERE id = :id AND status = 'pending';
UPDATE events SET available_tickets = available_tickets + :qty  -- only for cancel/expire
INSERT INTO booking_status_history ...;
COMMIT;
```

The conditional `WHERE status = 'pending'` makes ticket release idempotent:
exactly one transaction can move a booking out of PENDING, so tickets are
released exactly once.

### Why not optimistic locking / atomic UPDATE-only?

An alternative is a single conditional `UPDATE events SET available_tickets
= available_tickets - :qty WHERE available_tickets >= :qty` without locking
the row first — PostgreSQL would serialize the UPDATEs anyway. We keep
`FOR UPDATE` because we also need to read `status`/`ends_at` consistently
and perform multiple writes (event counter + booking + history) that must
observe one snapshot. The lock scope is one event row — contention is
limited to bookings for the *same* event, which is exactly where
serialization is required.

### Trade-offs

- **Pro:** simple, correct, easy to reason about; no retries needed for
  the common case.
- **Con:** concurrent bookings for a hot event serialize — throughput is
  bounded by lock hold time (kept short: a few statements, no external
  calls inside the transaction). Acceptable for this domain.
- **Con:** lock ordering must be consistent (always event row → booking
  row, or booking row only) to avoid deadlocks. Documented in service
  code; a deadlock would surface as a 500 + rollback, never corruption.

## 2. Ticket count consistency

`events.available_tickets` is a denormalized counter maintained
transactionally (see [database-schema.md](database-schema.md)). We chose
this over computing `capacity - SUM(bookings)` on read because:

- the availability check must be atomic anyway (needs the row lock);
- list endpoints stay cheap (no aggregate join per row);
- CHECK constraints guarantee the counter can never drift below 0 or above
  capacity.

The invariant `available = capacity − (pending + confirmed)` is enforced
by construction: every mutation of booking status that changes the
"reserved" set also adjusts the counter in the same transaction.

## 3. Booking expiration

**Decision:** Celery Beat sweep every 60 s + per-row `expires_at`
comparison, not per-booking delayed tasks.

- Each booking stores `expires_at = created_at + 15 min`.
- The sweep selects `status = 'pending' AND expires_at <= now()`, expires
  each booking through the same booking service functions used by the
  API.
- **Late task tolerance:** because expiry is derived from stored state,
  not from a timer firing, downtime only delays expiry — it cannot lose it.
  The confirm endpoint additionally rejects bookings past `expires_at`
  even if the sweep hasn't run yet, so an expired booking can never be
  confirmed.
- **Duplicate execution:** the conditional status UPDATE makes re-runs
  no-ops; `task_acks_late` + idempotent transitions make worker retries
  safe.
- **Concurrency:** the sweep uses `FOR UPDATE SKIP LOCKED` (or short
  per-booking transactions) so it never blocks on — or deadlocks with —
  a user confirm/cancel in progress.

Rejected alternatives:

- *`apply_async(countdown=900)` per booking:* a broker flush or worker
  loss silently drops the task → tickets held forever. Would need a
  reconciliation sweep anyway.
- *Postgres `pg_cron` / triggers:* couples business logic to the DB and
  bypasses the service layer and audit history.

## 4. Authentication

- **JWT** access token (15 min) + refresh token (7 days), both signed with
  HS256; `type` claim distinguishes them so a refresh token can't be used
  as an access token.
- **Argon2id** password hashing via `argon2-cffi` (memory-hard, current
  OWASP recommendation).
- `user_id` and `role` are read from the verified token on every request;
  the client can never supply them.
- Login returns a generic `401` for bad credentials to avoid user
  enumeration.

## 5. API design choices

- **404 instead of 403** on `/bookings/{id}` for non-owners — don't leak
  existence of other users' bookings.
- **Events list is public but published-only**; draft visibility restricted
  to organizer/admin.
- **No client-supplied `available_tickets` or `organizer_id`** — both are
  server-controlled.
- **Pagination** (`limit`/`offset`) on all list endpoints; cursor
  pagination can be added later if needed.

## 6. Idempotency for booking creation (Phase 6)

`POST /bookings` accepts an optional `Idempotency-Key` header, stored in
the `idempotency_keys` table with `UNIQUE(user_id, operation, key)`.

- The record (request fingerprint + serialized response) is inserted in
  the **same transaction** as the booking, event decrement and history
  row. A replay therefore can never observe a booking without its
  idempotency record.
- Concurrent same-key requests serialize on the unique constraint: the
  loser gets `IntegrityError` on commit, rolls back (booking + decrement
  undone), then replays the winner's stored response.
- Same key + different payload is detected via a SHA-256 fingerprint of
  the canonical request → `409`.
- Retention: `expires_at = created_at + IDEMPOTENCY_KEY_TTL_HOURS`
  (default 24h); expired keys are overwritten on reuse. Only successful
  (2xx) responses are stored.

Rejected alternative: client-generated booking UUIDs as idempotency keys
— rejected because it couples the API contract to client UUID generation
and doesn't cover non-UUID payloads cleanly.

## 7. Admin safety rules (Phase 6)

- All `/admin/*` endpoints require the `ADMIN` role via `require_roles`.
- `PATCH /admin/users/{id}/role` refuses self-changes and demotion of the
  last active admin (both → `409`), preventing administrative lockout.
- Role changes do not touch `is_active`; deactivated users cannot
  authenticate regardless of role.

## 8. Security hardening decisions (Phase 7)

- **Rate limiting**: Redis fixed-window counters (`INCR` + `EXPIRE`)
  rather than sliding windows — simpler and sufficient for auth/booking
  abuse control. Keys contain only scope + bucketed identity (IP or user
  id), never tokens or emails. Fail-open is the default so a Redis outage
  cannot lock users out of login/booking; `RATE_LIMIT_FAIL_OPEN=false`
  opts into fail-closed 503s. `X-Forwarded-For` is ignored unless
  `TRUST_PROXY_HEADERS=true` because clients can spoof it.
- **HSTS**: emitted only when `ENVIRONMENT=production` **and**
  `HSTS_MAX_AGE_SECONDS > 0` — never on local HTTP.
- **CSP**: deliberately not set. The API returns JSON only; the single
  HTML surface is FastAPI's Swagger UI which needs its own inline
  assets, and a restrictive CSP would break it without protecting the
  JSON API.
- **JWT algorithm allowlist**: `JWT_ALGORITHM` is validated against
  HS256/384/512 at startup so `none` or asymmetric-confusion values
  cannot be configured.
- **Production guard**: `Settings` raises at startup when
  `ENVIRONMENT=production` with a placeholder/short JWT secret or
  `DEBUG=true`.
- **Error sanitization**: the 422 handler strips `input`/`ctx.input`
  from Pydantic errors so submitted secrets are not echoed; a catch-all
  handler returns a generic 500.
- **Body-size enforcement**: `MaxRequestBodyMiddleware` is pure ASGI and
  buffers request bodies up to the limit before dispatch, covering both
  `Content-Length` and chunked transfer encoding (and dishonest
  Content-Length values). Safe because no endpoint streams request
  bodies; memory is capped at the configured limit.
- **Event mutation locking**: `PATCH`, `DELETE` and publish/unpublish
  all take `SELECT ... FOR UPDATE` on the event row, the same lock used
  by booking creation — so deletes cannot race an in-flight booking
  (previously a delete could hit an FK violation → 500) and status flips
  serialize with reservations.
- **Last-admin protection**: the active-admin count is taken with
  `FOR UPDATE` row locks so two concurrent demotions cannot both pass
  the `count > 1` check and leave zero admins.
- **Refresh tokens remain stateless** (see §9 deferred items): no
  revocation or reuse detection — documented limitation.

## 9. Deliberately deferred

- Payments — bookings are reservation-only in this phase.
- Refunds, booking transfers, waitlists, seating maps.
- Refresh-token rotation/revocation store (stateless JWT for now). The
  `/auth/refresh` endpoint issues a new access **and** refresh token pair,
  but because tokens are stateless, a stolen refresh token remains valid
  until its `exp` — there is no server-side revocation or reuse detection.
  Acceptable for this phase; add a `token_version` on `users` or a Redis
  denylist if the threat model requires it.
- Event images, rich text, i18n.
