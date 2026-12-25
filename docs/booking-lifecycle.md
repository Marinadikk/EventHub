# Booking lifecycle

## State machine

```mermaid
stateDiagram-v2
    [*] --> PENDING : booking created
    PENDING --> CONFIRMED : user confirms (before expiry)
    PENDING --> CANCELLED : user cancels
    PENDING --> EXPIRED : expires_at passed (Celery sweep)
    CONFIRMED --> [*]
    CANCELLED --> [*]
    EXPIRED --> [*]
```

Terminal states (`CONFIRMED`, `CANCELLED`, `EXPIRED`) cannot be changed by
ordinary user operations. Admin operations are limited to viewing; there is
no user-facing path out of a terminal state in this phase.

## States

| Status      | Meaning                                                        |
|-------------|----------------------------------------------------------------|
| `pending`   | Tickets reserved (`available_tickets` already decremented). User has `BOOKING_EXPIRATION_MINUTES` (default 15) to confirm. |
| `confirmed` | Reservation is final; tickets remain deducted.                 |
| `cancelled` | User cancelled; reserved tickets released exactly once.        |
| `expired`   | Reservation window elapsed; tickets released exactly once.     |

## Ticket accounting per transition

| Transition            | `available_tickets` | History row |
|-----------------------|---------------------|-------------|
| create → PENDING      | `−quantity`         | `NULL → pending` |
| PENDING → CONFIRMED   | unchanged           | `pending → confirmed`, `confirmed_at` set |
| PENDING → CANCELLED   | `+quantity`         | `pending → cancelled` |
| PENDING → EXPIRED     | `+quantity`         | `pending → expired`   |

`+quantity` happens exactly once per booking: the UPDATE that performs the
transition includes `WHERE status = 'pending'`, so any second attempt
(cancel after expiry, duplicate worker run, retry) matches zero rows and
releases nothing.

## Transition rules

**Create booking**
- Authenticated user only; `user_id` comes from the JWT.
- Event must exist and have `status = 'published'` (drafts and cancelled
  events are not bookable).
- `quantity` must be a positive integer (schema + CHECK constraint).
- `quantity <= events.available_tickets` — enforced atomically under a row
  lock, not by a pre-check alone.
- `expires_at = now() + BOOKING_EXPIRATION_MINUTES`.

**Confirm**
- Only the booking owner.
- Only from `PENDING` and only while `now() < expires_at`. An expired
  PENDING booking cannot be confirmed — the sweep will move it to EXPIRED.
- Sets `status = confirmed`, `confirmed_at = now()`.

**Cancel**
- Only the booking owner.
- Only from `PENDING`. Confirmed bookings cannot be cancelled through the
  user API.
- Releases `quantity` tickets in the same transaction.

**Expire (worker)**
- Sweep task finds `PENDING` bookings with `expires_at <= now()`.
- Each booking is transitioned `PENDING → EXPIRED` and its tickets released
  in one transaction.
- If the user confirms concurrently, row locking ensures exactly one
  transition wins.

## Late-running sweep behavior

The expiration is **state-based, not timer-based**: the worker checks
`expires_at` stored on the row rather than relying on a delayed task firing
on time. If Celery Beat or the worker is down for an hour:

- Bookings past `expires_at` remain `PENDING` in the DB, but they are
  *effectively* expired: the confirm endpoint rejects them because
  `now() >= expires_at`.
- When the worker recovers, the next sweep expires them all and releases
  the tickets. Nothing is lost; availability is only restored late.
- Reserved-but-expired tickets being held longer than 15 minutes is an
  accepted trade-off of the sweep design; per-booking `apply_async(countdown=...)`
  tasks were rejected because they can be lost entirely on broker/worker
  failure.

## Race conditions

All transitions share one implementation (`transition_booking` service):

1. `SELECT ... FOR UPDATE` on the booking row.
2. Verify current status is `PENDING` (and `expires_at` for confirm).
3. UPDATE status + INSERT history row + adjust `events.available_tickets`
   — all in the same transaction.
4. Commit or roll back everything.

Concurrent confirm + expire, cancel + expire, or duplicate worker runs all
serialize on the row lock; the loser observes a non-PENDING status and
fails with 409 / affects 0 rows. Tickets can never be released twice.
