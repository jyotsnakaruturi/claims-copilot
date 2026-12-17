"""Notifications, manager reports and admin pages."""

from __future__ import annotations

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..auth import ROLES, User, current_user, require_roles
from ..config import settings
from ..db import get_db
from ..events import audit
from ..tools import clean

router = APIRouter()


# --- Notifications -----------------------------------------------------------

@router.get("/notifications", tags=["notifications"])
def notifications(user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    rows = conn.execute(
        "SELECT n.id, n.message, n.is_read, n.created_at, c.claim_number, n.claim_id FROM notifications n "
        "LEFT JOIN claims c ON c.id = n.claim_id WHERE n.user_id = %s ORDER BY n.created_at DESC, n.id DESC LIMIT 100",
        (user.id,)).fetchall()
    return clean(rows)


@router.post("/notifications/read-all", tags=["notifications"])
def read_all(user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    conn.execute("UPDATE notifications SET is_read = TRUE WHERE user_id = %s", (user.id,))
    return {"ok": True}


# --- Manager reports ---------------------------------------------------------

@router.get("/reports/summary", tags=["reports"])
def report_summary(user: User = Depends(require_roles("manager", "admin")), conn: psycopg.Connection = Depends(get_db)):
    by_status = conn.execute("SELECT status, count(*) AS claims, coalesce(sum(claimed_amount), 0) AS amount "
                             "FROM claims GROUP BY status ORDER BY count(*) DESC").fetchall()
    totals = conn.execute(
        """
        SELECT count(*) AS claims,
               coalesce(sum(claimed_amount), 0) AS claimed,
               (SELECT coalesce(sum(amount), 0) FROM payments WHERE status = 'completed') AS paid,
               (SELECT count(*) FROM payments WHERE status = 'completed') AS payments,
               count(*) FILTER (WHERE status IN ('Pending review', 'Escalated')) AS waiting_review,
               count(*) FILTER (WHERE status = 'Awaiting documents') AS awaiting_documents
        FROM claims
        """).fetchone()
    decided = conn.execute(
        """
        WITH first_engine AS (
            SELECT DISTINCT ON (claim_id) claim_id, outcome FROM decisions
            WHERE decided_by = 'decision_engine' AND outcome IN ('auto_approved', 'human_review')
            ORDER BY claim_id, created_at)
        SELECT count(*) FILTER (WHERE outcome = 'auto_approved') AS auto_approved,
               count(*) FILTER (WHERE outcome = 'human_review') AS human_review
        FROM first_engine
        """).fetchone()
    failed_rules = conn.execute(
        """
        SELECT rule, count(*) AS claims FROM decisions d, jsonb_each(d.rule_checks) AS r(rule, result)
        WHERE d.decided_by = 'decision_engine' AND d.rule_checks IS NOT NULL
          AND jsonb_typeof(result) = 'object' AND (result->>'passed')::boolean = false
        GROUP BY rule ORDER BY count(*) DESC
        """).fetchall()
    fraud = conn.execute("SELECT risk_level, count(*) AS claims FROM fraud_scores GROUP BY risk_level").fetchall()
    monthly = conn.execute(
        """
        SELECT to_char(date_trunc('month', c.created_at), 'YYYY-MM') AS month, count(*) AS claims,
               coalesce(sum(p.amount), 0) AS paid
        FROM claims c LEFT JOIN payments p ON p.claim_id = c.id AND p.status = 'completed'
        WHERE c.created_at >= now() - interval '12 months'
        GROUP BY 1 ORDER BY 1
        """).fetchall()
    reviewers = conn.execute(
        """
        SELECT u.full_name, u.role, count(c.id) FILTER (WHERE c.status IN ('Pending review', 'Escalated')) AS open_claims,
               (SELECT count(*) FROM decisions d WHERE d.user_id = u.id
                  AND d.outcome IN ('approved', 'rejected', 'escalated')) AS decisions
        FROM users u LEFT JOIN claims c ON c.assigned_to = u.id
        WHERE u.role IN ('approver', 'manager') AND u.is_active GROUP BY u.id ORDER BY u.role, u.full_name
        """).fetchall()
    return clean({"totals": totals, "by_status": by_status, "engine": decided, "failed_rules": failed_rules,
                  "fraud": fraud, "monthly": monthly, "reviewers": reviewers})


# --- Admin: users, settings, activity ----------------------------------------

class UserIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: str
    password: str = Field(min_length=8, max_length=100)
    approval_limit: float | None = Field(default=None, ge=0)
    phone: str | None = None


class UserPatch(BaseModel):
    role: str | None = None
    approval_limit: float | None = Field(default=None, ge=0)
    is_active: bool | None = None


@router.get("/admin/users", tags=["admin"])
def list_users(user: User = Depends(require_roles("admin")), conn: psycopg.Connection = Depends(get_db)):
    return clean(conn.execute("SELECT id, full_name, email, phone, role, approval_limit, is_active, created_at "
                              "FROM users ORDER BY id").fetchall())


@router.post("/admin/users", tags=["admin"], status_code=201)
def create_user(body: UserIn, user: User = Depends(require_roles("admin")), conn: psycopg.Connection = Depends(get_db)):
    if body.role not in ROLES:
        raise HTTPException(422, f"Role must be one of {', '.join(ROLES)}")
    if conn.execute("SELECT 1 FROM users WHERE lower(email) = lower(%s)", (body.email,)).fetchone():
        raise HTTPException(409, "An account with this email already exists")
    limit = body.approval_limit if body.role in ("approver", "manager") else None
    row = conn.execute(
        "INSERT INTO users (full_name, email, phone, password_hash, role, approval_limit) "
        "VALUES (%s, %s, %s, crypt(%s, gen_salt('bf')), %s, %s) RETURNING id",
        (body.full_name, body.email.lower(), body.phone, body.password, body.role, limit)).fetchone()
    audit(conn, user.email, user.id, "user_created", "user", row["id"], {"role": body.role, "approval_limit": limit})
    return {"id": row["id"]}


@router.patch("/admin/users/{user_id}", tags=["admin"])
def update_user(user_id: int, body: UserPatch, user: User = Depends(require_roles("admin")),
                conn: psycopg.Connection = Depends(get_db)):
    target = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    if not target:
        raise HTTPException(404, "User not found")
    if user_id == user.id and (body.is_active is False or (body.role and body.role != "admin")):
        raise HTTPException(409, "You cannot deactivate or demote yourself")
    changes = body.model_dump(exclude_none=True)
    if "role" in changes and changes["role"] not in ROLES:
        raise HTTPException(422, f"Role must be one of {', '.join(ROLES)}")
    for column, value in changes.items():
        conn.execute(f"UPDATE users SET {column} = %s WHERE id = %s", (value, user_id))  # column names are fixed above
    audit(conn, user.email, user.id, "user_updated", "user", user_id,
          {"before": {k: clean(target[k]) for k in changes}, "after": changes})
    return {"saved": True}


@router.get("/admin/settings", tags=["admin"])
def view_settings(user: User = Depends(require_roles("admin", "manager"))):
    """Business rules in force (set in .env on the server; changing them needs a restart)."""
    return {
        "AUTO_APPROVE_LIMIT": settings.auto_approve_limit,
        "FRAUD_RISK_THRESHOLD": settings.fraud_risk_threshold,
        "HISTORY_MAX_CLAIMS_PER_YEAR": settings.history_max_claims_per_year,
        "FRAUD_SERVICE_ENABLED": settings.fraud_service_enabled,
        "WORKFLOW_MODE": settings.workflow_mode,
        "SUMMARY_PROVIDERS": settings.summary_providers,
        "CHAT_PROVIDERS": settings.chat_providers,
        "EMBEDDING_MODEL": settings.embedding_model,
    }


@router.get("/admin/audit", tags=["admin"])
def audit_log(limit: int = 200, action: str | None = None, user: User = Depends(require_roles("admin", "manager")),
              conn: psycopg.Connection = Depends(get_db)):
    rows = conn.execute(
        "SELECT id, actor, action, entity_type, entity_id, details, created_at FROM audit_logs "
        "WHERE (%(a)s::text IS NULL OR action = %(a)s) ORDER BY created_at DESC, id DESC LIMIT %(n)s",
        {"a": action, "n": min(max(limit, 1), 1000)}).fetchall()
    return clean(rows)
