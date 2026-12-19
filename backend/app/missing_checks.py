"""
Adds the policy check, the duplicate check and the summary to claims that do not have them: older claims that were loaded
as finished, or a claim whose step was down at the time. A reviewer then sees the same information for every claim.

Only information is added. Status, decisions and payments stay as they are, and no document is read again.
maintenance.py finds the claims; the work runs on the Celery worker, where the models are loaded already.
"""

from __future__ import annotations

import logging

import psycopg

from .agents import document as document_agent
from .agents import summary as summary_agent
from .config import settings
from .db import connect

log = logging.getLogger(__name__)

MISSING = """
    SELECT c.id, c.status_since, p.claim_id IS NULL AS no_policy_check, d.claim_id IS NULL AS no_duplicate_check
    FROM claims c LEFT JOIN policy_checks p ON p.claim_id = c.id LEFT JOIN duplicate_checks d ON d.claim_id = c.id
    LEFT JOIN claim_summaries s ON s.claim_id = c.id
    WHERE c.status NOT IN ('Submitted', 'Processing') AND (p.claim_id IS NULL OR d.claim_id IS NULL OR s.claim_id IS NULL)
"""


def find(limit: int) -> list[int]:
    """Oldest first, because the history of a later claim depends on the earlier ones."""
    with connect() as conn:
        return [r["id"] for r in conn.execute(MISSING + " ORDER BY c.created_at, c.id LIMIT %s", (limit,)).fetchall()]


def start(claim_id: int) -> None:
    if settings.workflow_mode == "celery":
        from .worker import complete_checks
        # Not picked up before the next round (worker busy or stopped)? Then that round sends it again.
        complete_checks.apply_async((claim_id,), expires=max(settings.maintenance_minutes, 1) * 60)
    else:
        complete(claim_id)


def complete(claim_id: int) -> bool:
    """Adds what is missing. Returns False if there was nothing to do, or if the claim started running meanwhile."""
    from . import tools
    from .auth import system_token
    with connect() as conn:
        claim = conn.execute(MISSING + " AND c.id = %s", (claim_id,)).fetchone()
    if not claim:
        return False
    token = system_token()
    if claim["no_policy_check"]:
        tools.policy_verify(token, claim_id)
    if claim["no_duplicate_check"]:
        tools.claims_check_duplicates(token, claim_id)
    with connect() as conn:
        facts = _facts(conn, claim_id)
    result = summary_agent.write_summary(facts)
    with connect() as conn:
        now = conn.execute("SELECT status_since FROM claims WHERE id = %s", (claim_id,)).fetchone()
    if not now or now["status_since"] != claim["status_since"]:
        return False  # new documents arrived while this was written: the workflow writes a newer summary
    tools.claims_save_summary(token, claim_id, **result)
    log.info("Missing checks added to claim %s", claim_id)
    return True


def _facts(conn: psycopg.Connection, claim_id: int) -> dict:
    """The facts of the summary, like in the workflow, but from what is stored."""
    def one(sql: str) -> dict | None:
        return conn.execute(sql, (claim_id,)).fetchone()

    claim = one("SELECT * FROM claims WHERE id = %s")
    policy = one("SELECT p.*, u.full_name FROM claims c JOIN policies p ON p.id = c.policy_id JOIN users u ON u.id = c.customer_id WHERE c.id = %s")
    check, duplicates = one("SELECT * FROM policy_checks WHERE claim_id = %s"), one("SELECT * FROM duplicate_checks WHERE claim_id = %s")
    fraud = one("SELECT * FROM fraud_scores WHERE claim_id = %s")
    documents = [
        {"doc_type": d["doc_type"], "fields": d["fields"] or {}, "missing_fields": d["missing_fields"], "low_confidence": d["low_confidence"],
         "error": "not read" if d["fields"] is None and d["doc_type"] in document_agent.READABLE_TYPES else None}
        for d in conn.execute("SELECT d.doc_type, e.fields, e.missing_fields, e.low_confidence FROM claim_documents d "
                              "LEFT JOIN extracted_fields e ON e.document_id = d.id WHERE d.claim_id = %s AND d.superseded_by IS NULL "
                              "ORDER BY d.id", (claim_id,)).fetchall()]
    found = check["evidence"] or {}
    return summary_agent.build_facts(
        claim, {**policy, "remaining_limit": check["coverage_limit"]}, policy["full_name"], documents,
        document_agent.check_evidence(claim, policy, documents),
        {"policy_active": check["policy_active"], "verdict": check["verdict"], "exclusions": check["exclusions"] or [],
         "reasons": found.get("reasons") or [], "evidence": found.get("clauses") or []},
        {"matches": duplicates["matches"].get("matches") or [], "claims_last_12_months": duplicates["matches"].get("claims_last_12_months") or 0},
        fraud and {"score": fraud["score"], "risk_level": fraud["risk_level"], "indicators": (fraud["indicators"] or {}).get("top_factors") or []})
