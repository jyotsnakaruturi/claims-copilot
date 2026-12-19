"""
Turns one motor claim into the numbers the fraud model uses.

The SAME function, build_features(), is used to train the model (scripts/make_fraud_dataset.py builds synthetic
claims in the shape below and calls it) and to score a real claim (fraud/collect.py reads the claim from the
database and calls it). Training and prediction therefore cannot drift apart.

Where the numbers come from:
- the claim form and the policy (amount, dates, fault, police report, witness);
- the repair invoice, the estimate and the accident report, as read by the Document agent;
- earlier claims: how many, how many had findings (uncleared or confirmed duplicate, rejected for fraud), and invoices, files or accidents seen before.

Deliberately NOT used: sex, marital status, age, name, phone, address text or pincode. They describe who the
customer is, not what happened. A value that is not known (no invoice yet, no estimate) is None, which XGBoost
handles as "missing"; nothing is invented.
"""

from __future__ import annotations

import re
from datetime import date

# name -> (label for reviewers, direction: +1 if a higher value can only raise the risk, -1 lower, 0 free)
FEATURE_INFO: dict[str, tuple[str, int]] = {
    # claim form and policy
    "days_policy_start_to_accident": ("days from policy start to accident", -1),
    "days_accident_to_claim": ("days from accident to claim", 0),
    "vehicle_age_years": ("vehicle age (years)", 0),
    "claimed_amount": ("amount claimed", 0),
    "claim_to_insured_value": ("claim as a share of the insured value", 1),
    "just_under_auto_limit": ("amount just under the automatic approval limit", 1),
    "own_fault": ("policyholder at fault", 0),
    "police_report": ("police report filed", 0),
    "witness": ("witness present", -1),
    "rural": ("rural location", 0),
    "night_accident": ("accident at night (10 pm to 5 am)", 1),
    "months_since_address_change": ("months since address change", -1),
    # history and duplicates
    "earlier_claims": ("earlier claims", 0),
    "claims_last_12_months": ("claims in the last 12 months", 1),
    "earlier_flagged_claims": ("earlier claims with duplicate or fraud findings", 1),
    "same_invoice_matches": ("invoice number already used in another claim", 1),
    "same_file_matches": ("same file uploaded with another claim", 1),
    "same_accident_matches": ("another claim for the same vehicle and date", 1),
    "garage_flagged_claims": ("claims with findings at the same garage", 1),
    # repair invoice and estimate
    "invoice_vs_claimed_gap": ("invoice total differs from the claimed amount", 1),
    "invoice_to_estimate": ("invoice total compared with the estimate", 1),
    "days_accident_to_invoice": ("days from accident to invoice", 0),
    "invoice_before_accident": ("invoice dated before the accident", 1),
    "invoice_arithmetic_gap": ("invoice amounts do not add up", 1),
    "largest_item_share": ("largest item as a share of the invoice", 1),
    # agreement between documents, form and policy
    "identity_mismatches": ("vehicle, policy or customer differs between documents", 1),
    "statement_mismatches": ("answers where the accident report disagrees with the claim form", 1),
}
FEATURES = list(FEATURE_INFO)
MONOTONE = [direction for _, direction in FEATURE_INFO.values()]
# Features that need something the customer uploaded
DOCUMENT_FEATURES = ["night_accident", "statement_mismatches", "invoice_vs_claimed_gap", "invoice_to_estimate",
                     "days_accident_to_invoice", "invoice_before_accident", "invoice_arithmetic_gap",
                     "largest_item_share", "identity_mismatches", "same_invoice_matches", "same_file_matches",
                     "garage_flagged_claims"]
YES_NO = {"just_under_auto_limit", "own_fault", "police_report", "witness", "rural", "night_accident",
          "invoice_before_accident"}
SHARES = {"claim_to_insured_value", "invoice_vs_claimed_gap", "invoice_arithmetic_gap", "largest_item_share"}


def _day(value) -> date | None:
    if value in (None, ""):
        return None
    return value if isinstance(value, date) else date.fromisoformat(str(value)[:10])


def _number(value) -> float | None:
    try:
        return None if value in (None, "") else float(value)
    except (TypeError, ValueError):
        return None


def _same_person(a: str, b: str) -> bool:
    """'K. Reddy' and 'Kiran Reddy' agree; 'Kiran Reddy' and 'Suresh Rao' do not."""
    a_words, b_words = ({w for w in re.split(r"[^a-z]+", x.lower()) if len(w) > 2} for x in (a, b))
    return not a_words or not b_words or bool(a_words & b_words)


def _reg(value: str) -> str:
    return re.sub(r"[\s-]", "", value).upper()


