from celery import Celery

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "eventhub",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.tasks.booking_tasks"],
)

celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "expire-pending-bookings": {
            "task": "app.tasks.booking_tasks.expire_pending_bookings",
            "schedule": settings.booking_expiration_sweep_interval,
        },
    },
)
