"""
The MCP toolbox: five tool groups (document, policy, claims, fraud, payment) behind ONE MCP server.

Every tool takes a login token as its first argument, checks the caller's role and opens the database as
that person (db.connect_as), so PostgreSQL itself hides other insurers' and other customers' rows.
Customer tools take the customer ID from the token, never from the request text, so the chatbot can
only ever see the logged-in customer's own data.

The LangGraph workflow calls these tools through the MCP protocol (app/mcp_server.py) with a
short-lived system token. Results are plain JSON (numbers, strings, lists).
"""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
from psycopg.types.json import Jsonb

from . import clock, embeddings, payments, policies, storage
from .agents import document as document_agent
from .agents import duplicates as duplicates_agent
from .agents import fraud_agent, policy as policy_agent
from .auth import REVIEWERS, User, require_token_role
from .config import settings
from .db import connect_as
from .events import assign, audit, claim_versions, clean, notify, set_status
from .fraud.collect import claim_features, current_documents

SYSTEM_ONLY = ()  # require_token_role always lets the workflow's system token through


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
    with connect_as(user) as conn:
        _claim(conn, claim_id, user)
        rows = conn.execute("SELECT id, doc_type, file_name, content_type, version, uploaded_at FROM claim_documents "
                            "WHERE claim_id = %s AND superseded_by IS NULL ORDER BY id", (claim_id,)).fetchall()
    return clean({"documents": rows})


def document_extract(token: str, document_id: int) -> dict:
    """Read one document (PDF text or OCR) and store its extracted fields."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect_as(user) as conn:
        doc = conn.execute("SELECT * FROM claim_documents WHERE id = %s", (document_id,)).fetchone()
        if not doc:
            raise ValueError(f"Document {document_id} not found")
        data, error = storage.get_file(doc["object_key"]), None
        try:
            result = document_agent.extract(doc["doc_type"], data, doc["content_type"], doc["file_name"])
        except document_agent.OcrUnavailable as e:
            error = f"Scanned document could not be read: OCR (Tesseract) is not available here ({e})"
        except Exception as e:
            error = f"Could not read the file: {type(e).__name__}: {e}"
        if error:
            if not _apply_corrections(conn, document_id, {})[1]:
                return {"document_id": document_id, "doc_type": doc["doc_type"], "fields": {}, "missing_fields": [], "error": error}
            result = document_agent.nothing_read(doc["doc_type"])  # a reviewer typed the values in
        fields = result["fields"]
        if result["method"] != "skipped":
            fields, corrected = _apply_corrections(conn, document_id, fields)
            result["missing_fields"] = [x for x in result["missing_fields"] if fields.get(x) in (None, "", [])]
            result["low_confidence"] = [x for x in result["low_confidence"] if x not in corrected]
            conn.execute(
                """
                INSERT INTO extracted_fields (document_id, claim_id, fields, original_fields, field_meta, low_confidence,
                                              invoice_number, vehicle_reg_no, amount, confidence, missing_fields, ocr_text)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (document_id) DO UPDATE SET fields = EXCLUDED.fields, original_fields = EXCLUDED.original_fields,
                    field_meta = EXCLUDED.field_meta, low_confidence = EXCLUDED.low_confidence,
                    invoice_number = EXCLUDED.invoice_number, vehicle_reg_no = EXCLUDED.vehicle_reg_no,
                    amount = EXCLUDED.amount, confidence = EXCLUDED.confidence,
                    missing_fields = EXCLUDED.missing_fields, ocr_text = EXCLUDED.ocr_text, created_at = now()
                """,
                (document_id, doc["claim_id"], Jsonb({**fields, "read_by": result["method"]}), Jsonb(result["fields"]),
                 Jsonb(result["field_meta"]), Jsonb(result["low_confidence"]), fields.get("invoice_number"),
                 fields.get("vehicle_reg_no"), fields.get("total"), result["confidence"], Jsonb(result["missing_fields"]),
                 result["text"]))
            audit(conn, user.email, user.id, "document_processed", "document", document_id,
                  {"claim_id": doc["claim_id"], "method": result["method"], "missing_fields": result["missing_fields"],
                   "low_confidence": result["low_confidence"], "confidence": result["confidence"]})
    return clean({"document_id": document_id, "doc_type": doc["doc_type"], "fields": fields,
                  "missing_fields": result["missing_fields"], "low_confidence": result["low_confidence"],
                  "confidence": result["confidence"], "method": result["method"]})


def _apply_corrections(conn: psycopg.Connection, document_id: int, fields: dict) -> tuple[dict, set[str]]:
    """Reading a document again must not undo what a reviewer corrected. Returns (fields, corrected field names)."""
    rows = conn.execute("SELECT DISTINCT ON (field) field, new_value FROM field_corrections WHERE document_id = %s "
                        "ORDER BY field, id DESC", (document_id,)).fetchall()
    return {**fields, **{r["field"]: r["new_value"] for r in rows}}, {r["field"] for r in rows}


# ---------------------------------------------------------------------------
# Policy tools
# ---------------------------------------------------------------------------

def policy_get(token: str, claim_id: int) -> dict:
    """The policy a claim was made under."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        return clean({**policy, "status": policies.status_on(policy)})


