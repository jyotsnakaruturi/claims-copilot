"""
Payments: no real money moves and no bank details are ever collected (services/payment_gateway.py is a simulator).

Payment = min(remaining limit, max(0, approved loss - deductible)), minus what was already paid on a reopened claim

Paid exactly once, also when the gateway does not answer:
1. begin()   the claim is locked, the amount and a unique key are saved as an 'initiated' payment, and committed;
2. settle()  the gateway is called with that key. After a timeout the receipt is looked up BEFORE any retry;
             every attempt is recorded in payment_attempts. No answer at all: the payment stays 'initiated' and
             maintenance.py (or the Retry button) continues later with the same key;
3. finish()  the receipt is stored, the policy limit reduced and the claim marked Paid, under the claim lock.
A partial unique index allows one live payment per claim and round (round 2 = after the claim was reopened).
"""

from __future__ import annotations

import time
import uuid

import psycopg
from psycopg.types.json import Jsonb

from . import gateway
from .agents.duplicates import blocking_matches
from .config import settings
from .events import audit, claim_versions, notify, set_status


class PaymentError(Exception):
    pass


BLOCK_TEXT = {"not_investigated": "has not been investigated by a manager yet",
              "pending_evidence": "is waiting for evidence", "confirmed": "was confirmed as a duplicate"}


def calculate(approved_loss: float, deductible: float, remaining_limit: float) -> float:
    return round(min(remaining_limit, max(0.0, approved_loss - deductible)), 2)


def latest_approval(conn: psycopg.Connection, claim_id: int) -> dict | None:
    return conn.execute(
        "SELECT * FROM decisions WHERE claim_id = %s AND outcome IN ('auto_approved', 'approved') "
        "ORDER BY created_at DESC, id DESC LIMIT 1", (claim_id,)).fetchone()


def duplicate_block(conn: psycopg.Connection, claim_id: int) -> str | None:
    """Why a possible duplicate stops this claim from being paid (None = nothing stops it)."""
    blocking = blocking_matches(conn, claim_id)
    if not blocking:
        return None
    m = blocking[0]
    return f"Payment is blocked: the match with claim {m['claim_number']} {BLOCK_TEXT[m['review_status']]}"


def amount_due(conn: psycopg.Connection, claim: dict, approved_loss: float) -> tuple[float, float, float]:
    """(amount to pay now, deductible applied, already paid in earlier rounds)."""
    policy = conn.execute("SELECT deductible, remaining_limit FROM policies WHERE id = %s", (claim["policy_id"],)).fetchone()
    paid = float(conn.execute("SELECT coalesce(sum(amount), 0) AS n FROM payments WHERE claim_id = %s AND status = 'completed'",
                              (claim["id"],)).fetchone()["n"])
    # Money already on its way for other claims of this policy is not available any more
    reserved = float(conn.execute(
        "SELECT coalesce(sum(pay.amount), 0) AS n FROM payments pay JOIN claims c ON c.id = pay.claim_id "
        "WHERE c.policy_id = %s AND c.id <> %s AND pay.status = 'initiated'", (claim["policy_id"], claim["id"])).fetchone()["n"])
    deductible = float(policy["deductible"])
    limit = max(0.0, float(policy["remaining_limit"]) - reserved)
    total = calculate(approved_loss, deductible, limit + paid)
    return round(max(0.0, total - paid), 2), min(deductible, approved_loss), paid


