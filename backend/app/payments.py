"""
Payment simulator: no real money moves and no bank details are ever collected.

Payment = min(remaining limit, max(0, approved loss - deductible))

Paid exactly once per claim:
- the claim row is locked (SELECT ... FOR UPDATE), so two requests at the same moment queue up;
- the idempotency key pay-claim-<id> is UNIQUE, so a second request returns the first payment;
- a partial unique index allows only one active payment per claim (db/init.sql).
"""

from __future__ import annotations

from datetime import datetime

import psycopg

from .events import audit, notify, set_status


class PaymentError(Exception):
    pass


def calculate(approved_loss: float, deductible: float, remaining_limit: float) -> float:
    return round(min(remaining_limit, max(0.0, approved_loss - deductible)), 2)


def latest_approval(conn: psycopg.Connection, claim_id: int) -> dict | None:
    return conn.execute(
        "SELECT * FROM decisions WHERE claim_id = %s AND outcome IN ('auto_approved', 'approved') "
        "ORDER BY created_at DESC, id DESC LIMIT 1", (claim_id,)).fetchone()


def pay_claim(conn: psycopg.Connection, claim_id: int, actor_email: str = "payment_simulator",
              actor_id: int | None = None) -> dict:
    """Pays an approved claim, or returns the existing payment if it was already paid."""
    claim = conn.execute("SELECT * FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()
    if not claim:
        raise PaymentError("Claim not found")

    key = f"pay-claim-{claim_id}"
    existing = conn.execute("SELECT * FROM payments WHERE idempotency_key = %s", (key,)).fetchone()
    if existing:
        audit(conn, actor_email, actor_id, "payment_repeat_request", "payment", existing["id"],
              {"claim_id": claim_id, "result": "returned existing payment"})
        return {**existing, "already_paid": True}

    if claim["status"] not in ("Approved", "Payment initiated"):
        raise PaymentError(f"Claim is '{claim['status']}': only approved claims can be paid")
    approval = latest_approval(conn, claim_id)
    if not approval or approval["approved_loss"] is None:
        raise PaymentError("No approval with an approved amount was found")

    # The approver's limit must cover the amount (the engine's auto-approval is limited by AUTO_APPROVE_LIMIT)
    if approval["user_id"] is not None:
        approver = conn.execute("SELECT approval_limit FROM users WHERE id = %s", (approval["user_id"],)).fetchone()
        if approver["approval_limit"] is None or float(approval["approved_loss"]) > float(approver["approval_limit"]):
            raise PaymentError("The approved amount is above the approver's limit")

    policy = conn.execute("SELECT * FROM policies WHERE id = %s FOR UPDATE", (claim["policy_id"],)).fetchone()
    approved_loss = float(approval["approved_loss"])
    deductible = float(policy["deductible"])
    amount = calculate(approved_loss, deductible, float(policy["remaining_limit"]))

    payment = conn.execute(
        "INSERT INTO payments (claim_id, idempotency_key, approved_loss, deductible_applied, amount, status, approved_by) "
        "VALUES (%s, %s, %s, %s, %s, 'initiated', %s) ON CONFLICT (idempotency_key) DO NOTHING RETURNING *",
        (claim_id, key, approved_loss, min(deductible, approved_loss), amount, approval["user_id"])).fetchone()
    if payment is None:  # another request inserted it a moment ago
        existing = conn.execute("SELECT * FROM payments WHERE idempotency_key = %s", (key,)).fetchone()
        return {**existing, "already_paid": True}
    set_status(conn, claim_id, "Payment initiated")

    # Complete it in the same transaction: reference, reduce the policy limit, claim -> Paid
    ref = f"SIMTXN-{datetime.now():%Y%m%d}-{claim_id:06d}"
    payment = conn.execute("UPDATE payments SET status = 'completed', transaction_ref = %s WHERE id = %s RETURNING *",
                           (ref, payment["id"])).fetchone()
    conn.execute("UPDATE policies SET remaining_limit = remaining_limit - %s WHERE id = %s", (amount, policy["id"]))
    set_status(conn, claim_id, "Paid")
    audit(conn, actor_email, actor_id, "payment_completed", "payment", payment["id"],
          {"claim_id": claim_id, "amount": amount, "approved_loss": approved_loss, "deductible": deductible,
           "transaction_ref": ref})
    notify(conn, claim["customer_id"], claim_id,
           f"Your claim {claim['claim_number']} has been paid: Rs {amount:,.2f} (approved Rs {approved_loss:,.2f} "
           f"minus deductible Rs {deductible:,.2f}). Reference {ref}.")
    return {**payment, "already_paid": False}