def policy_verify(token: str, claim_id: int) -> dict:
    """Check the policy was in force and the damage is covered; store the result with clause evidence."""
    user = require_token_role(token, *SYSTEM_ONLY)
    embeddings.ensure_loaded()
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        lines = [item.get("description", "") for d in current_documents(conn, claim_id)
                 if d["doc_type"] == "repair_invoice" for item in d["fields"].get("line_items") or []]
        if claim["status"] in duplicates_agent.DECIDED:  # checked afterwards: the cover that was left when the claim was made
            paid = conn.execute("SELECT coalesce(sum(p.amount), 0) AS n FROM payments p JOIN claims c ON c.id = p.claim_id "
                                "WHERE c.policy_id = %s AND p.status = 'completed' AND p.created_at >= %s",
                                (policy["id"], claim["created_at"])).fetchone()["n"]
            policy = {**policy, "remaining_limit": policy["remaining_limit"] + paid}
        result = policy_agent.check_policy(conn, claim, policy, lines)
        conn.execute(
            """
            INSERT INTO policy_checks (claim_id, policy_active, covered, verdict, exclusions, deductible, coverage_limit,
                                       evidence, loss_date, wording_version, endorsements)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET policy_active = EXCLUDED.policy_active, covered = EXCLUDED.covered,
                verdict = EXCLUDED.verdict, exclusions = EXCLUDED.exclusions, deductible = EXCLUDED.deductible,
                coverage_limit = EXCLUDED.coverage_limit, evidence = EXCLUDED.evidence, loss_date = EXCLUDED.loss_date,
                wording_version = EXCLUDED.wording_version, endorsements = EXCLUDED.endorsements, created_at = now()
            """,
            (claim_id, result["policy_active"], result["covered"], result["verdict"], Jsonb(result["exclusions"]),
             result["deductible"], result["coverage_limit"],
             Jsonb({"clauses": result["evidence"], "reasons": result["reasons"], "wording": clean(result["wording"])}),
             claim["accident_date"], (result["wording"] or {}).get("version"), Jsonb(clean(result["endorsements"]))))
        audit(conn, user.email, user.id, "policy_checked", "claim", claim_id,
              {"verdict": result["verdict"], "reasons": result["reasons"]},
              versions={"policy_wording": result["wording"], "endorsements": result["endorsements"],
                        "loss_date": claim["accident_date"]})
    return clean(result)


