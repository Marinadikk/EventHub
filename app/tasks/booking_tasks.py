"""Booking expiration worker.

Design (docs/booking-lifecycle.md, docs/technical-decisions.md):

- Celery Beat runs `expire_pending_bookings` every
  BOOKING_EXPIRATION_SWEEP_INTERVAL seconds (default 60s). It is a sweep,
  not a per-booking delayed task: `expires_at` lives on the row, so a late
  or missed sweep only delays expiry — it never loses it.
- The sweep selects PENDING bookings past `expires_at` and processes them
  in batches. Each booking is expired in its own transaction via
  `booking_service.expire_booking`, which takes the booking row lock with
  SKIP LOCKED and rechecks status — concurrent user confirm/cancel or a
  second worker can never cause a double release.
- Correctness does not depend on the task running on time: the confirm
  endpoint rejects bookings past `expires_at` even if the sweep hasn't
  run yet.

Observability: every run logs candidate/expired/skipped/failed counts at
INFO level; per-booking failures are logged with the booking id and the
exception, then the sweep continues (the failed booking is retried on the
next run because it remains PENDING and expired).
"""

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.booking import Booking, BookingStatus
from app.services import booking_service
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)

BATCH_SIZE = 200


def expire_pending_bookings_sweep(db: Session) -> dict[str, int]:
    """Expire one batch of overdue PENDING bookings.

    Returns counts for observability: ``candidates``, ``expired``,
    ``skipped`` (locked or already terminal), ``failed``. Kept separate
    from the Celery task wrapper so tests can pass any session."""
    now = datetime.now(UTC)
    booking_ids = list(
        db.scalars(
            select(Booking.id)
            .where(Booking.status == BookingStatus.PENDING)
            .where(Booking.expires_at <= now)
            .order_by(Booking.expires_at.asc())
            .limit(BATCH_SIZE)
        )
    )

    counts = {"candidates": len(booking_ids), "expired": 0, "skipped": 0, "failed": 0}
    for booking_id in booking_ids:
        try:
            if booking_service.expire_booking(db, booking_id):
                counts["expired"] += 1
            else:
                counts["skipped"] += 1
        except Exception:
            db.rollback()
            counts["failed"] += 1
            logger.exception(
                "Failed to expire booking %s; will retry on next sweep", booking_id
            )
    return counts


@celery_app.task(name="app.tasks.booking_tasks.expire_pending_bookings")  # type: ignore[untyped-decorator]
def expire_pending_bookings() -> dict[str, int]:
    db = SessionLocal()
    try:
        counts = expire_pending_bookings_sweep(db)
        logger.info(
            "expire_pending_bookings done: candidates=%(candidates)d "
            "expired=%(expired)d skipped=%(skipped)d failed=%(failed)d",
            counts,
        )
        return counts
    finally:
        db.close()
