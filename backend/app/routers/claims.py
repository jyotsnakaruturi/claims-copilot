"""
Claims API: customers submit and track claims; approvers and managers review them.

Who can do what (design, section Decision engine and roles):
- customer: submit claims, upload documents, see only their own claims (no internal fraud notes)
- approver: review assigned claims, correct extracted data, request documents, approve up to their limit
- manager: escalated, high-value and suspicious claims, approve up to their limit (more in casework.py)
- admin: no claim decisions or payments
"""

from __future__ import annotations

from datetime import date

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .. import clock, payments, storage
from ..agents.document import DOC_LABELS, READABLE_TYPES, normalise_value, nothing_read, render_page
from ..agents.duplicates import latest_reviews, match_key
from ..auth import REVIEWERS, User, current_user, require_roles
from ..config import settings
from ..db import get_db
from ..events import assign, audit, claim_versions, clean, notify, set_status
from ..file_checks import CheckedFile, FileRejected, check_file
from ..jobs import create_job, enqueue_claim, start_job
from ..sla import due_at_sql
from ..tools import open_document_request, pick_reviewer

router = APIRouter(tags=["claims"])

DOC_TYPES = ("repair_invoice", "repair_estimate", "accident_report", "vehicle_photo", "policy", "other")
SINGLE_TYPES = ("repair_invoice", "repair_estimate", "accident_report", "policy")  # a new upload replaces the current one
SUBMISSION_LOCK = 727_003
OPEN_REVIEW = ("Pending review", "Escalated")

