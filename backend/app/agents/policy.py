"""
Policy Verification Agent: is the policy in force, and is this damage covered?

- Policy in force: plain date check (accident date inside the policy period, policy not cancelled).
- Timing: a policy entered (or with dates changed) on or after the accident date is always checked by a person.
- Version: only the wording and the endorsements valid on the LOSS DATE are used, never simply the newest ones.
- Coverage: rules over the claim text (exclusions such as wear and tear or water damage to the engine,
  liability-only policies), with the matching policy clauses found by RAG as evidence.
- RAG: hybrid search over policy_chunks (pgvector similarity + PostgreSQL full-text rank).

The verdict is made by rules, not by a language model, so it is repeatable and explainable.
If no wording was valid on the loss date (or none is loaded), the verdict is "unclear" and the claim goes to review.
"""

from __future__ import annotations

import re
from datetime import date

import psycopg

from .. import policies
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


# An endorsement bought on the policy can lift an exclusion: exclusion name -> endorsement code
LIFTED_BY = {"water damage to the engine": "ENG-PROTECT"}


def endorsements_on(conn: psycopg.Connection, policy_id: int, day: date) -> list[dict]:
    """Endorsements on this policy that were in force on `day`."""
    return conn.execute("SELECT code, effective_from, effective_to FROM policy_endorsements WHERE policy_id = %s "
                        "AND effective_from <= %s AND (effective_to IS NULL OR effective_to >= %s) ORDER BY code",
                        (policy_id, day, day)).fetchall()


def documents_on(conn: psycopg.Connection, policy_type: str, day: date, tenant_id: int | None,
                 endorsement_codes: list[str] | None = None) -> list[dict]:
    """The wording version valid on `day` for this policy type, plus the wording of the given endorsements."""
    return conn.execute(
        """
        SELECT DISTINCT ON (kind, coalesce(endorsement_code, ''), policy_type)
               id, document_name, title, kind, endorsement_code, version, effective_from, effective_to, policy_type
        FROM policy_documents
        WHERE (tenant_id IS NULL OR tenant_id = %(tenant)s)
          AND (effective_from IS NULL OR effective_from <= %(day)s) AND (effective_to IS NULL OR effective_to >= %(day)s)
          AND ((kind = 'wording' AND policy_type IN (%(type)s, 'all'))
               OR (kind = 'endorsement' AND endorsement_code = ANY(%(codes)s)))
        ORDER BY kind, coalesce(endorsement_code, ''), policy_type, tenant_id NULLS LAST, effective_from DESC NULLS LAST
        """, {"tenant": tenant_id, "day": day, "type": policy_type, "codes": endorsement_codes or []}).fetchall()


def search_clauses(conn: psycopg.Connection, query: str, documents: list[dict], limit: int = 4) -> list[dict]:
    """
    Hybrid search inside `documents`: vector similarity plus a bonus for matching words.
    Returns the exact clause text with document, version, clause number and page.
    """
    if not documents:
        return []
    by_id = {d["id"]: d for d in documents}
    vector = to_pgvector(embed([query])[0])
    rows = conn.execute(
        """
        SELECT policy_document_id, document_name, section, clause_no, page, text,
               1 - (embedding <=> %(v)s::vector) AS similarity,
               ts_rank(tsv, plainto_tsquery('english', %(q)s)) AS keyword_rank
        FROM policy_chunks
        WHERE policy_document_id = ANY(%(ids)s) AND embedding IS NOT NULL
        ORDER BY (1 - (embedding <=> %(v)s::vector)) + 0.5 * ts_rank(tsv, plainto_tsquery('english', %(q)s)) DESC
        LIMIT %(n)s
        """,
        {"v": vector, "q": query, "ids": list(by_id), "n": limit}).fetchall()
    return [{"document": r["document_name"], "title": by_id[r["policy_document_id"]]["title"],
             "version": by_id[r["policy_document_id"]]["version"], "section": r["section"], "clause": r["clause_no"],
             "page": r["page"], "text": r["text"],
             "score": round(float(r["similarity"]) + 0.5 * float(r["keyword_rank"]), 3)} for r in rows]