def policy_search(token: str, question: str, policy_type: str = "comprehensive", on_date: str | None = None,
                  claim_id: int | None = None) -> dict:
    """Search the policy wording (exact clause, page and version) that was valid on a date. With claim_id: the wording
    and endorsements valid on that claim's loss date. Default date: today."""
    user = require_token_role(token, "customer", *REVIEWERS)
    embeddings.ensure_loaded()
    day = date.fromisoformat(on_date) if on_date else clock.today()
    with connect_as(user) as conn:
        codes: list[str] = []
        if claim_id is not None:
            claim = _claim(conn, claim_id, user)
            policy, day = _policy(conn, claim["policy_id"]), claim["accident_date"]
            policy_type = policy["policy_type"]
            codes = [e["code"] for e in policy_agent.endorsements_on(conn, policy["id"], day)]
        elif user.role == "customer":
            own = conn.execute("SELECT id, policy_type FROM policies WHERE customer_id = %s "
                               "ORDER BY (%s BETWEEN start_date AND end_date) DESC, start_date DESC", (user.id, day)).fetchall()
            mine = next((p for p in own if p["policy_type"] == policy_type), own[0] if own else None)
            if mine:
                policy_type = mine["policy_type"]
                codes = [e["code"] for e in policy_agent.endorsements_on(conn, mine["id"], day)]
        documents = policy_agent.documents_on(conn, policy_type, day, user.tenant_id, codes)
        return clean({"policy_type": policy_type, "on_date": day, "endorsements": codes,
                      "wording": [{"document": d["document_name"], "title": d["title"], "version": d["version"],
                                   "effective_from": d["effective_from"], "effective_to": d["effective_to"]} for d in documents],
                      "clauses": policy_agent.search_clauses(conn, question, documents, 4)})


# ---------------------------------------------------------------------------
# Claims tools
# ---------------------------------------------------------------------------

def claims_start(token: str, claim_id: int, force: bool = False) -> dict:
    """Mark a claim as Processing and return what the workflow needs. Skips claims already being processed."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user, for_update=True)
        allowed = ("Submitted", "Awaiting documents") + (("Processing", "Pending review", "Escalated") if force else ())
        if claim["status"] not in allowed:
            return {"skip": True, "reason": f"Claim is '{claim['status']}'"}
        set_status(conn, claim_id, "Processing")
        audit(conn, user.email, user.id, "workflow_started", "claim", claim_id,
              before={"status": claim["status"]}, after={"status": "Processing"})
        policy = _policy(conn, claim["policy_id"])
        customer = conn.execute("SELECT full_name FROM users WHERE id = %s", (claim["customer_id"],)).fetchone()
        docs = conn.execute("SELECT id, doc_type, file_name FROM claim_documents WHERE claim_id = %s "
                            "AND superseded_by IS NULL ORDER BY id", (claim_id,)).fetchall()
    return clean({"skip": False, "claim": claim, "policy": policy, "customer_name": customer["full_name"],
                  "documents": docs})


def claims_get(token: str, claim_id: int) -> dict:
    """Claim details. Customers get only their own claims, without internal checks."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        result = {"claim": claim, "policy_number": policy["policy_number"], "vehicle_reg_no": policy["vehicle_reg_no"]}
        result["payments"] = conn.execute("SELECT amount, status, transaction_ref, created_at FROM payments "
                                          "WHERE claim_id = %s ORDER BY round, id", (claim_id,)).fetchall()
        result["payment"] = result["payments"][-1] if result["payments"] else None
    return clean(result)


