"""
Notifications, manager reports and admin pages.

Reports and lists have no insurer filter of their own: the connection is scoped to the user's insurer (db.scope),
so PostgreSQL returns only that insurer's rows.
"""

from __future__ import annotations

import csv
import io
from datetime import date

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import clock
from ..auth import ROLES, User, current_user, require_roles
from ..config import settings
from ..db import get_db
from ..events import audit, clean
from ..jobs import create_job, start_job
from ..sla import due_at_sql
from .policies import PolicyIn, add_policy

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
                  AND d.outcome IN ('approved', 'rejected', 'escalated', 'upheld')) AS decisions,
               (SELECT count(*) FROM claims c WHERE c.assigned_to = u.id AND """ + due_at_sql() + """ < now()) AS overdue
        FROM users u LEFT JOIN claims c ON c.assigned_to = u.id
        WHERE u.role IN ('approver', 'manager') AND u.is_active GROUP BY u.id ORDER BY u.role, u.full_name
        """).fetchall()
    due = due_at_sql()
    sla = conn.execute(
        f"""
        SELECT count(*) FILTER (WHERE status IN ('Pending review', 'Escalated') AND due_at < now()) AS review_overdue,
               count(*) FILTER (WHERE status IN ('Pending review', 'Escalated') AND due_at BETWEEN now() AND now() + interval '12 hours') AS review_due_soon,
               count(*) FILTER (WHERE status = 'Awaiting documents' AND due_at < now()) AS documents_overdue,
               (SELECT count(*) FROM claims WHERE assigned_to IS NULL AND status IN ('Pending review', 'Escalated')) AS unassigned,
               (SELECT count(*) FROM claim_disputes WHERE status = 'open') AS open_disputes,
               (SELECT count(*) FROM payments WHERE status = 'initiated') AS payments_unconfirmed
        FROM (SELECT c.status, {due} AS due_at FROM claims c) x
        """).fetchone()
    # How long people took: from the engine's "human review" to the first decision by a person
    speed = conn.execute(
        """
        SELECT count(*) AS reviewed, round(avg(extract(epoch FROM done - sent) / 3600)::numeric, 1) AS average_hours,
               round(100.0 * avg((done - sent <= make_interval(hours => %s))::int)::numeric, 0) AS within_sla_percent
        FROM (SELECT d.claim_id, min(d.created_at) AS sent, (SELECT min(h.created_at) FROM decisions h WHERE h.claim_id = d.claim_id
                  AND h.user_id IS NOT NULL AND h.created_at > min(d.created_at)) AS done
              FROM decisions d WHERE d.outcome = 'human_review' GROUP BY d.claim_id) x WHERE done IS NOT NULL
        """, (settings.review_sla_hours,)).fetchone()
    overdue = conn.execute(
        f"""
        SELECT * FROM (SELECT c.id, c.claim_number, c.status, c.claimed_amount, c.status_since, {due} AS due_at,
                              u.full_name AS assigned_to_name FROM claims c LEFT JOIN users u ON u.id = c.assigned_to) x
        WHERE due_at < now() ORDER BY due_at LIMIT 20
        """).fetchall()
    return clean({"totals": totals, "by_status": by_status, "engine": decided, "failed_rules": failed_rules,
                  "fraud": fraud, "monthly": monthly, "reviewers": reviewers,
                  "sla": {**sla, **speed, "review_hours": settings.review_sla_hours, "escalated_hours": settings.escalated_sla_hours},
                  "overdue_claims": overdue,
                  "not_scored": totals["claims"] - sum(f["claims"] for f in fraud)})


def mask(text: str | None, keep_start: int = 1, keep_end: int = 0) -> str:
    """'Priya Sharma' -> 'P**** S*****'; with keep_start=2, keep_end=2: 'KA03MN6642' -> 'KA******42'."""
    def word(w: str) -> str:
        hidden = len(w) - keep_start - keep_end
        return w if hidden <= 0 else w[:keep_start] + "*" * hidden + (w[-keep_end:] if keep_end else "")
    return " ".join(word(w) for w in (text or "").split())


def csv_cell(value) -> str:
    """Spreadsheets run text that starts with = + - @ as a formula: a leading apostrophe prevents it."""
    text = "" if value is None else str(value)
    return "'" + text if isinstance(value, str) and text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/reports/claims.csv", tags=["reports"])
def export_claims(status: str | None = None, overdue: bool = False, user: User = Depends(require_roles("manager", "admin")),
                  conn: psycopg.Connection = Depends(get_db)):
    """Claims as CSV for a spreadsheet. Names, policy numbers and registration numbers are masked; the export is audited."""
    due = due_at_sql()
    rows = conn.execute(
        f"""
        SELECT c.claim_number, c.status, u.full_name AS customer, p.policy_number, p.vehicle_reg_no, c.accident_date,
               c.claimed_amount, (SELECT sum(amount) FROM payments WHERE claim_id = c.id AND status = 'completed') AS paid,
               f.score, f.risk_level, r.full_name AS reviewer, c.created_at, c.status_since, {due} AS due_at,
               coalesce({due} < now(), FALSE) AS overdue
        FROM claims c JOIN users u ON u.id = c.customer_id JOIN policies p ON p.id = c.policy_id
        LEFT JOIN fraud_scores f ON f.claim_id = c.id LEFT JOIN users r ON r.id = c.assigned_to
        WHERE (%(status)s::text IS NULL OR c.status = %(status)s) AND (NOT %(overdue)s OR {due} < now())
        ORDER BY c.id
        """, {"status": status, "overdue": overdue}).fetchall()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Claim", "Status", "Customer (masked)", "Policy (masked)", "Vehicle (masked)", "Accident date", "Claimed (Rs)",
                     "Paid (Rs)", "Fraud score (0-100)", "Fraud risk", "Reviewer", "Received", "In status since", "Due", "Overdue"])
    when = lambda t: t.astimezone(clock.tz()).strftime("%Y-%m-%d %H:%M") if t else ""  # noqa: E731
    for r in rows:
        writer.writerow([csv_cell(v) for v in (
            r["claim_number"], r["status"], mask(r["customer"]), mask(r["policy_number"], 4, 2), mask(r["vehicle_reg_no"], 2, 2),
            r["accident_date"], r["claimed_amount"], r["paid"] or 0, None if r["score"] is None else round(r["score"], 1),
            r["risk_level"] or "Not scored", r["reviewer"], when(r["created_at"]), when(r["status_since"]), when(r["due_at"]),
            "Yes" if r["overdue"] else "No")])
    audit(conn, user.email, user.id, "claims_exported", "report", None, {"rows": len(rows), "status": status, "overdue_only": overdue, "masked": True})
    return Response("\ufeff" + out.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="claims-{clock.today().isoformat()}.csv"'})


# --- Admin: users, settings, activity ----------------------------------------

class UserIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=100)
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    role: str
    password: str = Field(min_length=8, max_length=72)  # temporary: the person must replace it at the first login
    approval_limit: float | None = Field(default=None, ge=0)
    phone: str | None = None
    date_of_birth: date | None = None
    policy: PolicyIn | None = None  # needed for a customer, so nobody is left without a policy by mistake


class UserPatch(BaseModel):
    role: str | None = None
    approval_limit: float | None = Field(default=None, ge=0)
    is_active: bool | None = None


@router.get("/admin/users", tags=["admin"])
def list_users(user: User = Depends(require_roles("admin")), conn: psycopg.Connection = Depends(get_db)):
    return clean(conn.execute(
        "SELECT u.id, u.full_name, u.email, u.phone, u.role, u.approval_limit, u.is_active, u.created_at, u.must_change_password, "
        "count(p.id) AS policies, count(p.id) FILTER (WHERE p.status <> 'cancelled' AND %s BETWEEN p.start_date AND p.end_date) "
        "AS active_policies FROM users u LEFT JOIN policies p ON p.customer_id = u.id GROUP BY u.id ORDER BY u.id",
        (clock.today(),)).fetchall())


@router.post("/admin/users", tags=["admin"], status_code=201)
def create_user(body: UserIn, user: User = Depends(require_roles("admin")), conn: psycopg.Connection = Depends(get_db)):
    """The only way to get an account. A customer and the first policy are saved together, or neither."""
    if body.role not in ROLES:
        raise HTTPException(422, f"Role must be one of {', '.join(ROLES)}")
    if (body.role == "customer") != (body.policy is not None):
        raise HTTPException(422, "A customer needs a policy" if body.role == "customer" else "Only a customer has a policy")
    limit = body.approval_limit if body.role in ("approver", "manager") else None
    try:
        row = conn.execute(
            "INSERT INTO users (full_name, email, phone, password_hash, role, approval_limit, date_of_birth, tenant_id, must_change_password) "
            "VALUES (%s, %s, %s, crypt(%s, gen_salt('bf')), %s, %s, %s, %s, TRUE) RETURNING id",
            (body.full_name.strip(), body.email.strip().lower(), body.phone, body.password, body.role, limit, body.date_of_birth,
             user.tenant_id)).fetchone()
    except psycopg.errors.UniqueViolation as e:
        raise HTTPException(409, "An account with this email already exists") from e
    audit(conn, user.email, user.id, "user_created", "user", row["id"], after={"role": body.role, "approval_limit": limit})
    policy = add_policy(conn, row["id"], body.policy, user) if body.policy else None
    return {"id": row["id"], "policy": policy}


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
    audit(conn, user.email, user.id, "user_updated", "user", user_id, before={k: target[k] for k in changes}, after=changes)
    return {"saved": True}


@router.get("/admin/settings", tags=["admin"])
def view_settings(user: User = Depends(require_roles("admin", "manager"))):
    """Business rules in force (set in .env on the server; changing them needs a restart)."""
    return {
        "AUTO_APPROVE_LIMIT": settings.auto_approve_limit,
        "FRAUD_REVIEW_SCORE": settings.fraud_review_score,
        "FRAUD_HIGH_SCORE": settings.fraud_high_score,
        "MIN_FIELD_CONFIDENCE": settings.min_field_confidence,
        "HISTORY_MAX_CLAIMS_PER_YEAR": settings.history_max_claims_per_year,
        "REVIEW_SLA_HOURS": settings.review_sla_hours,
        "ESCALATED_SLA_HOURS": settings.escalated_sla_hours,
        "DOCUMENT_DUE_DAYS": settings.document_due_days,
        "FRAUD_SERVICE_ENABLED": settings.fraud_service_enabled,
        "FRAUD_SERVICE": settings.fraud_service_url or "inside the API",
        "PAYMENT_GATEWAY": settings.payment_gateway_url or "inside the API",
        "JOB_MAX_ATTEMPTS": settings.job_max_attempts,
        "WORKFLOW_MODE": settings.workflow_mode,
        "SUMMARY_PROVIDERS": settings.summary_providers,
        "CHAT_PROVIDERS": settings.chat_providers,
        "EMBEDDING_MODEL": settings.embedding_model,
    }


@router.get("/admin/audit", tags=["admin"])
def audit_log(limit: int = 200, action: str | None = None, claim: str | None = None,
              user: User = Depends(require_roles("admin", "manager")), conn: psycopg.Connection = Depends(get_db)):
    """Who changed what, when and why, with the policy and model versions behind a decision."""
    rows = conn.execute(
        "SELECT a.id, a.actor, a.actor_role, a.action, a.entity_type, a.entity_id, a.details, a.before, a.after, a.reason, "
        "a.versions, a.created_at, c.claim_number FROM audit_logs a LEFT JOIN claims c ON c.id = CASE WHEN a.entity_type = 'claim' "
        "THEN a.entity_id ELSE (a.details->>'claim_id')::int END "
        "WHERE (%(a)s::text IS NULL OR a.action = %(a)s) AND (%(c)s::text IS NULL OR c.claim_number ILIKE '%%' || %(c)s || '%%') "
        "ORDER BY a.created_at DESC, a.id DESC LIMIT %(n)s",
        {"a": action, "c": claim or None, "n": min(max(limit, 1), 1000)}).fetchall()
    return clean(rows)


@router.get("/admin/jobs", tags=["admin"])
def background_jobs(status: str | None = None, user: User = Depends(require_roles("admin", "manager")),
                    conn: psycopg.Connection = Depends(get_db)):
    """Every run of the automatic checks: waiting, running, retrying, failed or done, with the last error."""
    counts = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, count(*) AS n FROM jobs WHERE queued_at > now() - interval '30 days' GROUP BY status").fetchall()}
    rows = conn.execute(
        "SELECT j.id, j.claim_id, c.claim_number, c.status AS claim_status, j.status, j.attempts, j.max_attempts, j.last_error, j.steps, "
        "j.queued_at, j.started_at, j.finished_at, j.next_retry_at, extract(epoch FROM j.finished_at - j.started_at) AS seconds "
        "FROM jobs j JOIN claims c ON c.id = j.claim_id WHERE (%(s)s::text IS NULL OR j.status = %(s)s) ORDER BY j.id DESC LIMIT 200",
        {"s": status}).fetchall()
    return clean({"counts": counts, "jobs": rows})


@router.post("/admin/jobs/{job_id}/retry", tags=["admin"])
def retry_job(job_id: int, background: BackgroundTasks, user: User = Depends(require_roles("admin", "manager")),
              conn: psycopg.Connection = Depends(get_db)):
    job = conn.execute("SELECT j.*, c.status AS claim_status FROM jobs j JOIN claims c ON c.id = j.claim_id WHERE j.id = %s",
                       (job_id,)).fetchone()
    if not job:
        raise HTTPException(404, "Job not found")
    if job["status"] != "failed":
        raise HTTPException(409, f"This job is '{job['status']}'; only a failed job can be started again")
    if job["claim_status"] not in ("Submitted", "Processing", "Awaiting documents", "Pending review", "Escalated"):
        raise HTTPException(409, f"The claim is already '{job['claim_status']}'")
    new_id = create_job(job["claim_id"], force=True, conn=conn)
    audit(conn, user.email, user.id, "job_retried", "claim", job["claim_id"], {"job_id": job_id, "new_job_id": new_id})
    conn.commit()
    return {"job_id": new_id, "mode": start_job(new_id, job["claim_id"], background)}
