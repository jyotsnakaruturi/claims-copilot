"""
Housekeeping, every MAINTENANCE_MINUTES from a thread in the API.

- claims and jobs that got lost (worker killed, Redis restarted) run again;
- payments without an answer from the gateway: look up the receipt, then finish or retry with the same key;
- document requests past their due date: one reminder to the customer, one note to the reviewer;
- claims without a fraud score, or with a score of the earlier model, are scored by the current model;
- claims without a policy check, duplicate check or summary get them (missing_checks.py).
"""

from __future__ import annotations

import logging
import threading

import psycopg

from . import payments
from .config import settings
from .db import connect
from .events import audit, notify

log = logging.getLogger(__name__)
LOCK_ID = 727_002  # only one process does this at a time
RESCORE_PER_RUN = 50


def restart_lost_jobs() -> int:
    from .jobs import create_job, fail, start_job
    stuck = {"minutes": settings.job_stuck_minutes}
    with connect() as conn:
        dead = conn.execute("SELECT * FROM jobs WHERE status = 'running' AND started_at < now() - make_interval(mins => %(minutes)s)",
                            stuck).fetchall()
    for job in dead:  # counts as a failed attempt, so a claim that kills the worker does not loop forever
        fail(job, f"No result after {settings.job_stuck_minutes} minutes (worker stopped?)")
    with connect() as conn:
        waiting = conn.execute(
            "UPDATE jobs SET queued_at = now(), next_retry_at = NULL WHERE (status = 'retrying' AND next_retry_at < now() - interval '1 minute') "
            "OR (status = 'queued' AND queued_at < now() - make_interval(mins => %(minutes)s)) RETURNING id, claim_id", stuck).fetchall()
        orphans = conn.execute(
            "SELECT id FROM claims c WHERE status = 'Processing' AND status_since < now() - make_interval(mins => %(minutes)s) "
            "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.claim_id = c.id AND j.status IN ('queued', 'running', 'retrying'))",
            stuck).fetchall()
    for job in waiting:
        start_job(job["id"], job["claim_id"])
    for claim in orphans:
        start_job(create_job(claim["id"], force=True), claim["id"])
    return len(dead) + len(waiting) + len(orphans)


def recover_payments() -> int:
    with connect() as conn:
        rows = conn.execute("SELECT claim_id FROM payments WHERE status = 'initiated' AND created_at < now() - interval '1 minute' "
                            "ORDER BY id LIMIT 20").fetchall()
    done = 0
    for row in rows:
        try:
            with connect() as conn:
                done += payments.pay_claim(conn, row["claim_id"], "payment_recovery")["status"] == "completed"
        except Exception as e:
            log.warning("Payment recovery for claim %s failed: %s", row["claim_id"], e)
    return done


def remind_overdue_documents() -> int:
    from . import clock
    with connect() as conn:
        rows = conn.execute(
            "UPDATE document_requests r SET reminded_at = now() FROM claims c WHERE c.id = r.claim_id AND r.status = 'open' "
            "AND r.reminded_at IS NULL AND r.due_date < %s AND c.status = 'Awaiting documents' "
            "RETURNING r.claim_id, r.due_date, r.message, r.requested_by, c.customer_id, c.claim_number", (clock.today(),)).fetchall()
        for r in rows:
            notify(conn, r["customer_id"], r["claim_id"], f"Reminder: the documents for claim {r['claim_number']} were due on "
                                                          f"{r['due_date']:%d/%m/%Y}. {r['message']}")
            if r["requested_by"]:
                notify(conn, r["requested_by"], r["claim_id"], f"The documents you requested for claim {r['claim_number']} are overdue.")
            audit(conn, "maintenance", None, "documents_overdue", "claim", r["claim_id"], {"due_date": r["due_date"]})
    return len(rows)


def score_missing() -> int:
    """Oldest first, because a later claim's score depends on the flags of the earlier ones."""
    if not settings.fraud_service_enabled:
        return 0
    from .auth import system_token
    from .tools import fraud_score
    with connect() as conn:
        rows = conn.execute("SELECT c.id FROM claims c LEFT JOIN fraud_scores f ON f.claim_id = c.id "
                            "WHERE c.status NOT IN ('Submitted', 'Processing') AND (f.claim_id IS NULL OR f.model_version NOT LIKE 'motor-xgb-%%') "
                            "ORDER BY c.created_at, c.id LIMIT %s", (RESCORE_PER_RUN,)).fetchall()
    token, done = system_token(), 0
    for row in rows:
        try:
            fraud_score(token, row["id"])
            done += 1
        except Exception as e:
            log.warning("Could not score claim %s: %s", row["id"], e)
            break  # the service is down: try again next time
    return done


def complete_checks() -> int:
    """After score_missing, because the summary mentions the score."""
    from . import missing_checks
    claims = missing_checks.find(RESCORE_PER_RUN)
    for claim_id in claims:
        missing_checks.start(claim_id)
    return len(claims)


TASKS = (restart_lost_jobs, recover_payments, remind_overdue_documents, score_missing, complete_checks)


def run_once() -> dict[str, int | str]:
    with psycopg.connect(settings.database_url, autocommit=True, connect_timeout=5) as lock:
        if not lock.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[0]:
            return {"skipped": "another process is doing this now"}
        result: dict[str, int | str] = {}
        for task in TASKS:
            try:
                result[task.__name__] = task()
            except Exception as e:  # one failing task must not stop the others
                log.exception("Maintenance task %s failed", task.__name__)
                result[task.__name__] = f"failed: {e}"
    if any(result.values()):
        log.info("Maintenance: %s", result)
    return result


def run_forever(stop: threading.Event) -> None:
    delay = 5  # soon after the start, then every few minutes
    while not stop.wait(delay):
        delay = settings.maintenance_minutes * 60
        try:
            run_once()
        except Exception as e:  # database restarting: try again next time
            log.warning("Maintenance skipped: %s", e)
