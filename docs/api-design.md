# API design

Base URL: `/api/v1`. All request/response bodies are JSON. Authenticated
endpoints use `Authorization: Bearer <access_token>`.

## Conventions

- Validation errors → `422` with `{"detail": [...]}` (submitted input
  values are stripped from error details).
- Domain errors → `400`/`403`/`404`/`409`/`413`/`429`/`500` with
  `{"detail": "..."}`; unhandled errors return a generic 500.
- `POST /auth/register`, `/auth/login`, `/auth/refresh` are rate limited
  per client IP and `POST /bookings` per user; exceeding the limit →
  `429` with a `Retry-After` header (see README "Security").
- List endpoints support `limit`/`offset` pagination (defaults 20/0, max 100).
- IDs are UUIDs. Timestamps are ISO 8601 with timezone.

## Authentication

### `POST /auth/register`

Public. Creates a `USER` account.

Request:

```json
{
  "email": "user@example.com",
  "password": "min-8-chars",
  "full_name": "Jane Doe"
}
```

Response `201` (implemented shape — user object nested with tokens):

```json
{
  "user": {
    "id": "uuid",
    "email": "user@example.com",
    "full_name": "Jane Doe",
    "role": "user",
    "is_active": true,
    "created_at": "2026-12-25T20:00:00Z"
  },
  "access_token": "...",
  "refresh_token": "...",
  "token_type": "bearer"
}
```

Notes on implemented behavior:

- `role` is always `user`; any client-supplied `role`/`user_id` fields are
  ignored (Pydantic drops unknown fields).
- Emails are normalized (trimmed, lowercased) before storage and lookup,
  so `User@Example.com` and `user@example.com` are the same account.
- Duplicate email → `409`. Passwords are Argon2id-hashed; responses never
  contain `password_hash`.

Errors: `409` email already registered, `422` validation (weak password,
bad email).

### `POST /auth/login`

Public. Request: `{"email", "password"}` → same `AuthResponse` shape as
register. Errors: `401` invalid credentials (generic message — no user
enumeration), `403` if `is_active = false`.

### `POST /auth/refresh`

Public. Request: `{"refresh_token": "..."}` → `TokenResponse`
(`access_token`, `refresh_token`, `token_type`). The token must have
`type = "refresh"`; access tokens are rejected with `401`. Errors: `401`
invalid/expired/wrong-type token.

### `GET /auth/me`

Authenticated (`Bearer` access token). Returns `UserOut` for the caller —
the user is always resolved from the token subject and the database
record, never from client input. Errors: `401` missing/malformed/expired
token or non-access token type; `403` deactivated account.

## Events

### `GET /events` — implemented

Public. Lists **published** events only.

Query params: `q` (case-insensitive search over title and description),
`category_id`, `city` (case-insensitive substring), `starts_after`,
`starts_before` (ISO 8601, applied to `starts_at`), `limit` (1–100,
default 20), `offset` (default 0).

Response `200`: `EventListItem[]` ordered by `starts_at` ascending with
`id` as tiebreaker (stable pagination). List items omit `description`.

### `GET /events/{id}` — implemented

Public for `published` events. Draft/cancelled events are visible only to
their organizer or an admin (`403` otherwise, including for anonymous
callers). Response: full `EventOut` including `available_tickets`,
`status`, `category`, and `organizer` (`{id, full_name}`).

### `POST /events` — implemented

Roles: `organizer`, `admin` (`USER` → `403`, anonymous → `401`).

Request:

```json
{
  "title": "Neon Nights Festival",
  "description": "...",
  "venue": "Riverfront Park",
  "city": "Berlin",
  "starts_at": "2026-07-01T18:00:00Z",
  "ends_at": "2026-07-01T23:00:00Z",
  "ticket_capacity": 5000,
  "category_id": "uuid-or-null"
}
```

Validation (Pydantic + service):

- `title`/`venue`/`city`: 1–255/255/120 chars; `description`: non-empty.
- `starts_at`/`ends_at` must be **timezone-aware** (naive → `422`) and
  `ends_at > starts_at` (`422` on create).
- `ticket_capacity` must be a positive integer.
- `category_id`, if given, must reference an existing category → `404`.
- `available_tickets` and `organizer_id` are **never** client-supplied:
  availability is initialized to `ticket_capacity`, ownership is taken
  from the JWT user.

Response `201`: `EventOut` with `status = "draft"`.

### `PATCH /events/{id}` — implemented

Roles: `organizer` (own events only), `admin` (any event). Partial update
of the same fields. Rules:

- Merged `ends_at > starts_at` is re-validated → `409` on violation.
- Reducing `ticket_capacity` below already-sold tickets
  (`capacity - available_tickets`) → `409`; otherwise `available_tickets`
  is adjusted to `new_capacity - sold` so the DB CHECK constraints hold.
