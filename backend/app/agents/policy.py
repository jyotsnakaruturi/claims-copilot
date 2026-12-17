"""
Policy Verification Agent: is the policy in force, and is this damage covered?

- Policy in force: plain date check (accident date inside the policy period, policy not cancelled).
- Coverage: rules over the claim text (exclusions such as wear and tear or water damage to the engine,
  liability-only policies), with the matching policy clauses found by RAG as evidence.
- RAG: hybrid search over policy_chunks (pgvector similarity + PostgreSQL full-text rank).

The verdict is made by rules, not by a language model, so it is repeatable and explainable.
If the policy wording has not been loaded, the verdict is "unclear" and the claim goes to review.
"""

from __future__ import annotations

import re
from datetime import date

import psycopg

from ..embeddings import embed, to_pgvector

# Exclusion patterns found in the claim description or the invoice lines -> what to search for
EXCLUSIONS = [
    ("water damage to the engine",
     r"hydrostatic|water (ingress|entered|entry)|driv(?:ing|en) through (?:a |the )?(?:flood|water)|engine .*(?:flood|water)",
     "Exclusion engine damage from water entering the engine hydrostatic lock flood"),
    ("wear and tear or mechanical breakdown",
     r"wear and tear|\bworn\b|clutch (?:plate|slipping|overhaul)|brake pads?|mechanical (?:failure|breakdown)|"
     r"electrical (?:failure|breakdown)|gearbox failure",
     "Exclusion wear and tear mechanical or electrical breakdown clutch brake pads"),
    ("driving under the influence", r"\bdrunk\b|alcohol|under the influence",
     "Exclusion alcohol and drugs driver under the influence"),
    ("driver without a valid licence", r"(?:without|no|expired) (?:a )?(?:valid )?driving licen[cs]e|licen[cs]e (?:had )?expired",
     "Exclusion driver without a valid driving licence"),
    ("racing or speed testing", r"\bracing\b|speed test|\brally\b", "limitations as to use racing speed testing"),
]


def search_clauses(conn: psycopg.Connection, query: str, policy_type: str, limit: int = 4) -> list[dict]:
    """Hybrid search: vector similarity plus a bonus for matching words. Returns clauses with citations."""
    vector = to_pgvector(embed([query])[0])
    rows = conn.execute(
        """
        SELECT document_name, section, clause_no, page, text,
               1 - (embedding <=> %(v)s::vector) AS similarity,
               ts_rank(tsv, plainto_tsquery('english', %(q)s)) AS keyword_rank
        FROM policy_chunks
        WHERE policy_type IN (%(t)s, 'all') AND embedding IS NOT NULL
        ORDER BY (1 - (embedding <=> %(v)s::vector)) + 0.5 * ts_rank(tsv, plainto_tsquery('english', %(q)s)) DESC
        LIMIT %(n)s
        """,
        {"v": vector, "q": query, "t": policy_type, "n": limit}).fetchall()
    return [{"document": r["document_name"], "section": r["section"], "clause": r["clause_no"], "page": r["page"],
             "text": r["text"], "score": round(float(r["similarity"]) + 0.5 * float(r["keyword_rank"]), 3)}
            for r in rows]


def has_wording(conn: psycopg.Connection, policy_type: str) -> bool:
    return bool(conn.execute("SELECT 1 FROM policy_chunks WHERE policy_type IN (%s, 'all') LIMIT 1",
                             (policy_type,)).fetchone())


def check_policy(conn: psycopg.Connection, claim: dict, policy: dict, invoice_lines: list[str]) -> dict:
    """claim: accident_date, description; policy: row from policies. Returns a policy_checks row."""
    accident = claim["accident_date"]
    if not isinstance(accident, date):
        accident = date.fromisoformat(str(accident))
    active = policy["status"] != "cancelled" and policy["start_date"] <= accident <= policy["end_date"]
    result = {"policy_active": active, "covered": None, "verdict": "unclear", "exclusions": [],
              "deductible": float(policy["deductible"]), "coverage_limit": float(policy["remaining_limit"]),
              "evidence": [], "reasons": []}

    if not has_wording(conn, policy["policy_type"]):
        result["reasons"].append("Policy wording is not loaded (run scripts/ingest_policies.py); coverage unclear.")
        result["policy_active"] = active
        return result

    text = f"{claim['description']} " + " ".join(invoice_lines)

    if not active:
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append(
            f"Accident on {accident:%d/%m/%Y} is outside the policy period "
            f"{policy['start_date']:%d/%m/%Y} to {policy['end_date']:%d/%m/%Y}.")
        result["evidence"] = search_clauses(conn, "period of insurance accident before start date or after end date "
                                                  "policy lapses no cover", policy["policy_type"], 2)
        return result

    if policy["policy_type"] == "third_party":
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append("Liability-only policy: damage to the insured's own vehicle is not covered.")
        result["evidence"] = search_clauses(conn, "liability section does not cover damage to the insured vehicle itself",
                                            "third_party", 2)
        return result

    for name, pattern, query in EXCLUSIONS:
        if re.search(pattern, text, re.IGNORECASE):
            result["exclusions"].append(name)
            result["evidence"] += search_clauses(conn, query, policy["policy_type"], 1)
    if result["exclusions"]:
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append("Possible exclusion: " + ", ".join(result["exclusions"]) + ". A reviewer must confirm.")
        return result

    result.update(covered=True, verdict="covered")
    result["reasons"].append("Accidental damage to the insured vehicle during the policy period is covered "
                             "under the own damage section, subject to the deductible and depreciation.")
    cover = search_clauses(conn, "what is covered loss of or damage to the insured vehicle caused by accident by "
                                 "external means", policy["policy_type"], 1)
    related = search_clauses(conn, claim["description"], policy["policy_type"], 3)
    seen = set()
    for clause in cover + related:
        key = (clause["document"], clause["clause"])
        if key not in seen:
            seen.add(key)
            result["evidence"].append(clause)
    return result
