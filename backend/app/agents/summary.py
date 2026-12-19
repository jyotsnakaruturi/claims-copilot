"""
Claims Intelligence Agent: writes a structured summary of the claim for the reviewer.

Model order (SUMMARY_PROVIDERS): the fine-tuned Qwen2.5-1.5B on llama.cpp, then Gemini, then a
template written by code. The summary only describes the evidence: it never recommends approving,
rejecting or paying (the decision engine and people decide).
"""

from __future__ import annotations

import json

from ..config import settings
from ..llm_client import LLMUnavailable, chat, parse_json

SUMMARY_KEYS = {"summary": str, "key_facts": list, "missing_information": list, "discrepancies": list,
                "reviewer_notes": list}

SYSTEM_PROMPT = (
    "You are a motor insurance claims assistant. You write a short, factual summary of a claim for a human "
    "reviewer, using ONLY the facts given. Never invent facts. Never recommend approving, rejecting or paying the "
    "claim. Reply with one JSON object with exactly these keys: "
    '"summary" (2-3 sentences), "key_facts" (list of short strings), "missing_information" (list), '
    '"discrepancies" (list), "reviewer_notes" (list of things the reviewer should check). Use empty lists when '
    "there is nothing to report. Amounts are in Indian rupees (Rs)."
)


def build_facts(claim: dict, policy: dict, customer_name: str, documents: list[dict], evidence: dict | None,
                policy_check: dict | None, duplicates: dict | None, fraud: dict | None) -> dict:
    """The only information the model sees (no internal IDs, no other customers)."""
    return {
        "claim": {"number": claim["claim_number"], "customer": customer_name,
                  "claimed_amount": float(claim["claimed_amount"]), "accident_date": str(claim["accident_date"]),
                  "location": claim["accident_location"], "description": claim["description"],
                  "fault": claim["fault"], "police_report_filed": claim["police_report_filed"],
                  "witness_present": claim["witness_present"]},
        "policy": {"number": policy["policy_number"], "type": policy["policy_type"],
                   "period": f"{policy['start_date']} to {policy['end_date']}",
                   "vehicle": f"{policy['vehicle_make']} {policy['vehicle_model']} {policy['vehicle_reg_no']}",
                   "deductible": float(policy["deductible"]), "remaining_limit": float(policy["remaining_limit"])},
        "documents": [{"type": d["doc_type"], **{k: v for k, v in d.get("fields", {}).items()
                                               if k in ("invoice_number", "invoice_date", "estimate_number", "total",
                                                        "vehicle_reg_no", "garage_name", "accident_date")}}
                      for d in documents if not d.get("error")],
        "unreadable_documents": [d["doc_type"] for d in documents if d.get("error")],
        "evidence_check": evidence,
        "policy_check": None if policy_check is None else {
            "policy_active": policy_check["policy_active"], "verdict": policy_check["verdict"],
            "exclusions": policy_check["exclusions"], "reasons": policy_check["reasons"],
            "clauses": [f"{c['document']} clause {c['clause']}" for c in policy_check["evidence"]]},
        "duplicate_check": None if duplicates is None else {
            "matches": [m["detail"] for m in duplicates["matches"]],
            "claims_last_12_months": duplicates["claims_last_12_months"]},
        "fraud_check": None if fraud is None else {
            "score": fraud["score"], "risk_level": fraud["risk_level"],
            "main_factors": [f"{i['label']}: {i['value']}" for i in fraud["indicators"]]},
    }


def template_summary(facts: dict) -> dict:
    """Written by code: used when no model is reachable, and as the target format for fine-tuning."""
    c, p = facts["claim"], facts["policy"]
    ev, pc, dup, fr = facts["evidence_check"], facts["policy_check"], facts["duplicate_check"], facts["fraud_check"]
    status = "in force" if pc and pc["policy_active"] else "not in force" if pc else "not checked"
    summary = (f"{c['customer']} claims Rs {c['claimed_amount']:,.0f} for an accident on {c['accident_date']} at "
               f"{c['location']}: {c['description']} The {p['type'].replace('_', ' ')} policy {p['number']} was "
               f"{status} on that date.")
    key_facts = [f"Vehicle: {p['vehicle']}", f"Fault: {c['fault']}",
                 f"Police report: {'yes' if c['police_report_filed'] else 'no'}; "
                 f"witness: {'yes' if c['witness_present'] else 'no'}",
                 f"Deductible Rs {p['deductible']:,.0f}; remaining limit Rs {p['remaining_limit']:,.0f}"]
    for d in facts["documents"]:
        if d["type"] == "repair_invoice":
            key_facts.append(f"Invoice {d.get('invoice_number')} dated {d.get('invoice_date')} for Rs "
                             f"{(d.get('total') or 0):,.2f}" + (f" from {d['garage_name']}" if d.get("garage_name") else ""))
    missing = [f"Missing document: {m.replace('_', ' ')}" for m in (ev or {}).get("missing_documents", [])]
    missing += [f"Could not read: {u.replace('_', ' ')}" for u in facts["unreadable_documents"]]
    discrepancies = list((ev or {}).get("problems", []))
    discrepancies += (dup or {}).get("matches", [])
    notes = []
    if pc and pc["verdict"] != "covered":
        notes += pc["reasons"]
    if fr and fr["risk_level"] != "Low":
        notes.append(f"Fraud risk {fr['risk_level']} ({fr['score']:.0f} of 100); main factors: {', '.join(fr['main_factors'])}")
    if dup and dup["claims_last_12_months"]:
        notes.append(f"{dup['claims_last_12_months']} other claim(s) by this customer in the last 12 months")
    if fr is None:
        notes.append("Fraud score was not available")
    return {"summary": summary, "key_facts": key_facts, "missing_information": missing,
            "discrepancies": discrepancies, "reviewer_notes": notes}


def valid_structure(text: str) -> bool:
    data = parse_json(text)
    return data is not None and all(isinstance(data.get(k), t) for k, t in SUMMARY_KEYS.items())


def _fake(messages: list[dict]) -> str:
    facts = json.loads(messages[-1]["content"].split("FACTS:", 1)[1])
    return json.dumps(template_summary(facts))


def build_messages(facts: dict) -> list[dict]:
    """The exact prompt used at run time (the fine-tuning dataset uses it too)."""
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Summarise this claim for the reviewer.\nFACTS:" + json.dumps(facts, default=str)}]


def write_summary(facts: dict) -> dict:
    """Returns {summary: {...}, model, structure_valid}."""
    messages = build_messages(facts)
    try:
        result = chat(messages, settings.summary_providers, json_mode=True, max_tokens=700, fake=_fake,
                      validate=valid_structure)
        return {"summary": parse_json(result.text), "model": f"{result.provider}:{result.model}", "structure_valid": True}
    except LLMUnavailable as e:
        if "template" not in settings.summary_providers:
            raise
        return {"summary": {**template_summary(facts), "note": f"Written by template (no model available: {e})"[:300]},
                "model": "template", "structure_valid": True}
