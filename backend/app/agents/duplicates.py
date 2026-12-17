"""
Duplicate and history check (plain SQL, no model).

Duplicates: the same invoice number, the same file (SHA-256) or the same vehicle and accident date
in any other claim. History: how many claims this customer made in the 12 months before this one.
"""

from __future__ import annotations

import re

import psycopg


def _norm_invoice(number: str | None) -> str | None:
    return re.sub(r"[^A-Z0-9]", "", number.upper()) if number else None


def check_duplicates(conn: psycopg.Connection, claim: dict, policy: dict, invoice_numbers: list[str]) -> dict:
    matches: list[dict] = []

    wanted = [n for n in {_norm_invoice(x) for x in invoice_numbers} if n]
    if wanted:
        rows = conn.execute(
            """
            SELECT DISTINCT c.claim_number, c.status, e.invoice_number
            FROM extracted_fields e JOIN claims c ON c.id = e.claim_id
            WHERE e.claim_id <> %s AND e.invoice_number IS NOT NULL
              AND regexp_replace(upper(e.invoice_number), '[^A-Z0-9]', '', 'g') = ANY(%s)
            """, (claim["id"], wanted)).fetchall()
        matches += [{"type": "same_invoice_number", "claim_number": r["claim_number"], "status": r["status"],
                     "detail": f"Invoice {r['invoice_number']} was already used in claim {r['claim_number']}"} for r in rows]

    rows = conn.execute(
        """
        SELECT DISTINCT c.claim_number, c.status, d.file_name
        FROM claim_documents d JOIN claim_documents mine ON mine.sha256 = d.sha256
        JOIN claims c ON c.id = d.claim_id
        WHERE mine.claim_id = %s AND d.claim_id <> %s
        """, (claim["id"], claim["id"])).fetchall()
    matches += [{"type": "same_file", "claim_number": r["claim_number"], "status": r["status"],
                 "detail": f"The file {r['file_name']} was already uploaded with claim {r['claim_number']}"} for r in rows]

    rows = conn.execute(
        """
        SELECT c.claim_number, c.status FROM claims c JOIN policies p ON p.id = c.policy_id
        WHERE c.id <> %s AND p.vehicle_reg_no = %s AND c.accident_date = %s AND c.status <> 'Rejected'
        """, (claim["id"], policy["vehicle_reg_no"], claim["accident_date"])).fetchall()
    matches += [{"type": "same_vehicle_and_date", "claim_number": r["claim_number"], "status": r["status"],
                 "detail": f"Claim {r['claim_number']} is for the same vehicle and accident date"} for r in rows]

    counts = conn.execute(
        """
        SELECT count(*) AS total,
               count(*) FILTER (WHERE created_at >= %(t)s - interval '365 days') AS last_year,
               count(*) FILTER (WHERE status = 'Rejected') AS rejected
        FROM claims WHERE customer_id = %(c)s AND id <> %(id)s AND created_at < %(t)s
        """, {"c": claim["customer_id"], "id": claim["id"], "t": claim["created_at"]}).fetchone()

    return {
        "is_clear": not matches,
        "matches": matches,
        "previous_claims_total": counts["total"],
        "claims_last_12_months": counts["last_year"],
        "previous_rejected": counts["rejected"],
    }
