"""
Duplicate and history check (plain SQL, no model).

Duplicates: the same invoice number, the same file (SHA-256) or the same vehicle and accident date in any
other claim of the same insurer. A manager can mark each match cleared, confirmed or pending evidence.
History: every earlier claim of this customer or this vehicle (no time limit) is checked for suspicious flags,
and the claims of the last 12 months are counted.
"""

from __future__ import annotations

import re

import psycopg

from ..config import settings

# One row per claim with everything that makes a claim suspicious. A rejection for another reason (not covered,
# missing papers) is not a suspicious flag.
FLAGS = """
    SELECT c.id, c.claim_number, c.status, c.created_at, f.score,
           coalesce(f.score >= %(review_score)s, FALSE) AS high_score,
           EXISTS (SELECT 1 FROM decisions d WHERE d.claim_id = c.id AND d.outcome = 'rejected'
                   AND d.reason_code = 'fraud_suspected') AS fraud_rejection,
           coalesce(m.confirmed, FALSE) AS duplicate_confirmed, coalesce(m.open, FALSE) AS duplicate_open
    FROM claims c
    LEFT JOIN fraud_scores f ON f.claim_id = c.id
    LEFT JOIN LATERAL (
        SELECT bool_or(r.status = 'confirmed') AS confirmed,
               bool_or(coalesce(r.status, 'open') IN ('open', 'pending_evidence')) AS open
        FROM duplicate_checks dc CROSS JOIN LATERAL jsonb_array_elements(dc.matches->'matches') x
        LEFT JOIN LATERAL (SELECT status FROM duplicate_reviews r WHERE r.claim_id = c.id
                           AND r.match_key = (x->>'type') || ':' || (x->>'claim_number') ORDER BY r.id DESC LIMIT 1) r ON TRUE
        WHERE dc.claim_id = c.id) m ON TRUE
"""


def _norm_invoice(number: str | None) -> str | None:
    return re.sub(r"[^A-Z0-9]", "", number.upper()) if number else None


# Decided claims are only checked afterwards, when the check is missing (missing_checks.py)
DECIDED = ("Approved", "Payment initiated", "Paid", "Rejected")


def match_key(match: dict) -> str:
    return f"{match['type']}:{match['claim_number']}"


def _findings(row: dict) -> list[str]:
    """Suspicious facts about a claim, without the model's own score."""
    out = []
    if row["duplicate_confirmed"]:
        out.append("confirmed duplicate")
    elif row["duplicate_open"]:
        out.append("possible duplicate not cleared")
    if row["fraud_rejection"]:
        out.append("rejected for suspected fraud")
    return out


def earlier_claims(conn: psycopg.Connection, claim: dict, policy: dict) -> list[dict]:
    """
    Every earlier claim by this customer or for this vehicle.
    flags:    everything suspicious, including a high fraud score: the history rule sends the new claim to review;
    findings: the same without the score. Only these are an input of the fraud model, otherwise one medium score would
              raise the next claim's score, and that one the next, without any new fact.
    """
    rows = conn.execute(
        FLAGS + """
        JOIN policies p ON p.id = c.policy_id
        WHERE c.tenant_id = %(tenant)s AND c.id <> %(id)s AND c.created_at < %(created)s
          AND (c.customer_id = %(customer)s OR p.vehicle_reg_no = %(vehicle)s)
        ORDER BY c.created_at DESC
        """, {"review_score": settings.fraud_review_score, "tenant": claim["tenant_id"], "id": claim["id"],
              "created": claim["created_at"], "customer": claim["customer_id"], "vehicle": policy["vehicle_reg_no"]}).fetchall()
    return [{**r, "findings": _findings(r),
             "flags": ([f"fraud score {r['score']:.0f}"] if r["high_score"] else []) + _findings(r)} for r in rows]


def flagged_at_garage(conn: psycopg.Connection, claim: dict, garage_name: str | None) -> int:
    """How many earlier claims with suspicious findings used the same garage."""
    if not garage_name:
        return 0
    rows = conn.execute(
        FLAGS + """
        WHERE c.tenant_id = %(tenant)s AND c.id <> %(id)s AND c.created_at < %(created)s AND c.id IN (
            SELECT e.claim_id FROM extracted_fields e JOIN claim_documents d ON d.id = e.document_id
            WHERE d.doc_type = 'repair_invoice' AND lower(trim(e.fields->>'garage_name')) = lower(trim(%(garage)s)))
        """, {"review_score": settings.fraud_review_score, "tenant": claim["tenant_id"], "id": claim["id"],
              "created": claim["created_at"], "garage": garage_name}).fetchall()
    return sum(bool(_findings(r)) for r in rows)