def check_policy(conn: psycopg.Connection, claim: dict, policy: dict, invoice_lines: list[str]) -> dict:
    """claim: accident_date, description; policy: row from policies. Returns a policy_checks row."""
    accident = claim["accident_date"]
    if not isinstance(accident, date):
        accident = date.fromisoformat(str(accident))
    active = policy["status"] != "cancelled" and policy["start_date"] <= accident <= policy["end_date"]
    result = {"policy_active": active, "covered": None, "verdict": "unclear", "exclusions": [],
              "deductible": float(policy["deductible"]), "coverage_limit": float(policy["remaining_limit"]),
              "evidence": [], "reasons": [], "wording": None, "endorsements": endorsements_on(conn, policy["id"], accident),
              "entered_after_accident": None}
    entered = policies.entered_after(policy, accident)
    if entered:  # cover bought or changed after a crash: never approved automatically (decision rule policy_timing)
        result["entered_after_accident"] = entered
        result["reasons"].append(f"The policy was issued or its dates were changed on {entered:%d/%m/%Y}, on or after the accident on "
                                 f"{accident:%d/%m/%Y}. A person must check it.")
    codes = [e["code"] for e in result["endorsements"]]
    documents = documents_on(conn, policy["policy_type"], accident, policy["tenant_id"], codes)
    wording = next((d for d in documents if d["kind"] == "wording" and d["policy_type"] == policy["policy_type"]),
                   next((d for d in documents if d["kind"] == "wording"), None))
    if wording is None:
        result["reasons"].append(f"No policy wording is on file that was valid on the loss date {accident:%d/%m/%Y}; "
                                 "coverage is unclear.")
        return result
    result["wording"] = {"document": wording["document_name"], "title": wording["title"], "version": wording["version"],
                         "effective_from": wording["effective_from"], "effective_to": wording["effective_to"]}

    def clauses(query: str, limit: int, only: list[dict] | None = None) -> list[dict]:
        return search_clauses(conn, query, only or documents, limit)

    text = f"{claim['description']} " + " ".join(invoice_lines)

    if not active:
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append(
            f"Accident on {accident:%d/%m/%Y} is outside the policy period "
            f"{policy['start_date']:%d/%m/%Y} to {policy['end_date']:%d/%m/%Y}.")
        result["evidence"] = clauses("period of insurance accident before start date or after end date "
                                     "policy lapses no cover", 2)
        return result

    if policy["policy_type"] == "third_party":
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append("Liability-only policy: damage to the insured's own vehicle is not covered.")
        result["evidence"] = clauses("liability section does not cover damage to the insured vehicle itself", 2)
        return result

    for name, pattern, query in EXCLUSIONS:
        if re.search(pattern, text, re.IGNORECASE):
            code = LIFTED_BY.get(name)
            endorsement = next((d for d in documents if d["kind"] == "endorsement" and d["endorsement_code"] == code), None)
            if endorsement:  # the customer bought this cover, and it was in force on the loss date
                result["reasons"].append(f"The exclusion for {name} does not apply: endorsement {code} was in force on the loss date.")
                result["evidence"] += clauses(query, 1, [endorsement])
                continue
            result["exclusions"].append(name)
            result["evidence"] += clauses(query, 1, [wording])
    if result["exclusions"]:
        result.update(covered=False, verdict="not_covered")
        result["reasons"].append("Possible exclusion: " + ", ".join(result["exclusions"]) + ". A reviewer must confirm.")
        return result

    result.update(covered=True, verdict="covered")
    result["reasons"].append("Accidental damage to the insured vehicle during the policy period is covered "
                             "under the own damage section, subject to the deductible and depreciation.")
    cover = clauses("what is covered loss of or damage to the insured vehicle caused by accident by external means", 1, [wording])
    related = clauses(claim["description"], 3)
    seen = {(c["document"], c["clause"]) for c in result["evidence"]}
    for clause in cover + related:
        key = (clause["document"], clause["clause"])
        if key not in seen:
            seen.add(key)
            result["evidence"].append(clause)
    return result
