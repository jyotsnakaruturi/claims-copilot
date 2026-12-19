"""Reads one claim from the database in the shape build_features() needs (the model was trained on the same shape)."""

from __future__ import annotations

from datetime import timedelta

import psycopg

from .. import clock
from ..agents import duplicates
from ..config import settings
from .features import build_features


def current_documents(conn: psycopg.Connection, claim_id: int) -> list[dict]:
    """Extracted fields of the current document versions (earlier versions are kept but not used)."""
    return conn.execute(
        "SELECT d.id, d.doc_type, e.fields FROM claim_documents d JOIN extracted_fields e ON e.document_id = d.id "
        "WHERE d.claim_id = %s AND d.superseded_by IS NULL ORDER BY d.id", (claim_id,)).fetchall()


def claim_features(conn: psycopg.Connection, claim: dict) -> dict[str, float | None]:
    policy = conn.execute("SELECT * FROM policies WHERE id = %s", (claim["policy_id"],)).fetchone()
    customer = conn.execute("SELECT full_name, address_changed_at FROM users WHERE id = %s", (claim["customer_id"],)).fetchone()
    documents = current_documents(conn, claim["id"])
    invoices = [d["fields"] for d in documents if d["doc_type"] == "repair_invoice"]
    garage = next((f["garage_name"] for f in invoices if f.get("garage_name")), None)

    # Only what was known before this claim counts, so a genuine claim is not marked because someone copied it later
    matches = [m for m in duplicates.find_matches(conn, claim, policy, [f["invoice_number"] for f in invoices if f.get("invoice_number")])
               if m["earlier"] and m["review_status"] != "cleared"]
    earlier = duplicates.earlier_claims(conn, claim, policy)
    year_ago = claim["created_at"] - timedelta(days=365)

    def matching(kind: str) -> int:
        return sum(m["type"] == kind for m in matches)

    return build_features(
        claim={**claim, "claim_date": clock.local_date(claim["created_at"])}, policy=policy, customer=customer,
        documents=documents,
        history={"earlier_claims": len(earlier), "claims_last_12_months": sum(r["created_at"] >= year_ago for r in earlier),
                 "earlier_flagged": sum(bool(r["findings"]) for r in earlier),
                 "garage_flagged": duplicates.flagged_at_garage(conn, claim, garage)},
        duplicates={"same_invoice": matching("same_invoice_number"), "same_file": matching("same_file"),
                    "same_accident": matching("same_vehicle_and_date")},
        auto_approve_limit=settings.auto_approve_limit)
