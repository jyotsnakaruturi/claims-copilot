"""
Case handling around a decision (mostly for managers):

- assign, transfer and bulk-reassign claims, always with a reason; the history is kept in claim_assignments;
- investigate a possible duplicate: cleared, confirmed or pending evidence. Anything but "cleared" blocks payment;
- a customer disputes a final decision; a manager reopens the claim or declines. Nothing earlier is changed:
  decisions are only ever added, and the receipt of an earlier payment stays as it is.
"""

from __future__ import annotations

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from ..agents.duplicates import match_key
from ..auth import REVIEWERS, User, require_roles
from ..db import get_db
from ..events import assign, audit, claim_versions, clean, notify, notify_managers, set_status
from .claims import OPEN_REVIEW, load_claim

router = APIRouter(tags=["case handling"])

ASSIGNABLE = (*OPEN_REVIEW, "Awaiting documents")
DISPUTABLE = ("Rejected", "Paid")


class Reason(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


# --- Assignment ----------------------------------------------------------------

class AssignIn(Reason):
    to_user: int


class BulkAssignIn(AssignIn):
    claim_ids: list[int] = Field(min_length=1, max_length=200)


@router.get("/reviewers")
def reviewers(user: User = Depends(require_roles("manager")), conn: psycopg.Connection = Depends(get_db)):
    """Who a claim can be given to, with their open work."""
    return clean(conn.execute(
        "SELECT u.id, u.full_name, u.role, u.approval_limit, count(c.id) AS open_claims FROM users u "
        "LEFT JOIN claims c ON c.assigned_to = u.id AND c.status = ANY(%s) "
        "WHERE u.role = ANY(%s) AND u.is_active GROUP BY u.id ORDER BY u.role, u.full_name",
        (list(ASSIGNABLE), list(REVIEWERS))).fetchall())


def _reviewer(conn: psycopg.Connection, user_id: int) -> dict:
    row = conn.execute("SELECT id, full_name, role, approval_limit FROM users WHERE id = %s AND is_active AND role = ANY(%s)",
                       (user_id, list(REVIEWERS))).fetchone()  # row-level security: only this insurer's staff
    if not row:
        raise HTTPException(422, "Choose an active approver or manager")
    return row


def _why_not(claim: dict, target: dict) -> str | None:
    if claim["status"] not in ASSIGNABLE:
        return f"is {claim['status']}"
    if claim["assigned_to"] == target["id"]:
        return f"is already assigned to {target['full_name']}"
    if claim["status"] == "Escalated" and target["role"] != "manager":
        return "is escalated: only a manager can take it"
    if target["approval_limit"] is None or float(claim["claimed_amount"]) > float(target["approval_limit"]):
        return f"is above {target['full_name']}'s approval limit"
    return None


def _move(conn: psycopg.Connection, claim: dict, target: dict, action: str, reason: str, user: User) -> None:
    previous = conn.execute("SELECT full_name FROM users WHERE id = %s", (claim["assigned_to"],)).fetchone()
    assign(conn, claim["id"], target["id"], action, reason, user.id)
    audit(conn, user.email, user.id, "claim_assigned", "claim", claim["id"], {"action": action},
          before={"assigned_to": previous and previous["full_name"]}, after={"assigned_to": target["full_name"]}, reason=reason)
    if target["id"] != user.id:
        notify(conn, target["id"], claim["id"], f"Claim {claim['claim_number']} was assigned to you. Reason: {reason}")


@router.post("/claims/bulk-assign")
def bulk_assign(body: BulkAssignIn, user: User = Depends(require_roles("manager")), conn: psycopg.Connection = Depends(get_db)):
    """Moves several claims at once. Claims that cannot be moved are listed with the reason; the others are moved."""
    target, moved, skipped = _reviewer(conn, body.to_user), [], []
    for claim_id in sorted(set(body.claim_ids)):
        claim = conn.execute("SELECT * FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()
        problem = _why_not(claim, target) if claim else "was not found"
        if problem:
            skipped.append({"claim_id": claim_id, "claim_number": claim and claim["claim_number"], "reason": problem})
            continue
        _move(conn, claim, target, "bulk", body.reason, user)
        moved.append(claim["claim_number"])
    return {"assigned_to": target["full_name"], "moved": moved, "skipped": skipped}


@router.post("/claims/{claim_id}/assign")
def assign_claim(claim_id: int, body: AssignIn, user: User = Depends(require_roles("manager")),
                 conn: psycopg.Connection = Depends(get_db)):
    claim, target = load_claim(conn, claim_id, user, for_update=True), _reviewer(conn, body.to_user)
    problem = _why_not(claim, target)
    if problem:
        raise HTTPException(409, f"Claim {claim['claim_number']} {problem}")
    _move(conn, claim, target, "transferred" if claim["assigned_to"] else "assigned", body.reason, user)
    return {"assigned_to": target["full_name"]}


# --- Duplicate investigation -----------------------------------------------------

class DuplicateIn(Reason):
    match_key: str
    status: str = Field(pattern="^(cleared|confirmed|pending_evidence)$")


@router.post("/claims/{claim_id}/duplicates")
def review_duplicate(claim_id: int, body: DuplicateIn, user: User = Depends(require_roles("manager")),
                     conn: psycopg.Connection = Depends(get_db)):
    claim = load_claim(conn, claim_id, user, for_update=True)
    if claim["status"] not in (*ASSIGNABLE, "Approved"):
        raise HTTPException(409, f"Claim is '{claim['status']}': its matches can no longer be changed")
    check = conn.execute("SELECT matches FROM duplicate_checks WHERE claim_id = %s", (claim_id,)).fetchone()
    match = next((m for m in ((check or {}).get("matches") or {}).get("matches", []) if match_key(m) == body.match_key), None)
    if not match:
        raise HTTPException(404, "This match was not found on the claim")
    before = conn.execute("SELECT status FROM duplicate_reviews WHERE claim_id = %s AND match_key = %s ORDER BY id DESC LIMIT 1",
                          (claim_id, body.match_key)).fetchone()
    conn.execute("INSERT INTO duplicate_reviews (claim_id, match_key, status, reason, reviewed_by) VALUES (%s, %s, %s, %s, %s)",
                 (claim_id, body.match_key, body.status, body.reason, user.id))
    audit(conn, user.email, user.id, "duplicate_reviewed", "claim", claim_id, {"match": match["detail"]},
          before={"status": before["status"] if before else "not_investigated"}, after={"status": body.status}, reason=body.reason)
    if claim["assigned_to"] and claim["assigned_to"] != user.id:
        notify(conn, claim["assigned_to"], claim_id, f"Claim {claim['claim_number']}: the possible duplicate was marked "
                                                     f"{body.status.replace('_', ' ')}. {body.reason}")
    return {"status": body.status, "payment_blocked": body.status != "cleared"}


# --- Disputes and reopening --------------------------------------------------------

@router.post("/claims/{claim_id}/dispute", status_code=201)
def dispute(claim_id: int, body: Reason, user: User = Depends(require_roles("customer")),
            conn: psycopg.Connection = Depends(get_db)):
    claim = load_claim(conn, claim_id, user, for_update=True)
    if claim["status"] not in DISPUTABLE:
        raise HTTPException(409, "Only a final decision (rejected or paid) can be disputed")
    if conn.execute("SELECT 1 FROM claim_disputes WHERE claim_id = %s AND status = 'open'", (claim_id,)).fetchone():
        raise HTTPException(409, "You have already disputed this decision; we are looking into it")
    conn.execute("INSERT INTO claim_disputes (claim_id, raised_by, reason, claim_status) VALUES (%s, %s, %s, %s)",
                 (claim_id, user.id, body.reason, claim["status"]))
    audit(conn, user.email, user.id, "claim_disputed", "claim", claim_id, {"decision": claim["status"]}, reason=body.reason)
    notify_managers(conn, claim["tenant_id"], claim_id, f"The customer disputes the decision on claim {claim['claim_number']}: {body.reason}")
    notify(conn, user.id, claim_id, f"We received your dispute for claim {claim['claim_number']}. A claims manager will look into it.")
    return {"status": "open"}


def _close_dispute(conn: psycopg.Connection, claim_id: int, status: str, response: str, user: User) -> bool:
    return conn.execute("UPDATE claim_disputes SET status = %s, response = %s, resolved_by = %s, resolved_at = now() "
                        "WHERE claim_id = %s AND status = 'open'", (status, response, user.id, claim_id)).rowcount > 0


@router.post("/claims/{claim_id}/dispute/decline")
def decline_dispute(claim_id: int, body: Reason, user: User = Depends(require_roles("manager")),
                    conn: psycopg.Connection = Depends(get_db)):
    claim = load_claim(conn, claim_id, user, for_update=True)
    if not _close_dispute(conn, claim_id, "declined", body.reason, user):
        raise HTTPException(409, "This claim has no open dispute")
    audit(conn, user.email, user.id, "dispute_declined", "claim", claim_id, reason=body.reason)
    notify(conn, claim["customer_id"], claim_id, f"We looked into your dispute for claim {claim['claim_number']}. "
                                                 f"The decision stays the same. {body.reason}")
    return {"status": "declined"}


@router.post("/claims/{claim_id}/reopen")
def reopen(claim_id: int, body: Reason, user: User = Depends(require_roles("manager")), conn: psycopg.Connection = Depends(get_db)):
    """Puts a rejected or paid claim back into review. Earlier decisions, payments and receipts stay untouched."""
    claim = load_claim(conn, claim_id, user, for_update=True)
    if claim["status"] not in DISPUTABLE:
        raise HTTPException(409, f"Claim is '{claim['status']}': only a rejected or paid claim can be reopened")
    conn.execute("UPDATE claims SET reopened_from = status, reopen_count = reopen_count + 1 WHERE id = %s", (claim_id,))
    conn.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, reason, versions) "
                 "VALUES (%s, 'manager', %s, 'reopened', %s, %s)", (claim_id, user.id, body.reason, Jsonb(claim_versions(conn, claim_id))))
    set_status(conn, claim_id, "Escalated")
    assign(conn, claim_id, user.id, "reopened", body.reason, user.id)
    _close_dispute(conn, claim_id, "reopened", body.reason, user)
    audit(conn, user.email, user.id, "claim_reopened", "claim", claim_id, before={"status": claim["status"]},
          after={"status": "Escalated"}, reason=body.reason)
    notify(conn, claim["customer_id"], claim_id, f"Claim {claim['claim_number']} was reopened and is being reviewed again.")
    return {"status": "Escalated"}
