"""
Celery worker (Redis broker) for background jobs: the claim workflow (OCR, embeddings, fraud scoring,
summary, notifications). Run with ONE worker process so the embedding model is loaded only once:

    celery -A app.worker worker --concurrency=1 --loglevel=info      (from the backend folder)

On Windows add --pool=solo.
"""

from __future__ import annotations

import threading

from celery import Celery
from celery.signals import worker_process_init, worker_ready

from .config import settings

celery_app = Celery("claims_copilot", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,              # a crashed job is retried, not lost
    worker_prefetch_multiplier=1,
    task_time_limit=900,
    result_expires=3600,
    broker_connection_retry_on_startup=True,
)


@celery_app.task(name="process_claim", bind=True, max_retries=None)
def process_claim(self, claim_id: int, force: bool = False, job_id: int | None = None) -> dict:
    """jobs.py decides how often and when to retry, and records every attempt."""
    from .jobs import RetryLater, create_job, run_job
    job_id = job_id or create_job(claim_id, force)
    try:
        return run_job(job_id)
    except RetryLater as e:
        raise self.retry(args=(claim_id, force, job_id), kwargs={}, countdown=e.seconds, exc=e)


@celery_app.task(name="complete_checks")
def complete_checks(claim_id: int) -> bool:
    """One claim at a time, so a new claim never waits long behind older ones."""
    from .missing_checks import complete, log
    try:
        return complete(claim_id)
    except Exception as e:  # maintenance.py sends it again
        log.warning("Could not add the missing checks to claim %s: %s", claim_id, e)
        return False


# Load the models when the worker starts, not on the first claim, and only in the process that runs claims.

def _warm_up_in_background():
    from .jobs import warm_up
    threading.Thread(target=warm_up, name="warm-up", daemon=True).start()


@worker_process_init.connect
def _warm_up_pool_process(**_):
    """Prefork pool (Linux, Docker): claims run in a child process. A thread, because the child must start
    within a few seconds; loading the models in the parent instead would only hold a second, unused copy."""
    _warm_up_in_background()


@worker_ready.connect
def _warm_up_solo(sender=None, **_):
    """Solo pool (Windows: --pool=solo): claims run in the main process itself."""
    pool = getattr(getattr(sender, "controller", None), "pool_cls", "")
    if "solo" in str(getattr(pool, "__module__", pool)).lower():
        _warm_up_in_background()