def find_matches(conn: psycopg.Connection, claim: dict, policy: dict, invoice_numbers: list[str]) -> list[dict]:
    """Claims of the same insurer that share an invoice number, a file, or the vehicle and accident date."""
    tenant, matches = claim["tenant_id"], []

    wanted = [n for n in {_norm_invoice(x) for x in invoice_numbers} if n]
    if wanted:
        rows = conn.execute(
            """
            SELECT DISTINCT c.claim_number, c.status, c.created_at, e.invoice_number
            FROM extracted_fields e JOIN claims c ON c.id = e.claim_id
            WHERE e.claim_id <> %s AND c.tenant_id = %s AND e.invoice_number IS NOT NULL
              AND regexp_replace(upper(e.invoice_number), '[^A-Z0-9]', '', 'g') = ANY(%s)
            """, (claim["id"], tenant, wanted)).fetchall()
        matches += [{"type": "same_invoice_number", **r,
                     "detail": f"Invoice {r['invoice_number']} was already used in claim {r['claim_number']}"} for r in rows]

    rows = conn.execute(
        """
        SELECT DISTINCT ON (c.id) c.claim_number, c.status, c.created_at, d.file_name
        FROM claim_documents d JOIN claim_documents mine ON mine.sha256 = d.sha256
        JOIN claims c ON c.id = d.claim_id
        WHERE mine.claim_id = %s AND d.claim_id <> %s AND c.tenant_id = %s
        """, (claim["id"], claim["id"], tenant)).fetchall()
    matches += [{"type": "same_file", **r,
                 "detail": f"The file {r['file_name']} was already uploaded with claim {r['claim_number']}"} for r in rows]

    rows = conn.execute(
        """
        SELECT c.claim_number, c.status, c.created_at FROM claims c JOIN policies p ON p.id = c.policy_id
        WHERE c.id <> %s AND c.tenant_id = %s AND p.vehicle_reg_no = %s AND c.accident_date = %s AND c.status <> 'Rejected'
        """, (claim["id"], tenant, policy["vehicle_reg_no"], claim["accident_date"])).fetchall()
    matches += [{"type": "same_vehicle_and_date", **r,
                 "detail": f"Claim {r['claim_number']} is for the same vehicle and accident date"} for r in rows]

    reviews = latest_reviews(conn, claim["id"])
    return [{"type": m["type"], "claim_number": m["claim_number"], "status": m["status"], "detail": m["detail"],
             "earlier": m["created_at"] < claim["created_at"],
             "review_status": (reviews.get(match_key(m)) or {}).get("status")} for m in matches]


def latest_reviews(conn: psycopg.Connection, claim_id: int) -> dict[str, dict]:
    """match_key -> the newest investigation result (status, reason, by whom, when)."""
    rows = conn.execute(
        "SELECT DISTINCT ON (r.match_key) r.match_key, r.status, r.reason, r.created_at, u.full_name AS reviewed_by "
        "FROM duplicate_reviews r JOIN users u ON u.id = r.reviewed_by WHERE r.claim_id = %s "
        "ORDER BY r.match_key, r.id DESC", (claim_id,)).fetchall()
    return {r["match_key"]: r for r in rows}


def blocking_matches(conn: psycopg.Connection, claim_id: int) -> list[dict]:
    """Matches that stop a payment: not investigated yet, waiting for evidence, or confirmed as duplicates."""
    row = conn.execute("SELECT matches FROM duplicate_checks WHERE claim_id = %s", (claim_id,)).fetchone()
    reviews = latest_reviews(conn, claim_id)
    out = []
    for m in ((row or {}).get("matches") or {}).get("matches", []):
        status = (reviews.get(match_key(m)) or {}).get("status", "not_investigated")
        if status != "cleared":
            out.append({**m, "review_status": status})
    return out


def check_duplicates(conn: psycopg.Connection, claim: dict, policy: dict, invoice_numbers: list[str]) -> dict:
    matches = find_matches(conn, claim, policy, invoice_numbers)
    if claim["status"] in DECIDED:  # what was known then; a genuine claim is not marked because someone copied it later
        matches = [m for m in matches if m["earlier"]]
    earlier = earlier_claims(conn, claim, policy)
    counts = conn.execute(
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE created_at >= %(t)s - interval '365 days') AS last_year,
               count(*) FILTER (WHERE status = 'Rejected') AS rejected
        FROM claims WHERE customer_id = %(c)s AND id <> %(id)s AND created_at < %(t)s
        """, {"c": claim["customer_id"], "id": claim["id"], "t": claim["created_at"]}).fetchone()

    return {
        "is_clear": all(m["review_status"] == "cleared" for m in matches),
        "matches": matches,
        "previous_claims_total": counts["total"],
        "claims_last_12_months": counts["last_year"],
        "previous_rejected": counts["rejected"],
        "earlier_claims_checked": len(earlier),
        "flagged_claims": [{"claim_number": r["claim_number"], "status": r["status"], "flags": r["flags"]}
                           for r in earlier if r["flags"]],
    }
