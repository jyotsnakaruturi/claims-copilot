"""Audit log, customer notifications, claim status and assignment changes: every step writes through here."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

CLAIM_STATUSES = ("Submitted", "Processing", "Awaiting documents", "Pending review", "Escalated", "Approved",
                  "Rejected", "Payment initiated", "Paid", "Closed")


def clean(value):
    """Decimals, dates and nested rows -> JSON-friendly values."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    return value


def audit(conn: psycopg.Connection, actor: str, user_id: int | None, action: str, entity_type: str,
          entity_id: int | None, details: dict | None = None, *, before: dict | None = None, after: dict | None = None,
          reason: str | None = None, versions: dict | None = None, role: str | None = None) -> None:
    """Who (actor, role), what (action, before -> after), why (reason) and under which policy/model versions."""
    def js(v):
        return None if v is None else Jsonb(clean(v))
    conn.execute(
        "INSERT INTO audit_logs (actor, user_id, actor_role, action, entity_type, entity_id, details, before, after, "
        "reason, versions) VALUES (%s, %s, coalesce(%s, (SELECT role FROM users WHERE id = %s), 'system'), "
        "%s, %s, %s, %s, %s, %s, %s, %s)",
        (actor, user_id, role, user_id, action, entity_type, entity_id, js(details or {}), js(before), js(after),
         reason or None, js(versions)))


def claim_versions(conn: psycopg.Connection, claim_id: int) -> dict:
    """The policy wording, models and rules a decision on this claim is based on."""
    from .config import settings
    row = conn.execute(
        """
        SELECT pc.wording_version, pc.evidence->'wording'->>'document' AS wording, pc.endorsements, pc.loss_date,
               f.model_version AS fraud_model, s.model AS summary_model
        FROM claims c LEFT JOIN policy_checks pc ON pc.claim_id = c.id LEFT JOIN fraud_scores f ON f.claim_id = c.id
        LEFT JOIN claim_summaries s ON s.claim_id = c.id WHERE c.id = %s
        """, (claim_id,)).fetchone() or {}
    return clean({
        "policy_wording": f"{row['wording']} v{row['wording_version']}" if row.get("wording_version") else None,
        "endorsements": [e["code"] for e in row.get("endorsements") or []], "loss_date": row.get("loss_date"),
        "fraud_model": row.get("fraud_model"), "summary_model": row.get("summary_model"),
        "rules": {"auto_approve_limit": settings.auto_approve_limit, "fraud_review_score": settings.fraud_review_score,
                  "history_max_claims_per_year": settings.history_max_claims_per_year}})


def notify(conn: psycopg.Connection, user_id: int, claim_id: int | None, message: str) -> None:
    conn.execute("INSERT INTO notifications (user_id, claim_id, message) VALUES (%s, %s, %s)",
                 (user_id, claim_id, message))


def notify_managers(conn: psycopg.Connection, tenant_id: int, claim_id: int | None, message: str) -> None:
    for row in conn.execute("SELECT id FROM users WHERE role = 'manager' AND is_active AND tenant_id = %s",
                            (tenant_id,)).fetchall():
        notify(conn, row["id"], claim_id, message)


_KEEP = object()


def set_status(conn: psycopg.Connection, claim_id: int, status: str, assigned_to: int | None | object = _KEEP) -> None:
    """status_since restarts only when the status really changes (the SLA clock runs from it)."""
    if status not in CLAIM_STATUSES:
        raise ValueError(f"Unknown claim status {status}")
    conn.execute("UPDATE claims SET status_since = CASE WHEN status = %(s)s THEN status_since ELSE now() END, "
                 "status = %(s)s, updated_at = now() WHERE id = %(id)s", {"s": status, "id": claim_id})
    if assigned_to is not _KEEP:
        conn.execute("UPDATE claims SET assigned_to = %s WHERE id = %s", (assigned_to, claim_id))


def assign(conn: psycopg.Connection, claim_id: int, to_user: int | None, action: str, reason: str,
           changed_by: int | None = None) -> None:
    """Changes who reviews a claim and keeps the history (who moved it, from whom, to whom, why)."""
    current = conn.execute("SELECT assigned_to FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()["assigned_to"]
    if current == to_user:
        return
    conn.execute("UPDATE claims SET assigned_to = %s, updated_at = now() WHERE id = %s", (to_user, claim_id))
    conn.execute("INSERT INTO claim_assignments (claim_id, from_user, to_user, action, reason, changed_by) "
                 "VALUES (%s, %s, %s, %s, %s, %s)", (claim_id, current, to_user, action, reason, changed_by))