def claims_my_overview(token: str) -> dict:
    """The logged-in customer's policies, claims, missing documents and payments (customer ID from the token)."""
    user = require_token_role(token, "customer")
    if user.is_system:
        raise PermissionError("This tool is for customers")
    with connect_as(user) as conn:
        own = conn.execute(
            "SELECT policy_number, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, start_date, end_date, "
            "status, deductible, remaining_limit FROM policies WHERE customer_id = %s ORDER BY start_date DESC",
            (user.id,)).fetchall()
        claims = conn.execute(
            """
            SELECT c.claim_number, c.status, c.claimed_amount, c.accident_date, c.description, c.created_at,
                   p.policy_number, pay.amount AS paid_amount, pay.transaction_ref,
                   (SELECT due_date FROM document_requests r WHERE r.claim_id = c.id AND r.status = 'open') AS documents_due,
                   (SELECT reason FROM decisions d WHERE d.claim_id = c.id AND d.outcome IN
                        ('rejected', 'more_info_requested', 'approved', 'auto_approved')
                    ORDER BY d.created_at DESC LIMIT 1) AS latest_reason,
                   ARRAY(SELECT doc_type FROM claim_documents WHERE claim_id = c.id AND superseded_by IS NULL) AS documents
            FROM claims c JOIN policies p ON p.id = c.policy_id LEFT JOIN LATERAL (
                SELECT sum(amount) AS amount, string_agg(transaction_ref, ', ' ORDER BY round) AS transaction_ref
                FROM payments WHERE claim_id = c.id AND status = 'completed') pay ON TRUE
            WHERE c.customer_id = %s ORDER BY c.created_at DESC
            """, (user.id,)).fetchall()
    return clean({"customer": user.full_name, "policies": policies.with_status(own), "claims": claims})


