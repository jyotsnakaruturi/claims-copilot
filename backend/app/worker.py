"""
Celery worker (Redis broker) for background jobs: the claim workflow (OCR, embeddings, fraud scoring,
summary, notifications). Run with ONE worker process so the embedding model is loaded only once:

    celery -A app.worker worker --concurrency=1 --loglevel=info      (from the backend folder)

On Windows add --pool=solo.
"""

from __future__ import annotations

from celery import Celery
from celery.signals import worker_ready

from .config import settings

celery_app = Celery("claims_copilot", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,              # a crashed job is retried, not lost
    worker_prefetch_multiplier=1,
    task_time_limit=900,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="process_claim", bind=True, max_retries=2, default_retry_delay=30)
def process_claim(self, claim_id: int, force: bool = False) -> dict:
    from .workflow import run_claim_workflow
    try:
        return run_claim_workflow(claim_id, force)
    except Exception as e:
        raise self.retry(exc=e)


@worker_ready.connect
def _warm_up(**_):
    """Load the models when the worker starts, not on the first claim."""
    from .jobs import warm_up
    warm_up()
