"""
The MCP toolbox: five tool groups (document, policy, claims, fraud, payment) behind ONE MCP server.

Every tool takes a login token as its first argument and checks the caller's role before doing
anything. Customer tools take the customer ID from the token, never from the request text, so the
chatbot can only ever see the logged-in customer's own data.

The LangGraph workflow calls these tools through the MCP protocol (app/mcp_server.py) with a
short-lived system token. Results are plain JSON (numbers, strings, lists).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import psycopg
from psycopg.types.json import Jsonb

from . import embeddings, payments, storage
from .agents import document as document_agent
from .agents import duplicates as duplicates_agent
from .agents import fraud_agent, policy as policy_agent
from .auth import REVIEWERS, User, require_token_role
from .db import connect
from .events import audit, notify, set_status

SYSTEM_ONLY = ()  # require_token_role always lets the workflow's system token through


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


def _claim(conn: psycopg.Connection, claim_id: int, user: User, for_update: bool = False) -> dict:
    row = conn.execute("SELECT * FROM claims WHERE id = %s" + (" FOR UPDATE" if for_update else ""),
                       (claim_id,)).fetchone()
    if not row:
        raise ValueError(f"Claim {claim_id} not found")
    if user.role == "customer" and row["customer_id"] != user.id:
        raise PermissionError("Customers can only see their own claims")
    return row


def _policy(conn: psycopg.Connection, policy_id: int) -> dict:
    return conn.execute("SELECT * FROM policies WHERE id = %s", (policy_id,)).fetchone()


# ---------------------------------------------------------------------------
# Document tools
# ---------------------------------------------------------------------------

def document_list(token: str, claim_id: int) -> dict:
    """List a claim's uploaded documents (type, file name)."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect() as conn:
        _claim(conn, claim_id, user)
        rows = conn.execute("SELECT id, doc_type, file_name, content_type, uploaded_at FROM claim_documents "
                            "WHERE claim_id = %s ORDER BY id", (claim_id,)).fetchall()
    return clean({"documents": rows})


