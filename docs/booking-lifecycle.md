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

## Booking creation (implemented, Phase 4)

`POST /bookings` runs in a single transaction:

```sql
BEGIN;
SELECT ... FROM events WHERE id = :event_id FOR UPDATE;  -- serialize per event
-- checks: status = 'published', starts_at > now(), quantity <= available_tickets
UPDATE events SET available_tickets = available_tickets - :qty WHERE id = :event_id;
INSERT INTO bookings (..., status='pending', expires_at=now()+interval '15 minutes');
INSERT INTO booking_status_history (booking_id, old_status=NULL, new_status='pending');
COMMIT;
```

All writes commit or roll back together — a booking can never exist without
its inventory decrement, and vice versa. The event row lock means the
availability check always sees the latest committed counter; the DB CHECK
constraints (`available_tickets >= 0`, `<= ticket_capacity`) are the final
safeguard.

Event capacity edits (`PATCH /events/{id}`) take the same `FOR UPDATE`
lock on the event row before recomputing `available_tickets`, so a
capacity change can never interleave with a booking reservation.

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

## Transitions (implemented, Phase 5)

All lifecycle writes go through `app/services/booking_service.py`:

- `confirm_booking` — owner only; locks the booking row `FOR UPDATE`,
  rechecks `PENDING` and `expires_at > now()`, sets `CONFIRMED` +
  `confirmed_at`. No inventory change.
- `cancel_booking` — owner only; same booking lock, rechecks `PENDING`,
  then `_transition_to_terminal` releases tickets.
- `expire_booking` — worker path; booking lock with `SKIP LOCKED` so it
  never waits behind (or deadlocks with) a user operation, rechecks
  `PENDING`, then the same release path with target `EXPIRED`.

**Locking order (deadlock safety):** every operation that touches both
tables locks the *booking* row first, then the *event* row. Booking
creation and event `PATCH` lock only the event row and never touch
booking rows, so no lock cycle can form.

Every transition rechecks `status = 'pending'` *after* acquiring the lock
and writes its `booking_status_history` row in the same transaction as the
status change and inventory adjustment. The conditional nature of the
check (plus row locking) means confirm+expire, cancel+expire,
confirm+cancel, double cancel and duplicate worker runs all serialize:
exactly one transition wins and tickets are released at most once.

## Expiration sweep (implemented)

`app/tasks/booking_tasks.py::expire_pending_bookings` runs via Celery Beat
every `BOOKING_EXPIRATION_SWEEP_INTERVAL` seconds (default 60). Each run:

1. Selects up to `BATCH_SIZE` (200) `PENDING` booking IDs with
   `expires_at <= now()`, oldest first.
2. For each ID, `expire_booking` locks the row `FOR UPDATE SKIP LOCKED`
   and commits independently — one slow/locked booking never blocks the
   batch, and multiple workers can run concurrently without duplicate
   work (a second worker skips rows the first has locked or already
   expired).
3. Returns the number expired; safe to retry — already-terminal bookings
   are filtered out by the status predicate and rechecked under the lock.

Late-sweep behavior is unchanged: expiry is derived from the stored
`expires_at`, so downtime only delays expiry. The confirm endpoint
rejects overdue pending bookings even before the sweep runs.
