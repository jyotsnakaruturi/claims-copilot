"""
Deterministic decision engine: plain Python rules, never the language model.

A claim is auto-approved only when EVERY rule passes. If any rule fails, or any check is
unavailable (a service failed), the claim goes to human review. Nothing here rejects a claim:
only an authorised person can reject.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DecisionInput:
    claimed_amount: float
    auto_approve_limit: float
    fraud_threshold: float
    history_max_claims_per_year: int
    policy_check: dict | None          # from the Policy agent (None = unavailable)
    evidence: dict | None              # from the Document agent's evidence check
    duplicates: dict | None            # from the duplicate and history check
    fraud: dict | None                 # from the Fraud agent (None = unavailable)
    errors: dict = field(default_factory=dict)  # step -> error message


@dataclass
class Decision:
    outcome: str                       # 'auto_approved' or 'human_review'
    rule_checks: dict                  # rule -> {passed, detail}
    failed_rules: list[str]
    reason: str


def _rule(passed: bool | None, detail: str) -> dict:
    """passed: True, False, or None when the check could not run (the availability rule then fails)."""
    return {"passed": None if passed is None else bool(passed), "detail": detail}


def decide(d: DecisionInput) -> Decision:
    rules: dict[str, dict] = {}
    pc, ev, dup, fr = d.policy_check, d.evidence, d.duplicates, d.fraud

    rules["amount"] = _rule(d.claimed_amount <= d.auto_approve_limit,
                            f"Rs {d.claimed_amount:,.0f} vs auto-approve limit Rs {d.auto_approve_limit:,.0f}")
    rules["policy_valid"] = (_rule(bool(pc["policy_active"]), "Policy in force on the accident date"
                                   if pc["policy_active"] else "Accident date is outside the policy period")
                             if pc else _rule(None, "Not checked: policy check unavailable"))
    rules["coverage"] = (_rule(pc["verdict"] == "covered", f"Policy check verdict: {pc['verdict']}")
                         if pc else _rule(None, "Not checked: policy check unavailable"))
    if ev is None:
        rules["evidence"] = _rule(None, "Not checked: documents could not be checked")
    else:
        problems = ([f"missing {', '.join(ev['missing_documents'])}"] if ev["missing_documents"] else []) \
            + ([f"unreadable {', '.join(ev['unreadable'])}"] if ev["unreadable"] else []) + ev["problems"]
        rules["evidence"] = _rule(ev["passed"], "; ".join(problems) or "Required documents present and consistent")
    if dup is None:
        rules["duplicates"] = _rule(None, "Not checked: duplicate check unavailable")
        rules["history"] = _rule(None, "Not checked: duplicate check unavailable")
    else:
        rules["duplicates"] = _rule(dup["is_clear"], "; ".join(m["detail"] for m in dup["matches"])
                                    or "No matching invoice, file or claim")
        n = dup["claims_last_12_months"]
        rules["history"] = _rule(n < d.history_max_claims_per_year,
                                 f"{n} claim(s) in the last 12 months (limit {d.history_max_claims_per_year - 1})")
    rules["fraud"] = (_rule(fr["score"] < d.fraud_threshold,
                            f"Fraud score {fr['score']:.2f} ({fr['risk_level']}) vs threshold {d.fraud_threshold:.2f}")
                      if fr else _rule(None, "Not checked: fraud service unavailable"))

    unavailable = [step for step, result in (("policy check", pc), ("document check", ev),
                                              ("duplicate check", dup), ("fraud score", fr)) if result is None]
    rules["availability"] = _rule(not unavailable and not d.errors,
                                  "All checks completed" if not unavailable and not d.errors
                                  else "Unavailable: " + ", ".join(unavailable or list(d.errors)))

    failed = [name for name, r in rules.items() if r["passed"] is False]
    if all(r["passed"] is True for r in rules.values()):
        return Decision("auto_approved", rules, [], "All rules passed and the amount is within the auto-approve limit.")
    return Decision("human_review", rules, failed,
                    "Sent to human review: " + "; ".join(f"{name} ({rules[name]['detail']})" for name in failed))