- Cancelled events are immutable → `409`.
- Unknown `category_id` → `404`.

### `DELETE /events/{id}` — implemented

Roles: `organizer` (own), `admin`. Hard delete, allowed only while the
event has **zero bookings** → `409` otherwise (unpublish instead).
Returns `204`.

### `POST /events/{id}/publish` — implemented

Roles: `organizer` (own), `admin`. `draft → published`; already published
→ `409`; cancelled → `409`.

### `POST /events/{id}/unpublish` — implemented (added in Phase 3)

Roles: `organizer` (own), `admin`. `published → draft` (back to
unpublished). Already draft → `409`; cancelled → `409`.

Note: there is currently no endpoint that transitions an event to
`cancelled`; the status exists in the schema for future use (e.g. admin
event cancellation). Unpublish covers the "take offline" requirement.

`EventOut` schema (abridged):

```json
{
  "id": "uuid",
  "title": "...",
  "venue": "...",
  "city": "...",
  "starts_at": "...",
  "ends_at": "...",
  "ticket_capacity": 5000,
  "available_tickets": 4998,
  "status": "published",
  "category": {"id": "uuid", "name": "Music"},
  "organizer": {"id": "uuid", "full_name": "..."},
  "created_at": "..."
}
```

## Bookings

### `POST /bookings` — implemented (Phase 4, idempotency added Phase 6)

Any authenticated user (`USER`, `ORGANIZER`, `ADMIN` — all roles may
book). Request:

```json
{ "event_id": "uuid", "quantity": 2 }
```

Optional header: `Idempotency-Key: <client-generated string>` (max 255
chars). See "Idempotency" below.

Response `201`:

```json
{
  "id": "uuid",
  "event": {"id": "uuid", "title": "...", "starts_at": "..."},
  "quantity": 2,
  "status": "pending",
  "expires_at": "2026-12-25T21:00:00Z",
  "confirmed_at": null,
  "created_at": "..."
}
```

Business rules enforced server-side (single transaction, event row locked
`FOR UPDATE`):

- Event must exist → `404`; must be `published` → `409`; must not have
  started (`starts_at > now`) → `409`.
- `quantity` positive integer → `422`; `quantity <= available_tickets`
  checked **under the row lock** → `409`.
- `expires_at = now + BOOKING_EXPIRATION_MINUTES` (default 15 min).
- `user_id` always from JWT; client-supplied `user_id` is ignored.
- Creates booking (`PENDING`) + decrements `available_tickets` + writes
  initial `booking_status_history` row atomically; any failure rolls back
  everything.

### `GET /bookings/my` — implemented

Authenticated. Caller's own bookings, newest first (`created_at` desc,
`id` tiebreaker). Query: `status`, `limit` (1–100, default 20), `offset`.
Response: `BookingOut[]`.

### `GET /bookings/{id}` — implemented

Authenticated. Visible to the booking owner, the event's organizer, or an
admin; everyone else gets `404` (existence is not leaked). `404` for
nonexistent bookings.

### `POST /bookings/{id}/confirm` — implemented (Phase 5)

Owner only (`user_id` must match the JWT user; others → `404`).
`pending → confirmed`, only while `now() < expires_at` — an overdue
pending booking is rejected with `409` even if the expiration sweep has
not run yet. Sets `confirmed_at`. Does **not** change
`events.available_tickets` (tickets were reserved at creation).
Errors: `404` not owner / nonexistent, `409` not pending or expired.

### `POST /bookings/{id}/cancel` — implemented (Phase 5)

Owner only. `pending → cancelled`; releases `quantity` tickets back to
`events.available_tickets` in the same transaction. Works even on overdue
pending bookings (a late sweep does not block user cancellation).
Errors: `404` not owner / nonexistent, `409` booking not pending.

## Idempotency — implemented (Phase 6)

`POST /bookings` accepts an optional `Idempotency-Key` header. Semantics:

- Keys are scoped to `(user_id, operation="create_booking", key)` — the
  same key string is independent per user and per operation.
- First request with a key executes normally; the response (status +
  body) is stored in `idempotency_keys` **in the same transaction** as
  the booking, so a replay can never see a booking without its record.
- Repeating the same key with the same payload returns the stored
  response verbatim (same booking id, `201`) without decrementing
  inventory again — even if the booking's status has since changed.
- Same key + different payload → `409`.
- Concurrent requests with the same key: the `UNIQUE(user_id, operation,
  key)` constraint serializes them; the loser rolls back its booking and
  inventory decrement, then replays the winner's stored response.
