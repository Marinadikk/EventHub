"""Concurrency tests — run against real PostgreSQL (never SQLite).

These tests use threads/asyncio tasks hitting the API (or service layer)
simultaneously. Each scenario asserts on final DB state, not just HTTP
codes.

Scenarios:

1. LAST TICKET RACE
   Event with available_tickets = 1. Two different users POST /bookings
   with quantity=1 at the same time.
   Expected: exactly one 201, one 409. Final: available_tickets = 0,
   exactly one PENDING booking exists. Run N times / parametrized.

2. PARTIAL OVERLAP
   available = 3. User A books 2, User B books 2 concurrently.
   Expected: one succeeds, other gets 409. available ends at 1.

3. SAME USER DOUBLE-SUBMIT
   Same user fires two identical POST /bookings rapidly (double-click /
   retry). Expected: either one booking or two bookings that don't exceed
   capacity — no duplicate reservation beyond what was requested. If a
   client-supplied idempotency key is added later, assert dedup; for now
   assert capacity invariant holds.

4. CONFIRM vs EXPIRE RACE
   Booking at expires_at boundary. One thread calls confirm, the sweep
   task runs concurrently.
   Expected: exactly one wins. Either CONFIRMED (tickets stay deducted)
   or EXPIRED (tickets released once). Never both, never released twice.
   Assert available_tickets final value and single history transition.

5. CANCEL vs EXPIRE RACE
   Same as 4 with cancel. Expected: CANCELLED xor EXPIRED, tickets
   released exactly once.

6. DOUBLE SWEEP
   Run expire_pending_bookings twice concurrently / sequentially.
   Expected: bookings expired once, available_tickets incremented once.

7. CONFIRM vs CANCEL RACE (same user, two tabs)
   Expected: exactly one transition succeeds; the loser gets 409.
   Tickets released at most once.

8. CREATE vs PUBLISH/CANCEL
   Booking attempt concurrent with event cancellation/publish.
   Expected: booking either succeeds on a published event or fails 409;
   never books a cancelled/draft event.

Helpers needed (Phase 6):
- `make_concurrent_requests(coro_fn, n)` — asyncio.gather wrapper.
- DB state assertions via a fresh session after requests complete.
- Deterministic expiry: manipulate expires_at directly in DB rather than
  sleeping 15 minutes.
"""