def document_extract(token: str, document_id: int) -> dict:
    """Read one document (PDF text or OCR) and store its extracted fields."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect() as conn:
        doc = conn.execute("SELECT * FROM claim_documents WHERE id = %s", (document_id,)).fetchone()
        if not doc:
            raise ValueError(f"Document {document_id} not found")
        data = storage.get_file(doc["object_key"])
        try:
            result = document_agent.extract(doc["doc_type"], data, doc["content_type"], doc["file_name"])
        except document_agent.OcrUnavailable as e:
            return {"document_id": document_id, "doc_type": doc["doc_type"], "fields": {}, "missing_fields": [],
                    "error": f"Scanned document could not be read: OCR (Tesseract) is not available here ({e})"}
        except Exception as e:
            return {"document_id": document_id, "doc_type": doc["doc_type"], "fields": {}, "missing_fields": [],
                    "error": f"Could not read the file: {type(e).__name__}: {e}"}
        if result["method"] != "skipped":
            f = result["fields"]
            conn.execute(
                """
                INSERT INTO extracted_fields (document_id, claim_id, fields, invoice_number, vehicle_reg_no, amount,
                                              confidence, missing_fields, ocr_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (document_id) DO UPDATE SET fields = EXCLUDED.fields, invoice_number = EXCLUDED.invoice_number,
                    vehicle_reg_no = EXCLUDED.vehicle_reg_no, amount = EXCLUDED.amount, confidence = EXCLUDED.confidence,
                    missing_fields = EXCLUDED.missing_fields, ocr_text = EXCLUDED.ocr_text, created_at = now()
                """,
                (document_id, doc["claim_id"], Jsonb({**f, "read_by": result["method"]}), f.get("invoice_number"),
                 f.get("vehicle_reg_no"), f.get("total"), result["confidence"], Jsonb(result["missing_fields"]),
                 result["text"]))
            audit(conn, user.email, user.id, "document_processed", "document", document_id,
                  {"method": result["method"], "missing_fields": result["missing_fields"]})
    return clean({"document_id": document_id, "doc_type": doc["doc_type"], "fields": result["fields"],
                  "missing_fields": result["missing_fields"], "confidence": result["confidence"],
                  "method": result["method"]})


# ---------------------------------------------------------------------------
# Policy tools
# ---------------------------------------------------------------------------

def policy_get(token: str, claim_id: int) -> dict:
    """The policy a claim was made under."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        return clean(_policy(conn, claim["policy_id"]))


def policy_verify(token: str, claim_id: int) -> dict:
    """Check the policy was in force and the damage is covered; store the result with clause evidence."""
    user = require_token_role(token, *SYSTEM_ONLY)
    embeddings.ensure_loaded()
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        lines = [item.get("description", "") for row in conn.execute(
            "SELECT fields FROM extracted_fields e JOIN claim_documents d ON d.id = e.document_id "
            "WHERE e.claim_id = %s AND d.doc_type = 'repair_invoice'", (claim_id,)).fetchall()
            for item in row["fields"].get("line_items", [])]
        result = policy_agent.check_policy(conn, claim, policy, lines)
        conn.execute(
            """
            INSERT INTO policy_checks (claim_id, policy_active, covered, verdict, exclusions, deductible, coverage_limit, evidence)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET policy_active = EXCLUDED.policy_active, covered = EXCLUDED.covered,
                verdict = EXCLUDED.verdict, exclusions = EXCLUDED.exclusions, deductible = EXCLUDED.deductible,
                coverage_limit = EXCLUDED.coverage_limit, evidence = EXCLUDED.evidence, created_at = now()
            """,
            (claim_id, result["policy_active"], result["covered"], result["verdict"], Jsonb(result["exclusions"]),
             result["deductible"], result["coverage_limit"],
             Jsonb({"clauses": result["evidence"], "reasons": result["reasons"]})))
        audit(conn, user.email, user.id, "policy_checked", "claim", claim_id, {"verdict": result["verdict"]})
    return clean(result)


def policy_search(token: str, question: str, policy_type: str = "comprehensive") -> dict:
    """Search the policy wording for clauses relevant to a question (with citations)."""
    user = require_token_role(token, "customer", *REVIEWERS)
    embeddings.ensure_loaded()
    with connect() as conn:
        if user.role == "customer":
            own = [r["policy_type"] for r in conn.execute(
                "SELECT DISTINCT policy_type FROM policies WHERE customer_id = %s", (user.id,)).fetchall()]
            if policy_type not in own:
                policy_type = own[0] if own else "comprehensive"
        return {"policy_type": policy_type, "clauses": policy_agent.search_clauses(conn, question, policy_type, 4)}


# ---------------------------------------------------------------------------
# Claims tools
# ---------------------------------------------------------------------------

def claims_start(token: str, claim_id: int, force: bool = False) -> dict:
    """Mark a claim as Processing and return what the workflow needs. Skips claims already being processed."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect() as conn:
        claim = _claim(conn, claim_id, user, for_update=True)
        allowed = ("Submitted", "Awaiting documents") + (("Processing", "Pending review", "Escalated") if force else ())
        if claim["status"] not in allowed:
            return {"skip": True, "reason": f"Claim is '{claim['status']}'"}
        set_status(conn, claim_id, "Processing")
        audit(conn, user.email, user.id, "workflow_started", "claim", claim_id, {"previous_status": claim["status"]})
        policy = _policy(conn, claim["policy_id"])
        customer = conn.execute("SELECT full_name FROM users WHERE id = %s", (claim["customer_id"],)).fetchone()
        docs = conn.execute("SELECT id, doc_type, file_name FROM claim_documents WHERE claim_id = %s ORDER BY id",
                            (claim_id,)).fetchall()
    return clean({"skip": False, "claim": claim, "policy": policy, "customer_name": customer["full_name"],
                  "documents": docs})


def claims_get(token: str, claim_id: int) -> dict:
    """Claim details. Customers get only their own claims, without internal checks."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        result = {"claim": claim, "policy_number": policy["policy_number"], "vehicle_reg_no": policy["vehicle_reg_no"]}
        payment = conn.execute("SELECT amount, status, transaction_ref, created_at FROM payments WHERE claim_id = %s",
                               (claim_id,)).fetchone()
        result["payment"] = payment
    return clean(result)


def claims_my_overview(token: str) -> dict:
    """The logged-in customer's policies, claims, missing documents and payments (customer ID from the token)."""
    user = require_token_role(token, "customer")
    if user.is_system:
        raise PermissionError("This tool is for customers")
    with connect() as conn:
        policies = conn.execute(
            "SELECT policy_number, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, start_date, end_date, "
            "status, deductible, remaining_limit FROM policies WHERE customer_id = %s ORDER BY start_date DESC",
            (user.id,)).fetchall()
        claims = conn.execute(
            """
            SELECT c.claim_number, c.status, c.claimed_amount, c.accident_date, c.description, c.created_at,
                   p.policy_number, pay.amount AS paid_amount, pay.transaction_ref,
                   (SELECT reason FROM decisions d WHERE d.claim_id = c.id AND d.outcome IN
                        ('rejected', 'more_info_requested', 'approved', 'auto_approved')
                    ORDER BY d.created_at DESC LIMIT 1) AS latest_reason,
                   ARRAY(SELECT doc_type FROM claim_documents WHERE claim_id = c.id) AS documents
            FROM claims c JOIN policies p ON p.id = c.policy_id LEFT JOIN payments pay ON pay.claim_id = c.id
            WHERE c.customer_id = %s ORDER BY c.created_at DESC
            """, (user.id,)).fetchall()
    return clean({"customer": user.full_name, "policies": policies, "claims": claims})


def claims_check_duplicates(token: str, claim_id: int) -> dict:
    """Look for the same invoice, file or accident in other claims; count this customer's recent claims."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        invoices = [r["invoice_number"] for r in conn.execute(
            "SELECT invoice_number FROM extracted_fields WHERE claim_id = %s AND invoice_number IS NOT NULL",
            (claim_id,)).fetchall()]
        result = duplicates_agent.check_duplicates(conn, claim, policy, invoices)
        conn.execute(
            """
            INSERT INTO duplicate_checks (claim_id, is_clear, previous_claims_count, matches) VALUES (%s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET is_clear = EXCLUDED.is_clear,
                previous_claims_count = EXCLUDED.previous_claims_count, matches = EXCLUDED.matches, created_at = now()
            """,
            (claim_id, result["is_clear"], result["previous_claims_total"],
             Jsonb({"matches": result["matches"], "claims_last_12_months": result["claims_last_12_months"],
                    "previous_rejected": result["previous_rejected"]})))
        audit(conn, user.email, user.id, "duplicates_checked", "claim", claim_id,
              {"is_clear": result["is_clear"], "matches": len(result["matches"])})
    return clean(result)


def claims_save_summary(token: str, claim_id: int, summary: dict, model: str, structure_valid: bool) -> dict:
    """Store the Claims Intelligence Agent's summary."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect() as conn:
        _claim(conn, claim_id, user)
        conn.execute(
            """
            INSERT INTO claim_summaries (claim_id, summary, model, structure_valid) VALUES (%s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET summary = EXCLUDED.summary, model = EXCLUDED.model,
                structure_valid = EXCLUDED.structure_valid, created_at = now()
            """, (claim_id, Jsonb(summary), model, structure_valid))
        audit(conn, user.email, user.id, "summary_written", "claim", claim_id, {"model": model})
    return {"saved": True}


def claims_request_documents(token: str, claim_id: int, missing_documents: list[str]) -> dict:
    """Ask the customer for missing documents (status: Awaiting documents)."""
    user = require_token_role(token, *SYSTEM_ONLY)
    labels = [document_agent.DOC_LABELS.get(m, m) for m in missing_documents]
    reason = "Please upload: " + ", ".join(labels) + "."
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        conn.execute("INSERT INTO decisions (claim_id, decided_by, outcome, reason) "
                     "VALUES (%s, 'decision_engine', 'more_info_requested', %s)", (claim_id, reason))
        set_status(conn, claim_id, "Awaiting documents", None)
        notify(conn, claim["customer_id"], claim_id, f"Claim {claim['claim_number']} needs more documents. {reason}")
        audit(conn, user.email, user.id, "documents_requested", "claim", claim_id, {"missing": missing_documents})
    return {"status": "Awaiting documents", "reason": reason}


def _pick_reviewer(conn: psycopg.Connection, role: str, amount: float) -> int | None:
    row = conn.execute(
        """
        SELECT u.id FROM users u
        LEFT JOIN claims c ON c.assigned_to = u.id AND c.status IN ('Pending review', 'Escalated')
        WHERE u.role = %s AND u.is_active AND (u.approval_limit IS NULL OR u.approval_limit >= %s)
        GROUP BY u.id ORDER BY count(c.id), u.id LIMIT 1
        """, (role, amount)).fetchone()
    return row["id"] if row else None


def claims_record_decision(token: str, claim_id: int, outcome: str, rule_checks: dict, reason: str) -> dict:
    """Store the decision engine's result, set the status and assign a reviewer when needed."""
    user = require_token_role(token, *SYSTEM_ONLY)
    if outcome not in ("auto_approved", "human_review"):
        raise ValueError("The engine can only auto-approve or send to human review")
    with connect() as conn:
        claim = _claim(conn, claim_id, user, for_update=True)
        amount = float(claim["claimed_amount"])
        conn.execute(
            "INSERT INTO decisions (claim_id, decided_by, outcome, rule_checks, approved_loss, reason) "
            "VALUES (%s, 'decision_engine', %s, %s, %s, %s)",
            (claim_id, outcome, Jsonb(rule_checks), amount if outcome == "auto_approved" else None, reason))
        if outcome == "auto_approved":
            set_status(conn, claim_id, "Approved", None)
            notify(conn, claim["customer_id"], claim_id,
                   f"Good news: claim {claim['claim_number']} was approved. Payment is being processed.")
            status, assignee = "Approved", None
        else:
            fraud = conn.execute("SELECT risk_level FROM fraud_scores WHERE claim_id = %s", (claim_id,)).fetchone()
            max_approver = conn.execute("SELECT max(approval_limit) AS m FROM users WHERE role = 'approver' "
                                        "AND is_active").fetchone()["m"] or 0
            escalate = (fraud is not None and fraud["risk_level"] == "High") or amount > float(max_approver)
            status = "Escalated" if escalate else "Pending review"
            assignee = _pick_reviewer(conn, "manager" if escalate else "approver", amount)
            set_status(conn, claim_id, status, assignee)
            notify(conn, claim["customer_id"], claim_id,
                   f"Claim {claim['claim_number']} is being reviewed by our claims team. We will update you here.")
        audit(conn, user.email, user.id, "decision_recorded", "claim", claim_id,
              {"outcome": outcome, "status": status, "assigned_to": assignee,
               "failed_rules": [k for k, v in rule_checks.items() if not v["passed"]]})
    return {"status": status, "assigned_to": assignee}


# ---------------------------------------------------------------------------
# Fraud tools
# ---------------------------------------------------------------------------

def fraud_score(token: str, claim_id: int) -> dict:
    """Score fraud risk with the XGBoost model and store the score with its main reasons."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect() as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        customer = conn.execute("SELECT date_of_birth, address_changed_at FROM users WHERE id = %s",
                                (claim["customer_id"],)).fetchone()
        past = conn.execute("SELECT count(*) AS n FROM claims WHERE customer_id = %s AND id <> %s AND created_at < %s",
                            (claim["customer_id"], claim_id, claim["created_at"])).fetchone()["n"]
        try:
            result = fraud_agent.score(claim, policy, customer, past)
        except fraud_agent.FraudUnavailable:
            conn.execute("DELETE FROM fraud_scores WHERE claim_id = %s", (claim_id,))  # never keep a stale score
            conn.commit()  # keep the delete: the error below would roll it back
            raise
        conn.execute(
            """
            INSERT INTO fraud_scores (claim_id, score, risk_level, indicators, model_version) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET score = EXCLUDED.score, risk_level = EXCLUDED.risk_level,
                indicators = EXCLUDED.indicators, model_version = EXCLUDED.model_version, created_at = now()
            """,
            (claim_id, result["score"], result["risk_level"],
             Jsonb({"top_factors": result["indicators"], "features": result["features"], "threshold": result["threshold"]}),
             result["model_version"]))
        audit(conn, user.email, user.id, "fraud_scored", "claim", claim_id,
              {"score": result["score"], "risk_level": result["risk_level"]})
    return clean(result)


# ---------------------------------------------------------------------------
# Payment tools
# ---------------------------------------------------------------------------

def payment_pay(token: str, claim_id: int) -> dict:
    """Pay an approved claim once (repeat requests return the same payment)."""
    user = require_token_role(token, *REVIEWERS)
    with connect() as conn:
        _claim(conn, claim_id, user)
        result = payments.pay_claim(conn, claim_id, user.email, user.id)
    return clean(result)


def payment_get(token: str, claim_id: int) -> dict:
    """The payment for a claim, if any."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect() as conn:
        _claim(conn, claim_id, user)
        row = conn.execute("SELECT amount, approved_loss, deductible_applied, status, transaction_ref, created_at "
                           "FROM payments WHERE claim_id = %s", (claim_id,)).fetchone()
    return clean({"payment": row})


TOOL_GROUPS = {
    "document": [document_list, document_extract],
    "policy": [policy_get, policy_verify, policy_search],
    "claims": [claims_start, claims_get, claims_my_overview, claims_check_duplicates, claims_save_summary,
               claims_request_documents, claims_record_decision],
    "fraud": [fraud_score],
    "payment": [payment_pay, payment_get],
}
ALL_TOOLS = {fn.__name__: fn for group in TOOL_GROUPS.values() for fn in group}
