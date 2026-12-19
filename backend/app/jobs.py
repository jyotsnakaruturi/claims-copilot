"""
Background jobs: every run of the claim workflow is a row in `jobs`, so failures are visible and retried.

Runs on the Celery worker (WORKFLOW_MODE=celery) or in the API process (inline). A crash is retried with a
growing delay (JOB_RETRY_SECONDS x 1, 2, 4...) up to JOB_MAX_ATTEMPTS; after that the claim goes to a person.
maintenance.py restarts jobs that were lost (worker killed, Redis restarted).
"""

from __future__ import annotations

import logging
import time

from fastapi import BackgroundTasks
from psycopg.types.json import Jsonb

from .config import settings
from .db import connect
from .events import assign, audit, notify_managers, set_status

log = logging.getLogger(__name__)


class RetryLater(Exception):
    """Raised by run_job() when the job failed and should run again after `seconds`."""

    def __init__(self, seconds: int, error: str):
        super().__init__(error)
        self.seconds = seconds


def create_job(claim_id: int, force: bool = False, conn=None) -> int:
    """With `conn` the job is saved in the caller's transaction, together with the claim it belongs to."""
    if conn is None:
        with connect() as own:
            return create_job(claim_id, force, own)
    return conn.execute("INSERT INTO jobs (claim_id, force, max_attempts) VALUES (%s, %s, %s) RETURNING id",
                        (claim_id, force, settings.job_max_attempts)).fetchone()["id"]


def run_job(job_id: int) -> dict:
    """Runs one attempt and records the result. Raises RetryLater when it should be tried again."""
    from .workflow import run_claim_workflow
    with connect() as conn:
        job = conn.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = now(), next_retry_at = NULL "
                           "WHERE id = %s AND status IN ('queued', 'retrying') RETURNING *", (job_id,)).fetchone()
    if not job:
        return {"skipped": "This job already ran"}  # delivered twice
    try:
        # On a retry the claim is already in Processing, so the workflow must be told to continue anyway
        result = run_claim_workflow(job["claim_id"], job["force"] or job["attempts"] > 1)
    except Exception as e:
        log.exception("Job %s for claim %s failed (attempt %s)", job_id, job["claim_id"], job["attempts"])
        delay = fail(job, f"{type(e).__name__}: {e}")
        if delay is None:
            return {"failed": str(e)}
        raise RetryLater(delay, str(e)) from e
    with connect() as conn:
        conn.execute("UPDATE jobs SET status = 'succeeded', finished_at = now(), steps = %s, last_error = %s WHERE id = %s",
                     (Jsonb(result["steps"]), "; ".join(f"{k}: {v}" for k, v in result["errors"].items())[:1000] or None, job_id))
    return result


def fail(job: dict, error: str) -> int | None:
    """Records a failed attempt. Returns the delay before the next one, or None after the last attempt."""
    last = job["attempts"] >= job["max_attempts"]
    delay = settings.job_retry_seconds * 2 ** max(job["attempts"] - 1, 0)
    with connect() as conn:
        conn.execute("UPDATE jobs SET status = %s, last_error = %s, finished_at = CASE WHEN %s THEN now() END, "
                     "next_retry_at = CASE WHEN %s THEN NULL ELSE now() + make_interval(secs => %s) END WHERE id = %s",
                     ("failed" if last else "retrying", error[:1000], last, last, delay, job["id"]))
        if last:
            _hand_to_a_person(conn, job["claim_id"], error)
    return None if last else delay


def _hand_to_a_person(conn, claim_id: int, error: str) -> None:
    from .tools import pick_reviewer
    claim = conn.execute("SELECT * FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()
    if not claim or claim["status"] not in ("Submitted", "Processing"):
        return
    set_status(conn, claim_id, "Pending review")
    assign(conn, claim_id, pick_reviewer(conn, claim["tenant_id"], "approver", float(claim["claimed_amount"]))
           or pick_reviewer(conn, claim["tenant_id"], "manager", float(claim["claimed_amount"])), "auto",
           "The automatic checks could not finish")
    audit(conn, "workflow", None, "workflow_failed", "claim", claim_id, {"error": error[:300]},
          before={"status": claim["status"]}, after={"status": "Pending review"},
          reason="The automatic checks failed repeatedly; a person must check this claim")
    notify_managers(conn, claim["tenant_id"], claim_id,
                    f"The automatic checks failed for claim {claim['claim_number']}; it was sent to manual review.")


def run_with_retries(job_id: int) -> dict:
    """Inline mode: run the job here, waiting between attempts."""
    while True:
        try:
            return run_job(job_id)
        except RetryLater as e:
            time.sleep(e.seconds)


def start_job(job_id: int, claim_id: int, background: BackgroundTasks | None = None) -> str:
    if settings.workflow_mode == "celery":
        try:
            from .worker import process_claim
            process_claim.delay(claim_id, job_id=job_id)
            return "queued"
        except Exception as e:  # Redis down: do not lose the claim, run it here instead
            log.warning("Could not queue claim %s (%s); running inline", claim_id, e)
    if background is not None:
        background.add_task(run_with_retries, job_id)
        return "background"
    run_with_retries(job_id)
    return "inline"


def enqueue_claim(claim_id: int, background: BackgroundTasks | None = None, force: bool = False) -> str:
    return start_job(create_job(claim_id, force), claim_id, background)


def warm_up():
    """Load the workflow, embedding and fraud models once, in the background, so the first claim is not slow."""
    try:
        from . import workflow  # noqa: F401  (LangGraph and the MCP server take a few seconds to import)
        from .embeddings import embed
        embed(["warm up"])
        if not settings.fraud_service_url:
            from .fraud.model import load_bundle
            load_bundle()
        log.info("Models loaded")
    except Exception as e:
        log.warning("Model warm-up failed (will retry on first use): %s", e)
