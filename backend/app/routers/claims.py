"""
Claims API: customers submit and track claims; approvers and managers review them.

Who can do what (design, section Decision engine and roles):
- customer: submit claims, upload documents, see only their own claims (no internal fraud notes)
- approver: review assigned claims, correct extracted data, request documents, approve up to their limit
- manager: escalated, high-value and suspicious claims, approve up to their limit
- admin: no claim decisions or payments
"""

from __future__ import annotations

from datetime import date

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .. import clock, payments, storage
from ..agents.document import DOC_LABELS
from ..auth import REVIEWERS, User, current_user, require_roles
from ..db import get_db
from ..events import audit, notify, set_status
from ..jobs import enqueue_claim
from ..tools import clean

router = APIRouter(tags=["claims"])

DOC_TYPES = ("repair_invoice", "repair_estimate", "accident_report", "vehicle_photo", "policy", "other")
ALLOWED_FILES = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}
MAX_FILE_BYTES = 10 * 1024 * 1024
OPEN_REVIEW = ("Pending review", "Escalated")

CUSTOMER_OUTCOME_TEXT = {
    "auto_approved": "Approved automatically",
    "human_review": "Sent to our claims team for review",
    "approved": "Approved by our claims team",
    "rejected": "Rejected",
    "more_info_requested": "More documents needed",
    "escalated": "Passed to a senior claims manager",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _load_claim(conn: psycopg.Connection, claim_id: int, user: User, for_update: bool = False) -> dict:
    claim = conn.execute("SELECT * FROM claims WHERE id = %s" + (" FOR UPDATE" if for_update else ""),
                         (claim_id,)).fetchone()
    if not claim:
        raise HTTPException(404, "Claim not found")
    if user.role == "customer" and claim["customer_id"] != user.id:
        raise HTTPException(404, "Claim not found")  # do not reveal that it exists
    if user.role == "admin":
        raise HTTPException(403, "Admins manage users and settings, not claims")
    return claim


async def _read_upload(file: UploadFile) -> tuple[bytes, str]:
    data = await file.read()
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, f"{file.filename} is larger than 10 MB")
    content_type = file.content_type or ""
    if content_type not in ALLOWED_FILES:
        name = (file.filename or "").lower()
        content_type = next((ct for ct, ext in ALLOWED_FILES.items() if name.endswith(ext)), "")
        if name.endswith(".jpeg"):
            content_type = "image/jpeg"
    if content_type not in ALLOWED_FILES:
        raise HTTPException(415, f"{file.filename}: only PDF, JPG and PNG files are accepted")
    return data, content_type