def claims_check_duplicates(token: str, claim_id: int) -> dict:
    """Look for the same invoice, file or accident in other claims; count this customer's recent claims."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        policy = _policy(conn, claim["policy_id"])
        invoices = [d["fields"]["invoice_number"] for d in current_documents(conn, claim_id)
                    if d["doc_type"] == "repair_invoice" and d["fields"].get("invoice_number")]
        result = duplicates_agent.check_duplicates(conn, claim, policy, invoices)
        conn.execute(
            """
            INSERT INTO duplicate_checks (claim_id, is_clear, previous_claims_count, matches) VALUES (%s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET is_clear = EXCLUDED.is_clear,
                previous_claims_count = EXCLUDED.previous_claims_count, matches = EXCLUDED.matches, created_at = now()
            """,
            (claim_id, result["is_clear"], result["previous_claims_total"],
             Jsonb({"matches": result["matches"], "claims_last_12_months": result["claims_last_12_months"],
                    "previous_rejected": result["previous_rejected"], "flagged_claims": result["flagged_claims"],
                    "earlier_claims_checked": result["earlier_claims_checked"]})))
        audit(conn, user.email, user.id, "duplicates_checked", "claim", claim_id,
              {"is_clear": result["is_clear"], "matches": [m["detail"] for m in result["matches"]],
               "earlier_claims_checked": result["earlier_claims_checked"], "flagged_claims": result["flagged_claims"]})
    return clean(result)


def claims_save_summary(token: str, claim_id: int, summary: dict, model: str, structure_valid: bool) -> dict:
    """Store the Claims Intelligence Agent's summary."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect_as(user) as conn:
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
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        due = open_document_request(conn, claim, missing_documents, reason, None, None)
        conn.execute("INSERT INTO decisions (claim_id, decided_by, outcome, reason) "
                     "VALUES (%s, 'decision_engine', 'more_info_requested', %s)", (claim_id, reason))
        set_status(conn, claim_id, "Awaiting documents", None)
        notify(conn, claim["customer_id"], claim_id, f"Claim {claim['claim_number']} needs more documents. {reason} "
                                                     f"Please send them by {due:%d/%m/%Y}.")
        audit(conn, user.email, user.id, "documents_requested", "claim", claim_id,
              {"missing": missing_documents, "due_date": due}, before={"status": claim["status"]},
              after={"status": "Awaiting documents"})
    return {"status": "Awaiting documents", "reason": reason, "due_date": due.isoformat()}


def open_document_request(conn: psycopg.Connection, claim: dict, doc_types: list[str], message: str,
                          due_date: date | None, requested_by: int | None) -> date:
    """One open request per claim: a new one replaces the one before it. Returns the due date."""
    due = due_date or clock.today() + timedelta(days=settings.document_due_days)
    conn.execute("UPDATE document_requests SET status = 'closed' WHERE claim_id = %s AND status = 'open'", (claim["id"],))
    conn.execute("INSERT INTO document_requests (claim_id, requested_by, doc_types, message, due_date) VALUES (%s, %s, %s, %s, %s)",
                 (claim["id"], requested_by, Jsonb(doc_types), message, due))
    return due


def pick_reviewer(conn: psycopg.Connection, tenant_id: int, role: str, amount: float) -> int | None:
    """The active reviewer of this insurer with the fewest open claims whose limit covers the amount."""
    row = conn.execute(
        """
        SELECT u.id FROM users u
        LEFT JOIN claims c ON c.assigned_to = u.id AND c.status IN ('Pending review', 'Escalated')
        WHERE u.tenant_id = %s AND u.role = %s AND u.is_active AND (u.approval_limit IS NULL OR u.approval_limit >= %s)
        GROUP BY u.id ORDER BY count(c.id), u.id LIMIT 1
        """, (tenant_id, role, amount)).fetchone()
    return row["id"] if row else None


def claims_record_decision(token: str, claim_id: int, outcome: str, rule_checks: dict, reason: str) -> dict:
    """Store the decision engine's result, set the status and assign a reviewer when needed."""
    user = require_token_role(token, *SYSTEM_ONLY)
    if outcome not in ("auto_approved", "human_review"):
        raise ValueError("The engine can only auto-approve or send to human review")
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user, for_update=True)
        if outcome == "auto_approved" and (claim["reopen_count"] or payments.duplicate_block(conn, claim_id)):
            raise ValueError("Reopened claims and claims with an open duplicate match are decided by a person")
        amount, versions = float(claim["claimed_amount"]), claim_versions(conn, claim_id)
        conn.execute(
            "INSERT INTO decisions (claim_id, decided_by, outcome, rule_checks, approved_loss, reason, versions) "
            "VALUES (%s, 'decision_engine', %s, %s, %s, %s, %s)",
            (claim_id, outcome, Jsonb(rule_checks), amount if outcome == "auto_approved" else None, reason, Jsonb(versions)))
        if outcome == "auto_approved":
            set_status(conn, claim_id, "Approved", None)
            notify(conn, claim["customer_id"], claim_id,
                   f"Good news: claim {claim['claim_number']} was approved. Payment is being processed.")
            status, assignee = "Approved", None
        else:
            fraud = conn.execute("SELECT risk_level FROM fraud_scores WHERE claim_id = %s", (claim_id,)).fetchone()
            max_approver = conn.execute("SELECT max(approval_limit) AS m FROM users WHERE role = 'approver' AND is_active "
                                        "AND tenant_id = %s", (claim["tenant_id"],)).fetchone()["m"] or 0
            why = ("high fraud risk" if fraud is not None and fraud["risk_level"] == "High"
                   else "a possible duplicate needs investigation" if payments.duplicate_block(conn, claim_id)
                   else "amount above the approvers' limit" if amount > float(max_approver)
                   else "reopened claim" if claim["reopen_count"] else None)
            status = "Escalated" if why else "Pending review"
            # Keep the reviewer who already has the claim, if that person may still decide it
            assignee = _current_reviewer(conn, claim, status) or \
                pick_reviewer(conn, claim["tenant_id"], "manager" if why else "approver", amount)
            set_status(conn, claim_id, status)
            assign(conn, claim_id, assignee, "escalated" if why else "auto",
                   f"Sent to a manager: {why}" if why else "Assigned to the approver with the fewest open claims")
            notify(conn, claim["customer_id"], claim_id,
                   f"Claim {claim['claim_number']} is being reviewed by our claims team. We will update you here.")
            if assignee:
                notify(conn, assignee, claim_id, f"Claim {claim['claim_number']} was assigned to you for review.")
        audit(conn, user.email, user.id, "decision_recorded", "claim", claim_id,
              {"outcome": outcome, "assigned_to": assignee,
               "failed_rules": [k for k, v in rule_checks.items() if not v["passed"]]},
              before={"status": claim["status"]}, after={"status": status}, reason=reason, versions=versions)
    return {"status": status, "assigned_to": assignee}