def build_features(*, claim: dict, policy: dict, customer: dict, documents: list[dict], history: dict,
                   duplicates: dict, auto_approve_limit: float) -> dict[str, float | None]:
    """
    claim:      accident_date, claim_date, claimed_amount, fault, police_report_filed, witness_present, accident_area
    policy:     start_date, sum_insured, vehicle_year, vehicle_reg_no, policy_number
    customer:   full_name, address_changed_at
    documents:  [{doc_type, fields, error}] as produced by the Document agent (current versions only)
    history:    earlier_claims, claims_last_12_months, earlier_flagged, garage_flagged
    duplicates: same_invoice, same_file, same_accident (number of other claims)
    """
    accident, claimed_on = _day(claim["accident_date"]), _day(claim["claim_date"])
    amount, insured = float(claim["claimed_amount"]), float(policy["sum_insured"])
    readable = {d["doc_type"]: d["fields"] for d in documents if d.get("fields") and not d.get("error")}
    invoice, estimate, report = (readable.get(t) or {} for t in ("repair_invoice", "repair_estimate", "accident_report"))
    changed = _day(customer.get("address_changed_at"))

    def flag(value, wanted=True) -> float | None:
        return None if value is None else float(value == wanted)

    f: dict[str, float | None] = {
        "days_policy_start_to_accident": (accident - _day(policy["start_date"])).days,
        "days_accident_to_claim": (claimed_on - accident).days,
        "vehicle_age_years": max(accident.year - int(policy["vehicle_year"]), 0) if policy.get("vehicle_year") else None,
        "claimed_amount": amount,
        "claim_to_insured_value": amount / insured if insured else None,
        "just_under_auto_limit": float(0.9 * auto_approve_limit <= amount <= auto_approve_limit),
        "own_fault": flag(claim.get("fault"), "Policy Holder"),
        "police_report": flag(claim.get("police_report_filed")),
        "witness": flag(claim.get("witness_present")),
        "rural": flag(claim.get("accident_area"), "Rural"),
        "months_since_address_change": max((claimed_on - changed).days, 0) / 30.4 if changed else None,
        "earlier_claims": history["earlier_claims"],
        "claims_last_12_months": history["claims_last_12_months"],
        "earlier_flagged_claims": history["earlier_flagged"],
        "garage_flagged_claims": history["garage_flagged"] if invoice else None,
        "same_invoice_matches": duplicates["same_invoice"] if invoice.get("invoice_number") else None,
        "same_file_matches": duplicates["same_file"],
        "same_accident_matches": duplicates["same_accident"],
    }

    # --- repair invoice and estimate ---
    total, subtotal, gst = (_number(invoice.get(k)) for k in ("total", "subtotal", "gst"))
    items = [x for x in (_number(i.get("amount")) for i in invoice.get("line_items") or []) if x]
    quoted, billed_on = _number(estimate.get("total")), _day(invoice.get("invoice_date"))
    f["invoice_vs_claimed_gap"] = abs(total - amount) / amount if total else None
    f["invoice_to_estimate"] = total / quoted if total and quoted else None
    f["days_accident_to_invoice"] = (billed_on - accident).days if billed_on else None
    f["invoice_before_accident"] = float(billed_on < accident) if billed_on else None
    f["invoice_arithmetic_gap"] = abs(subtotal + gst - total) / total if total and None not in (subtotal, gst) else None
    f["largest_item_share"] = max(items) / sum(items) if len(items) > 1 else None

    # --- do the documents, the form and the policy agree? ---
    checks = []
    for fields in readable.values():
        if fields.get("vehicle_reg_no"):
            checks.append(_reg(fields["vehicle_reg_no"]) != _reg(policy["vehicle_reg_no"]))
        if fields.get("policy_number"):
            checks.append(fields["policy_number"] != policy["policy_number"])
        if fields.get("customer_name") and customer.get("full_name"):
            checks.append(not _same_person(fields["customer_name"], customer["full_name"]))
    f["identity_mismatches"] = float(sum(checks)) if checks else None

    hour = re.match(r"(\d{1,2}):", str(report.get("accident_time") or ""))
    f["night_accident"] = float(not 5 <= int(hour.group(1)) < 22) if hour else None
    pairs = [(_day(report.get("accident_date")), accident), (report.get("fault"), claim.get("fault")),
             (report.get("police_report_filed"), claim.get("police_report_filed")),
             (report.get("witness_present"), claim.get("witness_present"))]
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    f["statement_mismatches"] = float(sum(a != b for a, b in pairs)) if pairs else None
    return {name: None if f[name] is None else round(float(f[name]), 6) for name in FEATURES}


def missing_inputs(features: dict) -> list[str]:
    """Important information this score could not use. Not empty = the fraud check is incomplete."""
    return [label for label, name in (("repair invoice", "invoice_vs_claimed_gap"),
                                      ("accident report", "statement_mismatches")) if features[name] is None]


def readable_value(name: str, value: float | None) -> str:
    """A feature value the way a reviewer reads it."""
    if value is None:
        return "not known"
    if name in YES_NO:
        return "Yes" if value else "No"
    if name in SHARES:
        return f"{value:.1%}"
    if name == "claimed_amount":
        return f"Rs {value:,.0f}"
    if name == "invoice_to_estimate":
        return f"{value:.0%} of the estimate"
    return f"{value:.0f}"