CUSTOMER_OUTCOME_TEXT = {
    "auto_approved": "Approved automatically",
    "human_review": "Sent to our claims team for review",
    "approved": "Approved by our claims team",
    "rejected": "Rejected",
    "more_info_requested": "More documents needed",
    "escalated": "Passed to a senior claims manager",
    "reopened": "Reopened for another review",
    "upheld": "Reviewed again: the earlier decision stays",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_claim(conn: psycopg.Connection, claim_id: int, user: User, for_update: bool = False) -> dict:
    claim = conn.execute("SELECT * FROM claims WHERE id = %s" + (" FOR UPDATE" if for_update else ""),
                         (claim_id,)).fetchone()
    if not claim:
        raise HTTPException(404, "Claim not found")
    if user.role == "customer" and claim["customer_id"] != user.id:
        raise HTTPException(404, "Claim not found")  # do not reveal that it exists
    if user.role == "admin":
        raise HTTPException(403, "Admins manage users and settings, not claims")
    return claim


def _read_upload(file: UploadFile) -> tuple[bytes, CheckedFile]:
    """Reads and checks one upload (type, size, content, security); see file_checks.py."""
    data = file.file.read()
    try:
        return data, check_file(file.filename or "document", data)
    except FileRejected as e:
        raise HTTPException(e.status, e.message) from e


def _store_document(conn: psycopg.Connection, claim: dict, doc_type: str, file_name: str, data: bytes,
                    checked: CheckedFile, user: User, replace: bool = False) -> dict:
    """Stores a file. With `replace` the current document of this type becomes an earlier version: kept, still viewable."""
    if doc_type not in DOC_TYPES:
        raise HTTPException(422, f"Unknown document type {doc_type}")
    digest = storage.sha256(data)
    current = conn.execute("SELECT id, version, sha256 FROM claim_documents WHERE claim_id = %s AND doc_type = %s "
                           "AND superseded_by IS NULL ORDER BY id", (claim["id"], doc_type)).fetchall()
    same = next((d for d in current if d["sha256"] == digest), None)
    if same:  # the same file again (double click, retry): nothing new to store
        return {"id": same["id"], "version": same["version"], "unchanged": True}
    tenant = conn.execute("SELECT code FROM tenants WHERE id = %s", (claim["tenant_id"],)).fetchone()["code"]
    key = storage.put_claim_file(tenant, claim["claim_number"], file_name, data, checked.content_type)
    replaces = current if replace and doc_type in SINGLE_TYPES else []
    version = max((d["version"] for d in replaces), default=0) + 1
    doc_id = conn.execute(
        "INSERT INTO claim_documents (claim_id, doc_type, file_name, object_key, content_type, sha256, uploaded_by, version, "
        "scan_status, scan_detail, size_bytes, page_count) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'clean', %s, %s, %s) RETURNING id",
        (claim["id"], doc_type, storage.safe_name(file_name), key, checked.content_type, digest, user.id, version,
         checked.scan_detail, len(data), checked.page_count)).fetchone()["id"]
    if replaces:
        conn.execute("UPDATE claim_documents SET superseded_by = %s WHERE id = ANY(%s)", (doc_id, [d["id"] for d in replaces]))
    audit(conn, user.email, user.id, "document_uploaded", "document", doc_id,
          {"claim_id": claim["id"], "doc_type": doc_type, "file_name": file_name, "scan": checked.scan_detail},
          before={"version": version - 1} if replaces else None, after={"version": version})
    return {"id": doc_id, "version": version, "unchanged": False}


def _already_submitted(conn: psycopg.Connection, user: User, key: str | None, policy_id: int, accident_date: date,
                       amount: float, description: str) -> dict | None:
    """The claim this submission already created: the same form sent twice, or the same content within a day."""
    return conn.execute(
        """
        SELECT id, claim_number, status FROM claims WHERE customer_id = %(user)s AND (
            (%(key)s::text IS NOT NULL AND submission_key = %(key)s)
            OR (policy_id = %(policy)s AND accident_date = %(day)s AND claimed_amount = %(amount)s
                AND lower(trim(description)) = lower(%(text)s) AND created_at > now() - interval '1 day'))
        ORDER BY id LIMIT 1
        """, {"user": user.id, "key": key, "policy": policy_id, "day": accident_date, "amount": round(amount, 2),
              "text": description.strip()}).fetchone()


# ---------------------------------------------------------------------------
# Customer: policies, submit, upload
# ---------------------------------------------------------------------------

@router.get("/policies")
def my_policies(user: User = Depends(require_roles("customer")), conn: psycopg.Connection = Depends(get_db)):
    rows = conn.execute("SELECT id, policy_number, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, "
                        "vehicle_year, start_date, end_date, status, sum_insured, deductible, remaining_limit "
                        "FROM policies WHERE customer_id = %s ORDER BY status, start_date DESC", (user.id,)).fetchall()
    return clean(rows)


@router.post("/claims", status_code=201)
def submit_claim(  # not async: it waits for a database lock, which must not block the server's event loop
    background: BackgroundTasks,
    response: Response,
    policy_id: int = Form(...),
    accident_date: date = Form(...),
    accident_location: str = Form(..., min_length=3, max_length=200),
    description: str = Form(..., min_length=10, max_length=2000),
    claimed_amount: float = Form(..., gt=0, le=10_000_000),
    accident_area: str = Form("Urban", pattern="^(Urban|Rural)$"),
    fault: str = Form(..., pattern="^(Policy Holder|Third Party)$"),
    police_report_filed: bool = Form(False),
    witness_present: bool = Form(False),
    submission_key: str | None = Form(default=None, max_length=64),  # one per opened form; the same key = the same claim
    doc_types: list[str] = Form(default=[]),
    files: list[UploadFile] = File(default=[]),
    user: User = Depends(require_roles("customer")),
    conn: psycopg.Connection = Depends(get_db),
):
    if accident_date > clock.today():
        raise HTTPException(422, "The accident date cannot be in the future")
    if len(doc_types) != len(files):
        raise HTTPException(422, "Give one document type for each file")
    policy = conn.execute("SELECT * FROM policies WHERE id = %s AND customer_id = %s", (policy_id, user.id)).fetchone()
    if not policy:
        raise HTTPException(404, "Policy not found")
    uploads = [(t, f.filename or "document", *_read_upload(f)) for t, f in zip(doc_types, files)]

    # One submission at a time per customer, so two simultaneous clicks cannot both create a claim
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (SUBMISSION_LOCK, user.id))
    existing = _already_submitted(conn, user, submission_key, policy_id, accident_date, claimed_amount, description)
    if existing:
        audit(conn, user.email, user.id, "duplicate_submission", "claim", existing["id"],
              {"note": "The same claim was sent again; no second claim was created"})
        conn.commit()  # release the lock before answering
        response.status_code = 200
        return {**existing, "already_submitted": True}

    claim_id = conn.execute("SELECT nextval(pg_get_serial_sequence('claims', 'id')) AS id").fetchone()["id"]
    claim = conn.execute(
        """
        INSERT INTO claims (id, claim_number, customer_id, policy_id, accident_date, accident_location, description,
                            claimed_amount, accident_area, fault, police_report_filed, witness_present, submission_key)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (claim_id, f"CLM-{clock.today().year}-{claim_id:06d}", user.id, policy_id, accident_date,
         accident_location.strip(), description.strip(), claimed_amount, accident_area, fault, police_report_filed,
         witness_present, submission_key)).fetchone()
    for doc_type, name, data, checked in uploads:
        _store_document(conn, claim, doc_type, name, data, checked, user)
    audit(conn, user.email, user.id, "claim_submitted", "claim", claim_id,
          {"claim_number": claim["claim_number"], "amount": claimed_amount})
    notify(conn, user.id, claim_id, f"We have received your claim {claim['claim_number']} for Rs {claimed_amount:,.2f}. "
                                    "We will update you here.")
    job_id = create_job(claim_id, conn=conn)  # saved together with the claim, so it cannot get lost
    conn.commit()  # the workflow runs in another connection: the claim must be saved first
    start_job(job_id, claim_id, background)
    return {"id": claim_id, "claim_number": claim["claim_number"], "status": "Submitted", "already_submitted": False}


@router.post("/claims/{claim_id}/documents", status_code=201)
def upload_document(claim_id: int, background: BackgroundTasks, doc_type: str = Form(...),
                    replace: bool = Form(True), file: UploadFile = File(...),
                    user: User = Depends(require_roles("customer")), conn: psycopg.Connection = Depends(get_db)):
    """Adds a document; by default it replaces the current one of the same type (the earlier version is kept)."""
    claim = load_claim(conn, claim_id, user, for_update=True)
    if claim["status"] == "Processing":
        raise HTTPException(409, "We are checking your claim right now. Please add the document in a minute.")
    if claim["status"] not in ("Submitted", "Awaiting documents", *OPEN_REVIEW):
        raise HTTPException(409, f"Claim is {claim['status']}; documents can no longer be added")
    data, checked = _read_upload(file)
    doc = _store_document(conn, claim, doc_type, file.filename or "document", data, checked, user, replace)
    needed, job_id = [], None
    if claim["status"] == "Awaiting documents":
        needed = _still_needed(conn, claim_id)
        if not needed:  # everything that was asked for is here: check the claim again
            conn.execute("UPDATE document_requests SET status = 'fulfilled', fulfilled_at = now() "
                         "WHERE claim_id = %s AND status = 'open'", (claim_id,))
            job_id = create_job(claim_id, conn=conn)
    elif claim["status"] in OPEN_REVIEW and claim["assigned_to"] and not doc["unchanged"]:
        notify(conn, claim["assigned_to"], claim_id, f"The customer added a document ({DOC_LABELS.get(doc_type, doc_type)}) to claim "
                                                     f"{claim['claim_number']}. Run the checks again before you decide.")
    conn.commit()
    if job_id:
        start_job(job_id, claim_id, background)
    return {**doc, "reprocessing": bool(job_id), "still_needed": needed, "scan_status": "clean", "scan_detail": checked.scan_detail}


def _still_needed(conn: psycopg.Connection, claim_id: int) -> list[str]:
    """Requested document types that have not been uploaded since the request."""
    request = conn.execute("SELECT doc_types, created_at FROM document_requests WHERE claim_id = %s AND status = 'open'",
                           (claim_id,)).fetchone()
    if not request:
        return []
    sent = {r["doc_type"] for r in conn.execute("SELECT doc_type FROM claim_documents WHERE claim_id = %s AND uploaded_at >= %s",
                                                (claim_id, request["created_at"])).fetchall()}
    return [t for t in request["doc_types"] if t not in sent]


@router.get("/documents/{document_id}/pages/{page}")
def document_page(document_id: int, page: int, user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    """One page as a picture, so a value can be shown at the place where it was read."""
    doc = _load_document(conn, document_id, user)
    try:
        image = render_page(storage.get_file(doc["object_key"]), doc["content_type"], page, doc["file_name"])
    except ValueError as e:
        raise HTTPException(404, str(e)) from e
    return Response(image, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


def _load_document(conn: psycopg.Connection, document_id: int, user: User) -> dict:
    doc = conn.execute("SELECT * FROM claim_documents WHERE id = %s", (document_id,)).fetchone()
    if not doc:
        raise HTTPException(404, "Document not found")
    load_claim(conn, doc["claim_id"], user)
    return doc


@router.get("/documents/{document_id}/file")
def download_document(document_id: int, user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    doc = _load_document(conn, document_id, user)
    return Response(storage.get_file(doc["object_key"]), media_type=doc["content_type"] or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{doc["file_name"]}"', "X-Content-Type-Options": "nosniff"})


# ---------------------------------------------------------------------------
# Lists and detail (what each role sees)
# ---------------------------------------------------------------------------

@router.get("/claims")
def list_claims(status: str | None = None, mine: bool = False, user: User = Depends(current_user),
                conn: psycopg.Connection = Depends(get_db)):
    if user.role == "admin":
        raise HTTPException(403, "Admins manage users and settings, not claims")
    where, params = [], {}
    if user.role == "customer":
        where.append("c.customer_id = %(uid)s")
    elif user.role == "approver":
        where.append("(c.assigned_to = %(uid)s OR (c.status = 'Pending review' AND c.assigned_to IS NULL) "
                     "OR c.id IN (SELECT claim_id FROM decisions WHERE user_id = %(uid)s))")
    elif mine:
        where.append("c.assigned_to = %(uid)s")
    params["uid"] = user.id
    if status:
        where.append("c.status = %(status)s")
        params["status"] = status
    rows = conn.execute(
        f"""
        SELECT c.id, c.claim_number, c.status, c.claimed_amount, c.accident_date, c.created_at, c.updated_at,
               c.description, p.policy_number, p.vehicle_reg_no, u.full_name AS customer_name,
               r.full_name AS assigned_to_name, c.assigned_to, f.risk_level AS fraud_risk, f.score AS fraud_score,
               pay.amount AS paid_amount, c.status_since, c.reopen_count, {due_at_sql()} AS due_at,
               coalesce({due_at_sql()} < now(), FALSE) AS overdue,
               EXISTS (SELECT 1 FROM claim_disputes x WHERE x.claim_id = c.id AND x.status = 'open') AS disputed,
               (SELECT outcome FROM decisions d WHERE d.claim_id = c.id ORDER BY d.created_at DESC, d.id DESC LIMIT 1)
                   AS last_outcome
        FROM claims c JOIN policies p ON p.id = c.policy_id JOIN users u ON u.id = c.customer_id
        LEFT JOIN users r ON r.id = c.assigned_to LEFT JOIN fraud_scores f ON f.claim_id = c.id
        LEFT JOIN LATERAL (SELECT sum(amount) AS amount FROM payments
                           WHERE claim_id = c.id AND status = 'completed') pay ON TRUE
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY c.created_at DESC LIMIT 500
        """, params).fetchall()
    if user.role == "customer":
        for r in rows:
            for internal in ("fraud_risk", "fraud_score", "assigned_to_name", "assigned_to", "overdue"):
                r.pop(internal)
            if r["status"] != "Awaiting documents":
                r["due_at"] = None
            r["last_outcome"] = CUSTOMER_OUTCOME_TEXT.get(r["last_outcome"], r["last_outcome"])
    return clean(rows)


@router.get("/claims/{claim_id}")
def claim_detail(claim_id: int, user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    claim = load_claim(conn, claim_id, user)
    policy = conn.execute("SELECT * FROM policies WHERE id = %s", (claim["policy_id"],)).fetchone()
    documents = conn.execute(
        "SELECT d.id, d.doc_type, d.file_name, d.content_type, d.uploaded_at, d.sha256, d.version, d.superseded_by, "
        "d.scan_status, d.scan_detail, d.size_bytes, d.page_count, e.fields, e.original_fields, e.field_meta, "
        "e.low_confidence, e.missing_fields, e.confidence FROM claim_documents d "
        "LEFT JOIN extracted_fields e ON e.document_id = d.id WHERE d.claim_id = %s ORDER BY d.id", (claim_id,)).fetchall()
    decisions = conn.execute(
        "SELECT d.decided_by, d.outcome, d.rule_checks, d.approved_loss, d.reason, d.reason_code, d.versions, d.created_at, "
        "u.full_name AS by_name "
        "FROM decisions d LEFT JOIN users u ON u.id = d.user_id WHERE d.claim_id = %s ORDER BY d.created_at, d.id",
        (claim_id,)).fetchall()
    pays = conn.execute("SELECT id, round, amount, approved_loss, deductible_applied, status, transaction_ref, created_at, "
                        "completed_at, last_error FROM payments WHERE claim_id = %s ORDER BY round, id", (claim_id,)).fetchall()
    payment = next((p for p in reversed(pays) if p["status"] != "failed"), None)
    request = conn.execute("SELECT doc_types, message, due_date, reminded_at, created_at FROM document_requests "
                           "WHERE claim_id = %s AND status = 'open'", (claim_id,)).fetchone()
    disputes = conn.execute("SELECT reason, claim_status, status, response, created_at, resolved_at FROM claim_disputes "
                            "WHERE claim_id = %s ORDER BY id", (claim_id,)).fetchall()
    policy_out = {k: policy[k] for k in ("policy_number", "policy_type", "vehicle_reg_no", "vehicle_make", "vehicle_model",
                                         "vehicle_year", "start_date", "end_date", "status", "sum_insured", "deductible",
                                         "remaining_limit")}

    if user.role == "customer":
        missing = []
        last = decisions[-1] if decisions else None
        if claim["status"] == "Awaiting documents" and last and last["outcome"] == "more_info_requested":
            missing = [last["reason"]]
        shown = ("amount", "approved_loss", "deductible_applied", "status", "transaction_ref", "created_at", "round")
        rejection = next((d["reason"] for d in reversed(decisions) if d["outcome"] == "rejected"), None)
        return clean({
            "claim": {k: claim[k] for k in ("id", "claim_number", "status", "accident_date", "accident_location",
                                            "description", "claimed_amount", "accident_area", "fault",
                                            "police_report_filed", "witness_present", "created_at", "updated_at",
                                            "reopen_count")},
            "policy": policy_out,
            "documents": [{k: d[k] for k in ("id", "doc_type", "file_name", "uploaded_at", "version", "superseded_by",
                                             "scan_status", "size_bytes")} for d in documents],
            "timeline": [{"outcome": CUSTOMER_OUTCOME_TEXT.get(d["outcome"], d["outcome"]), "created_at": d["created_at"],
                          "reason": d["reason"] if d["outcome"] in ("rejected", "more_info_requested") else None}
                         for d in decisions],
            "requested": missing,
            "document_request": request and {**request, "still_needed": _still_needed(conn, claim_id)},
            "rejection_reason": rejection if claim["status"] == "Rejected" else None,
            "disputes": disputes,
            "payment": payment and {k: payment[k] for k in shown},
            "payments": [{k: p[k] for k in shown} for p in pays if p["status"] == "completed"],
        })

    customer = conn.execute("SELECT id, full_name, email, phone, date_of_birth, address_changed_at, created_at "
                            "FROM users WHERE id = %s", (claim["customer_id"],)).fetchone()
    duplicate_check = conn.execute("SELECT * FROM duplicate_checks WHERE claim_id = %s", (claim_id,)).fetchone()
    if duplicate_check:  # add the manager's latest finding to every match
        reviews = latest_reviews(conn, claim_id)
        for m in duplicate_check["matches"].get("matches", []):
            m.update(key=match_key(m), review=reviews.get(match_key(m)))
    return clean({
        "claim": claim,
        "customer": customer,
        "policy": policy_out,
        "documents": documents,
        "policy_check": conn.execute("SELECT * FROM policy_checks WHERE claim_id = %s", (claim_id,)).fetchone(),
        "duplicate_check": duplicate_check,
        "payment_block": payments.duplicate_block(conn, claim_id),
        "fraud": conn.execute("SELECT * FROM fraud_scores WHERE claim_id = %s", (claim_id,)).fetchone(),
        "summary": conn.execute("SELECT * FROM claim_summaries WHERE claim_id = %s", (claim_id,)).fetchone(),
        "decisions": decisions,
        "payment": payment,
        "payments": [{**p, "attempts": conn.execute("SELECT action, outcome, detail, created_at FROM payment_attempts "
                                                    "WHERE payment_id = %s ORDER BY id", (p["id"],)).fetchall()} for p in pays],
        "document_request": request,
        "disputes": disputes,
        "corrections": conn.execute("SELECT f.document_id, f.field, f.original_value, f.previous_value, f.new_value, f.reason, "
                                    "f.created_at, u.full_name AS corrected_by FROM field_corrections f JOIN users u "
                                    "ON u.id = f.corrected_by WHERE f.claim_id = %s ORDER BY f.id", (claim_id,)).fetchall(),
        "assignments": conn.execute("SELECT a.action, a.reason, a.created_at, f.full_name AS from_name, t.full_name AS to_name, "
                                    "b.full_name AS changed_by FROM claim_assignments a LEFT JOIN users f ON f.id = a.from_user "
                                    "LEFT JOIN users t ON t.id = a.to_user LEFT JOIN users b ON b.id = a.changed_by "
                                    "WHERE a.claim_id = %s ORDER BY a.id", (claim_id,)).fetchall(),
        "job": conn.execute("SELECT status, attempts, max_attempts, last_error, queued_at, finished_at, next_retry_at FROM jobs "
                            "WHERE claim_id = %s ORDER BY id DESC LIMIT 1", (claim_id,)).fetchone(),
        "sla": conn.execute(f"SELECT {due_at_sql()} AS due_at, coalesce({due_at_sql()} < now(), FALSE) AS overdue "
                            "FROM claims c WHERE c.id = %s", (claim_id,)).fetchone(),
        "min_confidence": settings.min_field_confidence,
        "assigned_to": conn.execute("SELECT id, full_name, role FROM users WHERE id = %s",
                                    (claim["assigned_to"],)).fetchone() if claim["assigned_to"] else None,
        "audit": conn.execute("SELECT actor, actor_role, action, details, before, after, reason, versions, created_at FROM audit_logs WHERE "
                              "(entity_type = 'claim' AND entity_id = %(id)s) OR (details->>'claim_id')::int = %(id)s "
                              "ORDER BY created_at, id", {"id": claim_id}).fetchall(),
        "can_approve_up_to": user.approval_limit,
    })


# ---------------------------------------------------------------------------
# Reviewer actions
# ---------------------------------------------------------------------------

class ReviewIn(BaseModel):
    action: str = Field(pattern="^(approve|reject|request_documents|escalate|uphold)$")
    reason: str = Field(default="", max_length=1000)
    approved_loss: float | None = Field(default=None, gt=0)
    documents: list[str] = []
    due_date: date | None = None       # request_documents: until when the customer should answer
    reason_code: str = Field(default="other", pattern="^(not_covered|documents|duplicate|fraud_suspected|other)$")  # reject


class FieldsIn(BaseModel):
    fields: dict
    reason: str = Field(default="", max_length=500)


def _may_decide(claim: dict, user: User) -> None:
    if claim["status"] not in OPEN_REVIEW:
        raise HTTPException(409, f"Claim is '{claim['status']}', not waiting for review")
    if user.role == "approver":
        if claim["status"] == "Escalated":
            raise HTTPException(403, "Escalated claims are handled by a manager")
        if claim["assigned_to"] not in (None, user.id):
            raise HTTPException(403, "This claim is assigned to another approver")


def _take(conn: psycopg.Connection, claim: dict, user: User) -> None:
    """Whoever decides a claim becomes its reviewer; the history shows it."""
    assign(conn, claim["id"], user.id, "transferred" if claim["assigned_to"] else "assigned", "Decided the claim", user.id)


@router.post("/claims/{claim_id}/review")
def review_claim(claim_id: int, body: ReviewIn, user: User = Depends(require_roles(*REVIEWERS)),
                 conn: psycopg.Connection = Depends(get_db)):
    claim = load_claim(conn, claim_id, user, for_update=True)
    _may_decide(claim, user)
    amount, versions = float(claim["claimed_amount"]), claim_versions(conn, claim_id)
    before = {"status": claim["status"]}
    customer_id, number = claim["customer_id"], claim["claim_number"]

    if body.action == "approve":
        approved = body.approved_loss if body.approved_loss is not None else amount
        if approved > amount:
            raise HTTPException(422, "The approved amount cannot be more than the claimed amount")
        if user.approval_limit is None or approved > user.approval_limit:
            raise HTTPException(403, f"Rs {approved:,.0f} is above your approval limit of "
                                     f"Rs {(user.approval_limit or 0):,.0f}: escalate it instead")
        blocked = payments.duplicate_block(conn, claim_id)
        if blocked:
            raise HTTPException(409, blocked)
        if conn.execute("SELECT 1 FROM claim_documents d WHERE d.claim_id = %s AND d.superseded_by IS NULL AND d.doc_type = ANY(%s) "
                        "AND d.uploaded_at > (SELECT max(created_at) FROM decisions WHERE claim_id = %s AND decided_by = 'decision_engine')",
                        (claim_id, list(READABLE_TYPES), claim_id)).fetchone():
            raise HTTPException(409, "The customer added a document after the last checks. Run the checks again first.")
        due, _, paid_before = payments.amount_due(conn, claim, approved)
        if paid_before and due <= 0:
            raise HTTPException(422, f"Rs {paid_before:,.2f} was already paid, so this amount gives no further payment. "
                                     "Approve a higher amount, or keep the earlier decision.")
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, approved_loss, reason, versions) "
                     "VALUES (%s, %s, %s, 'approved', %s, %s, %s)",
                     (claim_id, user.role, user.id, approved, body.reason or "Approved after review", Jsonb(versions)))
        set_status(conn, claim_id, "Approved")
        _take(conn, claim, user)
        audit(conn, user.email, user.id, "claim_approved", "claim", claim_id, {"approved_loss": approved}, before=before,
              after={"status": "Approved"}, reason=body.reason or "Approved after review", versions=versions)
        notify(conn, customer_id, claim_id, f"Claim {number} was approved for Rs {approved:,.2f}. Payment is being processed.")
        conn.commit()  # the approval stands even if the payment gateway does not answer
        try:
            payment = payments.pay_claim(conn, claim_id, user.email, user.id)
        except payments.PaymentError as e:
            return {"status": "Approved", "payment": None, "payment_error": str(e)}
        return clean({"status": "Paid" if payment["status"] == "completed" else "Payment initiated", "payment": payment})

    if not body.reason.strip():
        raise HTTPException(422, "Please give a reason")
    if body.action == "reject":
        if claim["reopened_from"] == "Paid":
            raise HTTPException(409, "This claim was already paid: keep the earlier decision or approve a higher amount")
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason, reason_code, versions) "
                     "VALUES (%s, %s, %s, 'rejected', %s, %s, %s)",
                     (claim_id, user.role, user.id, body.reason, body.reason_code, Jsonb(versions)))
        set_status(conn, claim_id, "Rejected")
        _take(conn, claim, user)
        audit(conn, user.email, user.id, "claim_rejected", "claim", claim_id, {"reason_code": body.reason_code}, before=before,
              after={"status": "Rejected"}, reason=body.reason, versions=versions)
        notify(conn, customer_id, claim_id, f"Claim {number} was rejected. Reason: {body.reason}")
        return {"status": "Rejected"}

    if body.action == "uphold":
        if not claim["reopened_from"] or not claim["reopen_count"]:
            raise HTTPException(409, "Only a reopened claim has an earlier decision to keep")
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason, versions) "
                     "VALUES (%s, %s, %s, 'upheld', %s, %s)", (claim_id, user.role, user.id, body.reason, Jsonb(versions)))
        set_status(conn, claim_id, claim["reopened_from"])
        _take(conn, claim, user)
        audit(conn, user.email, user.id, "decision_upheld", "claim", claim_id, before=before,
              after={"status": claim["reopened_from"]}, reason=body.reason, versions=versions)
        notify(conn, customer_id, claim_id, f"We reviewed claim {number} again and the earlier decision stays. {body.reason}")
        return {"status": claim["reopened_from"]}

    if body.action == "request_documents":
        if any(d not in DOC_TYPES for d in body.documents):
            raise HTTPException(422, "Unknown document type")
        if body.due_date and body.due_date < clock.today():
            raise HTTPException(422, "The due date cannot be in the past")
        wanted = [DOC_LABELS.get(d, d) for d in body.documents]
        reason = body.reason + (f" Please upload: {', '.join(wanted)}." if wanted else "")
        due = open_document_request(conn, claim, body.documents, reason, body.due_date, user.id)
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason) "
                     "VALUES (%s, %s, %s, 'more_info_requested', %s)", (claim_id, user.role, user.id, reason))
        set_status(conn, claim_id, "Awaiting documents")
        audit(conn, user.email, user.id, "documents_requested", "claim", claim_id, {"documents": body.documents, "due_date": due},
              before=before, after={"status": "Awaiting documents"}, reason=reason)
        notify(conn, customer_id, claim_id, f"Claim {number} needs more information. {reason} Please answer by {due:%d/%m/%Y}.")
        return {"status": "Awaiting documents", "due_date": due.isoformat()}

    # escalate
    if user.role == "manager":
        raise HTTPException(409, "Managers are the last level of review")
    manager = pick_reviewer(conn, claim["tenant_id"], "manager", amount)
    conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason) "
                 "VALUES (%s, 'approver', %s, 'escalated', %s)", (claim_id, user.id, body.reason))
    set_status(conn, claim_id, "Escalated")
    assign(conn, claim_id, manager, "escalated", body.reason, user.id)
    if manager:
        notify(conn, manager, claim_id, f"Claim {number} was escalated to you. Reason: {body.reason}")
    audit(conn, user.email, user.id, "claim_escalated", "claim", claim_id, before=before, after={"status": "Escalated"},
          reason=body.reason)
    return {"status": "Escalated"}


@router.post("/claims/{claim_id}/pay")
def pay(claim_id: int, user: User = Depends(require_roles(*REVIEWERS)), conn: psycopg.Connection = Depends(get_db)):
    """Request or retry payment for an approved claim. Safe to repeat: the receipt is checked first, so it is paid once."""
    load_claim(conn, claim_id, user)
    try:
        return clean(payments.pay_claim(conn, claim_id, user.email, user.id))
    except payments.PaymentError as e:
        raise HTTPException(409, str(e)) from e


@router.patch("/documents/{document_id}/fields")
def correct_fields(document_id: int, body: FieldsIn, user: User = Depends(require_roles(*REVIEWERS)),
                   conn: psycopg.Connection = Depends(get_db)):
    """A reviewer corrects what the Document agent read, or types in what it could not read.
    The original reading stays in original_fields."""
    row = conn.execute("SELECT e.*, d.claim_id, d.doc_type, d.superseded_by FROM claim_documents d "
                       "LEFT JOIN extracted_fields e ON e.document_id = d.id WHERE d.id = %s", (document_id,)).fetchone()
    if not row or row["doc_type"] not in READABLE_TYPES:
        raise HTTPException(404, "This document has no fields to correct")
    _may_decide(load_claim(conn, row["claim_id"], user, for_update=True), user)
    if row["superseded_by"]:
        raise HTTPException(409, "This is an earlier version of the document; correct the current one")
    if row["fields"] is None:  # unreadable scan: start from an empty reading
        empty = nothing_read(row["doc_type"])
        row = {**row, **empty, "original_fields": empty["fields"]}
        conn.execute("INSERT INTO extracted_fields (document_id, claim_id, fields, original_fields, missing_fields) VALUES (%s, %s, %s, %s, %s)",
                     (document_id, row["claim_id"], Jsonb({**empty["fields"], "read_by": empty["method"]}), Jsonb(empty["fields"]),
                      Jsonb(empty["missing_fields"])))
    old, changes = row["fields"], {}
    for field, value in body.fields.items():
        try:
            value = normalise_value(field, value)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        if old.get(field) != value:
            changes[field] = value
    if not changes:
        return {"saved": True, "changed": []}
    original = row["original_fields"] or old
    for field, value in changes.items():
        conn.execute("INSERT INTO field_corrections (document_id, claim_id, field, original_value, previous_value, new_value, reason, corrected_by) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                     (document_id, row["claim_id"], field, Jsonb(original.get(field)), Jsonb(old.get(field)), Jsonb(value),
                      body.reason or None, user.id))
    new = {**old, **changes, "corrected_by": user.email}
    conn.execute("UPDATE extracted_fields SET fields = %s, original_fields = %s, invoice_number = %s, vehicle_reg_no = %s, amount = %s, "
                 "low_confidence = %s, missing_fields = %s WHERE document_id = %s",
                 (Jsonb(new), Jsonb(original), new.get("invoice_number"), new.get("vehicle_reg_no"), new.get("total"),
                  Jsonb([f for f in row["low_confidence"] or [] if f not in changes]),
                  Jsonb([f for f in row["missing_fields"] or [] if new.get(f) in (None, "", [])]), document_id))
    audit(conn, user.email, user.id, "fields_corrected", "document", document_id, {"claim_id": row["claim_id"]},
          before={k: old.get(k) for k in changes}, after=changes, reason=body.reason or None)
    return {"saved": True, "changed": sorted(changes)}


@router.post("/claims/{claim_id}/reprocess")
def reprocess(claim_id: int, background: BackgroundTasks, user: User = Depends(require_roles(*REVIEWERS)),
              conn: psycopg.Connection = Depends(get_db)):
    """Run the agents again: after a correction, a new document, or when a service was down."""
    claim = load_claim(conn, claim_id, user)
    if user.role == "approver":
        _may_decide(claim, user)  # approvers only for the claims they review; managers for any open claim
    if claim["status"] not in ("Submitted", "Processing", "Awaiting documents", "Pending review", "Escalated"):
        raise HTTPException(409, f"Claim is '{claim['status']}'")
    audit(conn, user.email, user.id, "reprocess_requested", "claim", claim_id)
    conn.commit()
    return {"mode": enqueue_claim(claim_id, background, force=True)}