def _current_reviewer(conn: psycopg.Connection, claim: dict, status: str) -> int | None:
    row = conn.execute("SELECT id, role FROM users WHERE id = %s AND is_active", (claim["assigned_to"],)).fetchone()
    return row["id"] if row and (status != "Escalated" or row["role"] == "manager") else None


# ---------------------------------------------------------------------------
# Fraud tools
# ---------------------------------------------------------------------------

def fraud_score(token: str, claim_id: int) -> dict:
    """Score fraud risk (0-100, Low/Medium/High) with the XGBoost model and store the score with its main reasons."""
    user = require_token_role(token, *SYSTEM_ONLY)
    with connect_as(user) as conn:
        claim = _claim(conn, claim_id, user)
        before = conn.execute("SELECT score, risk_level, model_version FROM fraud_scores WHERE claim_id = %s", (claim_id,)).fetchone()
        try:
            result = fraud_agent.score(claim_features(conn, claim))
        except fraud_agent.FraudUnavailable as e:
            conn.execute("DELETE FROM fraud_scores WHERE claim_id = %s", (claim_id,))  # never keep a stale score
            audit(conn, user.email, user.id, "fraud_score_unavailable", "claim", claim_id, before=before, reason=str(e))
            conn.commit()  # keep the delete: the error below would roll it back
            raise
        conn.execute(
            """
            INSERT INTO fraud_scores (claim_id, score, risk_level, indicators, missing_inputs, model_version)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (claim_id) DO UPDATE SET score = EXCLUDED.score, risk_level = EXCLUDED.risk_level,
                indicators = EXCLUDED.indicators, missing_inputs = EXCLUDED.missing_inputs,
                model_version = EXCLUDED.model_version, created_at = now()
            """,
            (claim_id, result["score"], result["risk_level"],
             Jsonb({"top_factors": result["indicators"], "features": result["features"], "threshold": result["threshold"]}),
             Jsonb(result["missing_inputs"]), result["model_version"]))
        audit(conn, user.email, user.id, "fraud_scored", "claim", claim_id, {"missing_inputs": result["missing_inputs"]},
              before=before, after={k: result[k] for k in ("score", "risk_level")},
              versions={"fraud_model": result["model_version"]})
    return clean(result)


# ---------------------------------------------------------------------------
# Payment tools
# ---------------------------------------------------------------------------

def payment_pay(token: str, claim_id: int) -> dict:
    """Pay an approved claim once (repeat requests return the same payment)."""
    user = require_token_role(token, *REVIEWERS)
    with connect_as(user) as conn:
        _claim(conn, claim_id, user)
        result = payments.pay_claim(conn, claim_id, user.email, user.id)
    return clean(result)


def payment_get(token: str, claim_id: int) -> dict:
    """The payments for a claim (the latest, and all of them if the claim was reopened)."""
    user = require_token_role(token, "customer", *REVIEWERS)
    with connect_as(user) as conn:
        _claim(conn, claim_id, user)
        rows = conn.execute("SELECT amount, approved_loss, deductible_applied, status, transaction_ref, round, created_at "
                            "FROM payments WHERE claim_id = %s ORDER BY round, id", (claim_id,)).fetchall()
    return clean({"payment": rows[-1] if rows else None, "payments": rows})


TOOL_GROUPS = {
    "document": [document_list, document_extract],
    "policy": [policy_get, policy_verify, policy_search],
    "claims": [claims_start, claims_get, claims_my_overview, claims_check_duplicates, claims_save_summary,
               claims_request_documents, claims_record_decision],
    "fraud": [fraud_score],
    "payment": [payment_pay, payment_get],
}
ALL_TOOLS = {fn.__name__: fn for group in TOOL_GROUPS.values() for fn in group}