def begin(conn: psycopg.Connection, claim_id: int) -> tuple[dict, dict, bool]:
    """Returns (claim, payment, already_completed). The caller commits."""
    claim = conn.execute("SELECT * FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()
    if not claim:
        raise PaymentError("Claim not found")
    existing = conn.execute("SELECT * FROM payments WHERE claim_id = %s AND round = %s AND status IN ('initiated', 'completed')",
                            (claim_id, claim["reopen_count"] + 1)).fetchone()
    if existing and existing["status"] == "completed":
        return claim, existing, True
    if claim["status"] == "Paid":  # reopened and the earlier decision was upheld: the earlier payment stands
        last = conn.execute("SELECT * FROM payments WHERE claim_id = %s AND status = 'completed' ORDER BY round DESC LIMIT 1",
                            (claim_id,)).fetchone()
        if last:
            return claim, last, True
    if claim["status"] not in ("Approved", "Payment initiated"):
        raise PaymentError(f"Claim is '{claim['status']}': only approved claims can be paid")
    if existing:
        return claim, existing, False  # continue an unfinished payment with the same key

    blocked = duplicate_block(conn, claim_id)
    if blocked:
        raise PaymentError(blocked)
    approval = latest_approval(conn, claim_id)
    if not approval or approval["approved_loss"] is None:
        raise PaymentError("No approval with an approved amount was found")
    approved_loss = float(approval["approved_loss"])
    # The approver's limit must cover the amount (the engine's auto-approval is limited by AUTO_APPROVE_LIMIT)
    if approval["user_id"] is not None:
        approver = conn.execute("SELECT approval_limit FROM users WHERE id = %s", (approval["user_id"],)).fetchone()
        if approver["approval_limit"] is None or approved_loss > float(approver["approval_limit"]):
            raise PaymentError("The approved amount is above the approver's limit")

    conn.execute("SELECT 1 FROM policies WHERE id = %s FOR UPDATE", (claim["policy_id"],))
    amount, deductible, _ = amount_due(conn, claim, approved_loss)
    payment = conn.execute(
        "INSERT INTO payments (claim_id, round, idempotency_key, approved_loss, deductible_applied, amount, status, approved_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, 'initiated', %s) RETURNING *",
        (claim_id, claim["reopen_count"] + 1, f"pay-{claim['claim_number']}-r{claim['reopen_count'] + 1}-{uuid.uuid4().hex[:12]}",
         approved_loss, deductible, amount, approval["user_id"])).fetchone()
    set_status(conn, claim_id, "Payment initiated")
    return claim, payment, False


def _attempt(conn: psycopg.Connection, payment_id: int, action: str, outcome: str, detail: str = "") -> None:
    conn.execute("INSERT INTO payment_attempts (payment_id, action, outcome, detail) VALUES (%s, %s, %s, %s)",
                 (payment_id, action, outcome, detail[:500]))
    conn.commit()


def settle(conn: psycopg.Connection, claim: dict, payment: dict) -> dict | None:
    """Asks the gateway until there is a receipt. Returns None when it is still unknown whether the money was sent."""
    tried = conn.execute("SELECT count(*) AS n FROM payment_attempts WHERE payment_id = %s AND action = 'pay'",
                         (payment["id"],)).fetchone()["n"]
    key, error = payment["idempotency_key"], ""
    for attempt in range(settings.payment_max_attempts):
        if tried or attempt:  # it may already be paid: look for the receipt before paying again
            try:
                receipt = gateway.receipt(key)
            except gateway.GatewayTimeout as e:
                error = str(e)
                _attempt(conn, payment["id"], "receipt_check", "timeout", error)
                continue
            _attempt(conn, payment["id"], "receipt_check", "receipt_found" if receipt else "no_receipt",
                     receipt["reference"] if receipt else "")
            if receipt:
                return receipt
        try:
            receipt = gateway.pay(key, float(payment["amount"]), claim["claim_number"])
            _attempt(conn, payment["id"], "pay", "paid", receipt["reference"])
            return receipt
        except gateway.GatewayTimeout as e:
            error = str(e)
            _attempt(conn, payment["id"], "pay", "timeout", error)
            time.sleep(min(0.2 * 2 ** attempt, 2))
        except gateway.GatewayDeclined as e:
            _attempt(conn, payment["id"], "pay", "declined", str(e))
            conn.execute("UPDATE payments SET status = 'failed', last_error = %s WHERE id = %s", (str(e), payment["id"]))
            set_status(conn, claim["id"], "Approved")
            conn.commit()
            raise PaymentError(str(e)) from e
    conn.execute("UPDATE payments SET last_error = %s WHERE id = %s", (error, payment["id"]))
    conn.commit()
    return None


def finish(conn: psycopg.Connection, claim_id: int, payment_id: int, receipt: dict, actor_email: str,
           actor_id: int | None) -> tuple[dict, bool]:
    """Stores the receipt once. Returns (payment, completed_now)."""
    claim = conn.execute("SELECT * FROM claims WHERE id = %s FOR UPDATE", (claim_id,)).fetchone()
    payment = conn.execute("SELECT * FROM payments WHERE id = %s FOR UPDATE", (payment_id,)).fetchone()
    if payment["status"] == "completed":
        return payment, False
    if round(float(receipt["amount"]), 2) != round(float(payment["amount"]), 2):
        raise PaymentError("The gateway's receipt shows another amount; a person must check this payment")
    payment = conn.execute(
        "UPDATE payments SET status = 'completed', transaction_ref = %s, receipt = %s, last_error = NULL, completed_at = now() "
        "WHERE id = %s RETURNING *", (receipt["reference"], Jsonb(receipt), payment_id)).fetchone()
    amount, approved, deductible = (float(payment[k]) for k in ("amount", "approved_loss", "deductible_applied"))
    conn.execute("UPDATE policies SET remaining_limit = remaining_limit - %s WHERE id = %s", (amount, claim["policy_id"]))
    set_status(conn, claim_id, "Paid")
    audit(conn, actor_email, actor_id, "payment_completed", "payment", payment_id,
          {"claim_id": claim_id, "amount": amount, "approved_loss": approved, "deductible": deductible,
           "transaction_ref": receipt["reference"], "round": payment["round"]},
          before={"status": claim["status"]}, after={"status": "Paid"}, versions=claim_versions(conn, claim_id))
    extra = " as an additional payment after your claim was reopened" if payment["round"] > 1 else ""
    notify(conn, claim["customer_id"], claim_id,
           f"Your claim {claim['claim_number']} has been paid: Rs {amount:,.2f}{extra} (approved Rs {approved:,.2f} "
           f"minus deductible Rs {deductible:,.2f}). Reference {receipt['reference']}.")
    return payment, True


def pay_claim(conn: psycopg.Connection, claim_id: int, actor_email: str = "payment_simulator",
              actor_id: int | None = None) -> dict:
    """
    Pays an approved claim, or returns the existing payment if it was already paid. Commits as it goes, because
    the key must be saved before the gateway is called. Check `status`: 'initiated' = waiting for the gateway.
    """
    claim, payment, done = begin(conn, claim_id)
    conn.commit()
    if done:
        audit(conn, actor_email, actor_id, "payment_repeat_request", "payment", payment["id"],
              {"claim_id": claim_id, "result": "returned existing payment"})
        conn.commit()
        return {**payment, "already_paid": True}
    receipt = settle(conn, claim, payment)
    if receipt is None:
        audit(conn, actor_email, actor_id, "payment_unconfirmed", "payment", payment["id"],
              {"claim_id": claim_id, "note": "No answer from the gateway; the receipt will be checked before any retry"})
        conn.commit()
        return {**conn.execute("SELECT * FROM payments WHERE id = %s", (payment["id"],)).fetchone(), "already_paid": False}
    payment, now = finish(conn, claim_id, payment["id"], receipt, actor_email, actor_id)
    conn.commit()
    return {**payment, "already_paid": not now}
