"""Booking expiration worker (skeleton — implemented in a later phase).

Design (see docs/booking-lifecycle.md and docs/technical-decisions.md):

1. A Celery Beat task `expire_pending_bookings` runs every
   BOOKING_EXPIRATION_SWEEP_INTERVAL seconds (default 60s). It is a
   *sweep*, not a per-booking delayed task — a missed or late sweep only
   delays expiry, it never loses it, because `expires_at` is stored on the row.

2. The task selects PENDING bookings with expires_at < now(), locking each
   row FOR UPDATE SKIP LOCKED (or processes them one-by-one inside short
   transactions) and transitions them to EXPIRED while incrementing
   events.available_tickets by booking.quantity — inside the same
   transaction as the status change.

3. Status changes go through the same `transition_booking` service used by
   the API, so the PENDING -> EXPIRED transition writes a
   booking_status_history row and releases tickets exactly once. The DB
   constraint `status = 'pending'` predicate on the UPDATE makes the release
   idempotent: a duplicate task execution affects zero rows.

4. If a user confirms a booking at the same moment the sweep runs, row
   locking + the conditional UPDATE guarantee only one of the two wins;
   the loser either sees a non-PENDING status (409) or expires safely.

5. Retries: task-level retry only for transient infra errors; the business
   transition itself is idempotent so re-running a completed sweep is a
   no-op.
"""