def _store_document(conn: psycopg.Connection, claim: dict, doc_type: str, file_name: str, data: bytes,
                    content_type: str, user: User) -> int:
    if doc_type not in DOC_TYPES:
        raise HTTPException(422, f"Unknown document type {doc_type}")
    key = storage.put_claim_file(claim["claim_number"], file_name, data, content_type)
    doc_id = conn.execute(
        "INSERT INTO claim_documents (claim_id, doc_type, file_name, object_key, content_type, sha256, uploaded_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (claim["id"], doc_type, storage.safe_name(file_name), key, content_type, storage.sha256(data), user.id)
    ).fetchone()["id"]
    audit(conn, user.email, user.id, "document_uploaded", "document", doc_id,
          {"claim_id": claim["id"], "doc_type": doc_type, "file_name": file_name})
    return doc_id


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
async def submit_claim(
    background: BackgroundTasks,
    policy_id: int = Form(...),
    accident_date: date = Form(...),
    accident_location: str = Form(..., min_length=3, max_length=200),
    description: str = Form(..., min_length=10, max_length=2000),
    claimed_amount: float = Form(..., gt=0, le=10_000_000),
    accident_area: str = Form("Urban", pattern="^(Urban|Rural)$"),
    fault: str = Form(..., pattern="^(Policy Holder|Third Party)$"),
    police_report_filed: bool = Form(False),
    witness_present: bool = Form(False),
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
    uploads = [(t, f.filename or "document", *(await _read_upload(f))) for t, f in zip(doc_types, files)]

    claim_id = conn.execute("SELECT nextval(pg_get_serial_sequence('claims', 'id')) AS id").fetchone()["id"]
    claim = conn.execute(
        """
        INSERT INTO claims (id, claim_number, customer_id, policy_id, accident_date, accident_location, description,
                            claimed_amount, accident_area, fault, police_report_filed, witness_present)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
        """,
        (claim_id, f"CLM-{clock.today().year}-{claim_id:06d}", user.id, policy_id, accident_date,
         accident_location.strip(), description.strip(), claimed_amount, accident_area, fault, police_report_filed,
         witness_present)).fetchone()
    for doc_type, name, data, content_type in uploads:
        _store_document(conn, claim, doc_type, name, data, content_type, user)
    audit(conn, user.email, user.id, "claim_submitted", "claim", claim_id,
          {"claim_number": claim["claim_number"], "amount": claimed_amount})
    notify(conn, user.id, claim_id, f"We have received your claim {claim['claim_number']} for Rs {claimed_amount:,.2f}. "
                                    "We will update you here.")
    conn.commit()  # the workflow runs in another connection: the claim must be saved first
    enqueue_claim(claim_id, background)
    return clean({"id": claim_id, "claim_number": claim["claim_number"], "status": "Submitted"})


@router.post("/claims/{claim_id}/documents", status_code=201)
async def upload_document(claim_id: int, background: BackgroundTasks, doc_type: str = Form(...),
                          file: UploadFile = File(...), user: User = Depends(require_roles("customer")),
                          conn: psycopg.Connection = Depends(get_db)):
    claim = _load_claim(conn, claim_id, user)
    if claim["status"] in ("Paid", "Closed", "Rejected", "Payment initiated"):
        raise HTTPException(409, f"Claim is {claim['status']}; documents can no longer be added")
    data, content_type = await _read_upload(file)
    doc_id = _store_document(conn, claim, doc_type, file.filename or "document", data, content_type, user)
    conn.commit()
    rerun = claim["status"] == "Awaiting documents"
    if rerun:
        enqueue_claim(claim_id, background)
    return {"id": doc_id, "reprocessing": rerun}


@router.get("/documents/{document_id}/file")
def download_document(document_id: int, user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    doc = conn.execute("SELECT * FROM claim_documents WHERE id = %s", (document_id,)).fetchone()
    if not doc:
        raise HTTPException(404, "Document not found")
    _load_claim(conn, doc["claim_id"], user)
    return Response(storage.get_file(doc["object_key"]), media_type=doc["content_type"] or "application/octet-stream",
                    headers={"Content-Disposition": f'inline; filename="{doc["file_name"]}"'})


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
               pay.amount AS paid_amount,
               (SELECT outcome FROM decisions d WHERE d.claim_id = c.id ORDER BY d.created_at DESC, d.id DESC LIMIT 1)
                   AS last_outcome
        FROM claims c JOIN policies p ON p.id = c.policy_id JOIN users u ON u.id = c.customer_id
        LEFT JOIN users r ON r.id = c.assigned_to LEFT JOIN fraud_scores f ON f.claim_id = c.id
        LEFT JOIN payments pay ON pay.claim_id = c.id AND pay.status = 'completed'
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY c.created_at DESC LIMIT 500
        """, params).fetchall()
    if user.role == "customer":
        for r in rows:
            r.pop("fraud_risk"), r.pop("fraud_score"), r.pop("assigned_to_name"), r.pop("assigned_to")
            r["last_outcome"] = CUSTOMER_OUTCOME_TEXT.get(r["last_outcome"], r["last_outcome"])
    return clean(rows)


@router.get("/claims/{claim_id}")
def claim_detail(claim_id: int, user: User = Depends(current_user), conn: psycopg.Connection = Depends(get_db)):
    claim = _load_claim(conn, claim_id, user)
    policy = conn.execute("SELECT * FROM policies WHERE id = %s", (claim["policy_id"],)).fetchone()
    documents = conn.execute(
        "SELECT d.id, d.doc_type, d.file_name, d.content_type, d.uploaded_at, d.sha256, e.fields, e.missing_fields, "
        "e.confidence FROM claim_documents d LEFT JOIN extracted_fields e ON e.document_id = d.id "
        "WHERE d.claim_id = %s ORDER BY d.id", (claim_id,)).fetchall()
    decisions = conn.execute(
        "SELECT d.decided_by, d.outcome, d.rule_checks, d.approved_loss, d.reason, d.created_at, u.full_name AS by_name "
        "FROM decisions d LEFT JOIN users u ON u.id = d.user_id WHERE d.claim_id = %s ORDER BY d.created_at, d.id",
        (claim_id,)).fetchall()
    payment = conn.execute("SELECT amount, approved_loss, deductible_applied, status, transaction_ref, created_at "
                           "FROM payments WHERE claim_id = %s", (claim_id,)).fetchone()
    policy_out = {k: policy[k] for k in ("policy_number", "policy_type", "vehicle_reg_no", "vehicle_make", "vehicle_model",
                                         "vehicle_year", "start_date", "end_date", "status", "sum_insured", "deductible",
                                         "remaining_limit")}

    if user.role == "customer":
        missing = []
        last = decisions[-1] if decisions else None
        if claim["status"] == "Awaiting documents" and last and last["outcome"] == "more_info_requested":
            missing = [last["reason"]]
        return clean({
            "claim": {k: claim[k] for k in ("id", "claim_number", "status", "accident_date", "accident_location",
                                            "description", "claimed_amount", "accident_area", "fault",
                                            "police_report_filed", "witness_present", "created_at", "updated_at")},
            "policy": policy_out,
            "documents": [{k: d[k] for k in ("id", "doc_type", "file_name", "uploaded_at")} for d in documents],
            "timeline": [{"outcome": CUSTOMER_OUTCOME_TEXT.get(d["outcome"], d["outcome"]), "created_at": d["created_at"],
                          "reason": d["reason"] if d["outcome"] in ("rejected", "more_info_requested") else None}
                         for d in decisions],
            "requested": missing,
            "payment": payment,
        })

    customer = conn.execute("SELECT id, full_name, email, phone, date_of_birth, address_changed_at, created_at "
                            "FROM users WHERE id = %s", (claim["customer_id"],)).fetchone()
    return clean({
        "claim": claim,
        "customer": customer,
        "policy": policy_out,
        "documents": documents,
        "policy_check": conn.execute("SELECT * FROM policy_checks WHERE claim_id = %s", (claim_id,)).fetchone(),
        "duplicate_check": conn.execute("SELECT * FROM duplicate_checks WHERE claim_id = %s", (claim_id,)).fetchone(),
        "fraud": conn.execute("SELECT * FROM fraud_scores WHERE claim_id = %s", (claim_id,)).fetchone(),
        "summary": conn.execute("SELECT * FROM claim_summaries WHERE claim_id = %s", (claim_id,)).fetchone(),
        "decisions": decisions,
        "payment": payment,
        "assigned_to": conn.execute("SELECT id, full_name, role FROM users WHERE id = %s",
                                    (claim["assigned_to"],)).fetchone() if claim["assigned_to"] else None,
        "audit": conn.execute("SELECT actor, action, details, created_at FROM audit_logs WHERE "
                              "(entity_type = 'claim' AND entity_id = %(id)s) OR (details->>'claim_id')::int = %(id)s "
                              "ORDER BY created_at, id", {"id": claim_id}).fetchall(),
        "can_approve_up_to": user.approval_limit,
    })


# ---------------------------------------------------------------------------
# Reviewer actions
# ---------------------------------------------------------------------------

class ReviewIn(BaseModel):
    action: str = Field(pattern="^(approve|reject|request_documents|escalate)$")
    reason: str = Field(default="", max_length=1000)
    approved_loss: float | None = Field(default=None, gt=0)
    documents: list[str] = []


class FieldsIn(BaseModel):
    fields: dict


@router.post("/claims/{claim_id}/review")
def review_claim(claim_id: int, body: ReviewIn, user: User = Depends(require_roles(*REVIEWERS)),
                 conn: psycopg.Connection = Depends(get_db)):
    claim = _load_claim(conn, claim_id, user, for_update=True)
    if claim["status"] not in OPEN_REVIEW:
        raise HTTPException(409, f"Claim is '{claim['status']}', not waiting for review")
    if user.role == "approver":
        if claim["status"] == "Escalated":
            raise HTTPException(403, "Escalated claims are handled by a manager")
        if claim["assigned_to"] not in (None, user.id):
            raise HTTPException(403, "This claim is assigned to another approver")
    amount = float(claim["claimed_amount"])
    customer_id, number = claim["customer_id"], claim["claim_number"]

    if body.action == "approve":
        approved = body.approved_loss if body.approved_loss is not None else amount
        if approved > amount:
            raise HTTPException(422, "The approved amount cannot be more than the claimed amount")
        if user.approval_limit is None or approved > user.approval_limit:
            raise HTTPException(403, f"Rs {approved:,.0f} is above your approval limit of "
                                     f"Rs {(user.approval_limit or 0):,.0f}: escalate it instead")
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, approved_loss, reason) "
                     "VALUES (%s, %s, %s, 'approved', %s, %s)",
                     (claim_id, user.role, user.id, approved, body.reason or "Approved after review"))
        set_status(conn, claim_id, "Approved", user.id)
        audit(conn, user.email, user.id, "claim_approved", "claim", claim_id, {"approved_loss": approved})
        notify(conn, customer_id, claim_id, f"Claim {number} was approved for Rs {approved:,.2f}. Payment is being processed.")
        payment = payments.pay_claim(conn, claim_id, user.email, user.id)
        return clean({"status": "Paid", "payment": payment})

    if not body.reason.strip():
        raise HTTPException(422, "Please give a reason")
    if body.action == "reject":
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason) "
                     "VALUES (%s, %s, %s, 'rejected', %s)", (claim_id, user.role, user.id, body.reason))
        set_status(conn, claim_id, "Rejected", user.id)
        audit(conn, user.email, user.id, "claim_rejected", "claim", claim_id, {"reason": body.reason})
        notify(conn, customer_id, claim_id, f"Claim {number} was rejected. Reason: {body.reason}")
        return {"status": "Rejected"}

    if body.action == "request_documents":
        wanted = [DOC_LABELS.get(d, d) for d in body.documents]
        reason = body.reason + (f" Please upload: {', '.join(wanted)}." if wanted else "")
        conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason) "
                     "VALUES (%s, %s, %s, 'more_info_requested', %s)", (claim_id, user.role, user.id, reason))
        set_status(conn, claim_id, "Awaiting documents")
        audit(conn, user.email, user.id, "documents_requested", "claim", claim_id, {"reason": reason})
        notify(conn, customer_id, claim_id, f"Claim {number} needs more information. {reason}")
        return {"status": "Awaiting documents"}

    # escalate
    if user.role == "manager":
        raise HTTPException(409, "Managers are the last level of review")
    manager = conn.execute(
        "SELECT u.id FROM users u LEFT JOIN claims c ON c.assigned_to = u.id AND c.status = 'Escalated' "
        "WHERE u.role = 'manager' AND u.is_active GROUP BY u.id ORDER BY count(c.id), u.id LIMIT 1").fetchone()
    conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason) "
                 "VALUES (%s, 'approver', %s, 'escalated', %s)", (claim_id, user.id, body.reason))
    set_status(conn, claim_id, "Escalated", manager["id"] if manager else None)
    audit(conn, user.email, user.id, "claim_escalated", "claim", claim_id, {"reason": body.reason})
    return {"status": "Escalated"}


@router.post("/claims/{claim_id}/pay")
def pay(claim_id: int, user: User = Depends(require_roles(*REVIEWERS)), conn: psycopg.Connection = Depends(get_db)):
    """Request payment for an approved claim. Safe to repeat: a claim is paid only once."""
    _load_claim(conn, claim_id, user)
    try:
        return clean(payments.pay_claim(conn, claim_id, user.email, user.id))
    except payments.PaymentError as e:
        raise HTTPException(409, str(e)) from e


@router.patch("/documents/{document_id}/fields")
def correct_fields(document_id: int, body: FieldsIn, user: User = Depends(require_roles(*REVIEWERS)),
                   conn: psycopg.Connection = Depends(get_db)):
    """A reviewer corrects what the Document agent read (the change is audited)."""
    row = conn.execute("SELECT e.*, d.claim_id FROM extracted_fields e JOIN claim_documents d ON d.id = e.document_id "
                       "WHERE e.document_id = %s", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "No extracted fields for this document")
    _load_claim(conn, row["claim_id"], user)
    old = row["fields"]
    new = {**old, **body.fields, "corrected_by": user.email}
    total = new.get("total")
    conn.execute("UPDATE extracted_fields SET fields = %s, invoice_number = %s, vehicle_reg_no = %s, amount = %s "
                 "WHERE document_id = %s",
                 (Jsonb(new), new.get("invoice_number"), new.get("vehicle_reg_no"),
                  float(total) if total not in (None, "") else None, document_id))
    audit(conn, user.email, user.id, "fields_corrected", "document", document_id,
          {"claim_id": row["claim_id"], "before": {k: old.get(k) for k in body.fields}, "after": body.fields})
    return {"saved": True}


@router.post("/claims/{claim_id}/reprocess")
def reprocess(claim_id: int, background: BackgroundTasks, user: User = Depends(require_roles("manager")),
              conn: psycopg.Connection = Depends(get_db)):
    """Run the agents again (for example after a service was down)."""
    claim = _load_claim(conn, claim_id, user)
    if claim["status"] not in ("Submitted", "Processing", "Awaiting documents", "Pending review", "Escalated"):
        raise HTTPException(409, f"Claim is '{claim['status']}'")
    audit(conn, user.email, user.id, "reprocess_requested", "claim", claim_id)
    conn.commit()
    return {"mode": enqueue_claim(claim_id, background, force=True)}
