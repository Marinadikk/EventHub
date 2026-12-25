"""Integration tests for booking validation and lifecycle (Phase 4).

Planned cases:

Validation:
- quantity must be positive int (0, -1 → 422; DB CHECK as backstop).
- cannot book draft or cancelled event → 409.
- quantity > available_tickets → 409, and available_tickets unchanged.
- user_id/organizer_id in request body are ignored — booking always
  belongs to the JWT user.

Ownership & visibility:
- GET /bookings/my returns only caller's bookings.
- GET /bookings/{id}: owner OK; other user → 404; event organizer → 200;
  admin → 200.
- confirm/cancel by non-owner → 404.

Lifecycle:
- create → pending, expires_at ≈ now+15min, tickets deducted.
- confirm before expiry → confirmed, confirmed_at set, tickets stay deducted.
- confirm after expires_at → 409 (even if sweep hasn't run).
- cancel pending → cancelled, tickets released once.
- confirm a confirmed booking → 409; cancel a confirmed → 409;
  confirm/cancel cancelled or expired → 409.
- history: every transition appends booking_status_history row with
  correct old/new status.
- GET /organizer/events/{id}/bookings lists bookings for own event only.
"""
