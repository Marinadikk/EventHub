# API design

Base URL: `/api/v1`. All request/response bodies are JSON. Authenticated
endpoints use `Authorization: Bearer <access_token>`.

## Conventions

- Validation errors → `422` with FastAPI's default error body.
- Domain errors → `400`/`403`/`404`/`409` with `{"detail": "..."}`.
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

### `GET /events`

Public. Lists published events only.

Query params: `category_id`, `city`, `starts_after`, `starts_before`,
`limit`, `offset`.

Response `200`: paginated list of `EventOut` (see schema below). Summary
card fields only — no description body in list views.

### `GET /events/{id}`

Public for `published` events. Drafts/cancelled events are visible only to
their organizer or an admin (`403` otherwise). Response: full `EventOut`
plus `available_tickets` and `status`.

### `POST /events`

Organizer or admin. Request:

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

`available_tickets` is **not** client-supplied — it is initialized to
`ticket_capacity` server-side. Response `201`: `EventOut` with
`status = "draft"`.

### `PATCH /events/{id}`

Organizer (own events only) or admin. Partial update of the same fields.
`ticket_capacity` may be changed; `available_tickets` is adjusted
server-side so the invariant `available <= capacity` is preserved
(reducing capacity below already-sold tickets → `409`).
Cancelled events are immutable → `409`.

### `DELETE /events/{id}`

Organizer (own events only) or admin. Soft approach for Phase 2: deletion
is allowed only for events with **zero bookings** (hard delete); otherwise
`409` — the organizer should cancel the event instead. (Final policy
confirmed in implementation phase.)

### `POST /events/{id}/publish`

Organizer (own events only) or admin. Transitions `draft → published`.
Validation: `ends_at > starts_at`, capacity > 0. Already-published → `409`;
cancelled events cannot be published → `409`.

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

### `POST /bookings`

Authenticated user. Request:

```json
{ "event_id": "uuid", "quantity": 2 }
```

Response `201`:

```json
{
  "id": "uuid",
  "event_id": "uuid",
  "quantity": 2,
  "status": "pending",
  "expires_at": "2026-12-25T21:00:00Z",
  "created_at": "..."
}
```

Business rules enforced server-side:

- Event must be `published` → else `409`.
- `quantity` positive integer → `422` / DB CHECK.
- Atomic availability check under `SELECT ... FOR UPDATE`; insufficient
  tickets → `409`.
- `user_id` always from JWT; any client-supplied user field is ignored.

### `GET /bookings/my`

Authenticated user. The caller's own bookings, newest first. Query:
`status`, `limit`, `offset`. Response: list of `BookingOut`.

### `GET /bookings/{id}`

Authenticated. Returns the booking if the caller is the owner, the event's
organizer, or an admin; otherwise `404` (not `403` — avoid leaking the
existence of other users' bookings).

### `POST /bookings/{id}/confirm`

Owner only. `pending → confirmed`, only before `expires_at`.
Errors: `404` not owner, `409` already terminal or past expiry.

### `POST /bookings/{id}/cancel`

Owner only. `pending → cancelled`; releases tickets atomically.
Errors: `404` not owner, `409` booking not pending.

`BookingOut` schema (abridged):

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

## Organizer

### `GET /organizer/events`

Organizer or admin. Lists events where `organizer_id` = caller (admins see
all events with an optional `organizer_id` filter). Same `EventOut` shape.

### `GET /organizer/events/{id}/bookings`

Organizer (own events only) or admin. Lists bookings for the event with
user info (`user.email`, `user.full_name`), quantity, status, timestamps.
Pagination supported. `404` if the event doesn't exist; `403` if it belongs
to another organizer.

## Admin

### `GET /admin/users`

Admin only. Paginated user list (`id`, `email`, `full_name`, `role`,
`is_active`, `created_at`). Query: `role`, `is_active`, `limit`, `offset`.

### `GET /admin/bookings`

Admin only. Paginated booking list across all users/events with filters
`status`, `event_id`, `user_id`.

### `PATCH /admin/users/{id}/role`

Admin only. Request: `{"role": "organizer"}`. Self-demotion protection:
an admin cannot change their own role → `409`. Cannot modify a nonexistent
user → `404`.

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
| POST   | /bookings                           | Bearer        | user+            |
| GET    | /bookings/my                        | Bearer        | user+            |
| GET    | /bookings/{id}                      | Bearer        | owner/org/admin  |
| POST   | /bookings/{id}/confirm              | Bearer        | owner            |
| POST   | /bookings/{id}/cancel               | Bearer        | owner            |
| GET    | /organizer/events                   | Bearer        | organizer, admin |
| GET    | /organizer/events/{id}/bookings     | Bearer        | owner, admin     |
| GET    | /admin/users                        | Bearer        | admin            |
| GET    | /admin/bookings                     | Bearer        | admin            |
| PATCH  | /admin/users/{id}/role              | Bearer        | admin            |