- Retention: records carry `expires_at = created_at +
  IDEMPOTENCY_KEY_TTL_HOURS` (default 24h). Expired records are treated as
  absent and overwritten on next use; a periodic cleanup job can be added
  later without schema changes.
- Only successful creations are stored — validation/business failures are
  not replayed (a corrected retry executes normally).

`BookingOut` schema (implemented):

```json
{
  "id": "uuid",
  "event": {"id": "uuid", "title": "...", "starts_at": "..."},
  "quantity": 2,
  "status": "pending",
  "expires_at": "...",
  "confirmed_at": null,
  "created_at": "..."
}
```

## Categories — implemented (Phase 3 addition)

The original spec referenced categories but defined no endpoints; the
minimal surface needed by events was added.

### `GET /categories`

Public. Returns all categories ordered by name: `{id, name, slug,
description}`.

### `POST /categories`

Admin only (`organizer`/`user` → `403`, anonymous → `401`). Request:
`{"name", "description"?}`. The `slug` is generated server-side from the
name (ASCII slugify). Duplicate slug → `409`. Response `201`:
`CategoryOut`.

## Organizer

### `GET /organizer/events` — implemented

Roles: `organizer`, `admin`. Organizers see only their own events in all
statuses (draft/published). Admins see all events, optionally filtered by
`organizer_id` and `status`. Query: `organizer_id` (admin only), `status`,
`limit`, `offset`. Response: `EventListItem[]` ordered by `created_at`
descending.

### `GET /organizer/events/{id}/bookings` — implemented (Phase 6)

Roles: `organizer` (own events only), `admin` (any event). Lists bookings
for the event as `BookingWithUserOut[]` — booking fields plus
`user: {id, full_name, email}`. Query: `status`, `limit` (1–100, default
20), `offset`. Ordered by `created_at` desc, `id` asc. `404` if the event
doesn't exist; `403` if it belongs to another organizer; `401`
unauthenticated; `403` for `USER` role.

## Admin — implemented (Phase 6)

All endpoints require `ADMIN` (`USER`/`ORGANIZER` → `403`, anonymous →
`401`). Responses never include `password_hash` or tokens.

### `GET /admin/users`

Paginated user list. Query: `role`, `is_active`, `limit`, `offset`.
Ordered by `created_at` desc.

### `GET /admin/users/{id}`

Single user detail (`UserOut`). `404` if nonexistent.

### `PATCH /admin/users/{id}/role`

Request: `{"role": "user"|"organizer"|"admin"}`. Guards:

- Self-change → `409` (an admin cannot change their own role).
- Demoting the last active admin → `409`.
- Nonexistent user → `404`.
- Role changes apply to deactivated users as well; deactivation always
  blocks authentication regardless of role.

### `GET /admin/bookings`

Paginated booking list across all users/events as
`BookingWithUserOut[]`. Query: `status`, `event_id`, `user_id`, `limit`,
`offset`.

### `GET /admin/bookings/{id}`

Single booking detail (`BookingWithUserOut`). `404` if nonexistent.

## Endpoint summary

| Method | Path                                | Auth          | Roles            |
|--------|-------------------------------------|---------------|------------------|
| POST   | /auth/register                      | —             | public           |
| POST   | /auth/login                         | —             | public           |
| POST   | /auth/refresh                       | —             | public           |
| GET    | /auth/me                            | Bearer        | any authenticated|
| GET    | /events                             | —             | public           |
| GET    | /events/{id}                        | optional      | public/owner/admin |
| POST   | /events                             | Bearer        | organizer, admin |
| PATCH  | /events/{id}                        | Bearer        | owner, admin     |
| DELETE | /events/{id}                        | Bearer        | owner, admin     |
| POST   | /events/{id}/publish                | Bearer        | owner, admin     |
| POST   | /events/{id}/unpublish              | Bearer        | owner, admin     |
| GET    | /categories                         | —             | public           |
| POST   | /categories                         | Bearer        | admin            |
| POST   | /bookings                           | Bearer        | user+            |
| GET    | /bookings/my                        | Bearer        | user+            |
| GET    | /bookings/{id}                      | Bearer        | owner/org/admin  |
| POST   | /bookings/{id}/confirm              | Bearer        | owner            |
| POST   | /bookings/{id}/cancel               | Bearer        | owner            |
| GET    | /organizer/events                   | Bearer        | organizer, admin |
| GET    | /organizer/events/{id}/bookings     | Bearer        | owner, admin     |
| GET    | /admin/users                        | Bearer        | admin            |
| GET    | /admin/users/{id}                   | Bearer        | admin            |
| PATCH  | /admin/users/{id}/role              | Bearer        | admin            |
| GET    | /admin/bookings                     | Bearer        | admin            |
| GET    | /admin/bookings/{id}                | Bearer        | admin            |
