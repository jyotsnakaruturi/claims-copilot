"""
Turns the recorded results into one readable report: docs/TEST_EVIDENCE.md. It only reads results, it runs nothing:

    data/generated/test_results/*.xml   from scripts/run_tests.py and, for the browser tests, from npm run test:e2e
    docs/evidence/*.json                from scripts/measure_quality.py and scripts/train_fraud_model.py

    backend\\.venv\\Scripts\\python.exe scripts\\make_evidence.py

A part that was not run is reported as "not run", never as passed.
"""

from __future__ import annotations

import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "data" / "generated" / "test_results"
EVIDENCE = ROOT / "docs" / "evidence"
OUT = ROOT / "docs" / "TEST_EVIDENCE.md"

# Requirement -> words in the names of the tests that prove it (a test may prove more than one)
AREAS = [
    ("Main claim workflows (8 scenarios, approve, reject, late documents)", "flow e2e",
     ["scenario", "auto_approved", "suspicious", "rejects_with_reason", "customer submits", "approver approves", "rejected claim"]),
    ("Tenant and customer separation, sign-in, access rights", "separation flow", ["separation", "only_own", "role_limits", "customer_only", "from_token"]),
    ("Customers and policies: only an admin adds them, safe dates, own password", "policies rules separation e2e",
     ["policies", "a_policy_runs", "policy_status", "policy_entered", "their_own_account", "only an admin adds", "correction of dates"]),
    ("Fraud score 0 to 100 for every claim", "resilience flow rules", ["fraud_service", "every_claim_gets", "documents_change", "unavailable_service", "suspicious"]),
    ("Document reading, source, confidence, corrections", "casework rules e2e",
     ["show_their_source", "uncertain_values", "invoice_fields", "registration", "indian_amounts", "invoice_number_split", "round_trip", "evidence", "many_pdfs"]),
    ("File checks, versions, double submission", "casework flow e2e", ["same_form_twice", "unsafe", "earlier_version", "upload_rules"]),
    ("Assignment, transfer, bulk move", "casework e2e", ["assign", "may_not_decide", "moves claims", "cannot_decide_escalated"]),
    ("Duplicate investigation", "casework flow resilience", ["duplicate", "blocked_claims"]),
    ("Payment recovery and replay", "resilience flow rules", ["timeout", "gateway", "replaying", "pay_twice", "paid_once", "payment_amount", "pays_the_difference"]),
    ("Policy version and endorsements on the loss date", "resilience", ["wording_valid", "version_of_that_day", "endorsement_counts"]),
    ("Document requests, disputes, reopening", "casework e2e", ["document_request", "dispute", "reopen"]),
    ("SLA, masked CSV export, audit history, reports", "casework flow separation", ["overdue", "audit", "reports"]),
    ("Background jobs: retries, lost jobs, missing checks", "resilience", ["job", "missing_checks", "waiting_for_documents"]),
]


def read_tests() -> list[dict]:
    tests = []
    for path in sorted(RESULTS.glob("*.xml")):
        for case in ET.parse(path).getroot().iter("testcase"):
            bad = next((c for c in case if c.tag in ("failure", "error")), None)
            skipped = case.find("skipped")
            tests.append({"suite": path.stem, "name": case.get("name", ""), "seconds": float(case.get("time") or 0),
                          "result": "FAILED" if bad is not None else "skipped" if skipped is not None else "passed",
                          "why": (skipped.get("message") or "") if skipped is not None else ""})
    return tests


def belongs(test: dict, suites: str, words: list[str]) -> bool:
    return test["suite"] in suites.split() and (test["suite"] in words or any(w in test["name"] for w in words))


def load(name: str) -> dict | None:
    path = EVIDENCE / f"{name}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(str(c) for c in r) + " |" for r in rows), ""]


def percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "-"


def main() -> int:
    tests = read_tests()
    if not tests:
        sys.exit("No test results found: run scripts/run_tests.py first")
    commit = subprocess.run(["git", "describe", "--always", "--dirty=, with uncommitted changes"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    ran_at = datetime.fromtimestamp(max(p.stat().st_mtime for p in RESULTS.glob("*.xml")))
    count = {r: sum(t["result"] == r for t in tests) for r in ("passed", "FAILED", "skipped")}
    out = ["# Test evidence", "",
           f"Made by `scripts/make_evidence.py` from recorded results. Last test run: {ran_at:%d %b %Y, %H:%M}; code version {commit}.", "",
           f"**{count['passed']} tests passed, {count['FAILED']} failed, {count['skipped']} skipped.** All data is synthetic.", "",
           "## Results by requirement", ""]
    rows = []
    for title, suites, words in AREAS:
        found = [t for t in tests if belongs(t, suites, words)]
        failed, ok = sum(t["result"] == "FAILED" for t in found), sum(t["result"] == "passed" for t in found)
        rows.append([title, f"{ok} of {len(found)}", "**FAIL**" if failed else "Pass" if ok else "not run"])
    out += table(["Requirement", "Tests passed", "Result"], rows)
    for t in tests:
        if t["result"] == "skipped":
            out += [f"Skipped: `{t['name']}` ({t['why']})", ""]

    out += ["## AI accuracy", "", "### Reading documents (OCR)", ""]
    if d := load("documents"):
        out += [f"{d['documents_per_kind']} invoices and {d['documents_per_kind']} accident reports per kind, with known true values "
                f"(measured {d['measured_on']}). A value below {d['flag_below']:.2f} confidence, or not found, goes to a person.", ""]
        out += table(["Kind", "Values", "Read correctly", "Not found (asks a person)", "Wrong and flagged", "Wrong, not flagged"],
                     [[k, v["values"], f"{v['correct']} ({percent(v['correct'], v['values'])})", v["not_found"], v["wrong_and_flagged"],
                       v["wrong"] - v["wrong_and_flagged"]] for k, v in d["kinds"].items()])
    else:
        out += ["not run", ""]

    out += ["### Fraud model (XGBoost)", ""]
    if f := load("fraud_model"):
        t = f["test"]
        out += [f"Model `{f['version']}`, tested on {f['split']['test']:,} synthetic claims it had not seen. These numbers show that the model learned the "
                "patterns in the synthetic data; they do not show how it would do on real claims. Details: [FRAUD_MODEL.md](FRAUD_MODEL.md).", ""]
        out += table(["Measure", "Result"], [
            ["ROC-AUC / PR-AUC", f"{t['roc_auc']:.3f} / {t['pr_auc']:.3f}"],
            ["Score 30 or more (goes to review)", f"{t['at_review_score']['recall']:.0%} of fraud found, {t['at_review_score']['precision']:.0%} of the flagged claims are fraud, "
                                                  f"{t['at_review_score']['genuine_claims_flagged']:.1%} of genuine claims flagged"],
            ["Score 60 or more (High)", f"{t['at_high_score']['recall']:.0%} of fraud found, {t['at_high_score']['precision']:.0%} of the flagged claims are fraud"],
            ["Without the document features", f"ROC-AUC {f['same_model_without_document_features']['roc_auc']:.3f}"]])
    else:
        out += ["not run", ""]

    out += ["### Policy search", ""]
    if p := load("policy"):
        out += [f"{p['questions']} questions with a known right clause and version: right clause first {p['first_place']} times, among the first four "
                f"{p['in_first_4']} times; only wording valid on the loss date was used {p['only_valid_documents']} of {p['questions']} times "
                f"(model `{p['embedding_model']}`, measured {p['measured_on']}).", ""]
        missed = [q for q in p["details"] if q["found_at"] is None]
        out += [f"- Not among the first four: \"{q['question']}\" ({q['policy']}, loss {q['loss_date']}, expected {q['expected']})" for q in missed] + [""] * bool(missed)
    else:
        out += ["not run", ""]

    out += ["### Claim summaries (fine-tuned Qwen)", ""]
    if s := load("finetune_results"):
        if note := s.pop("note", None):
            out += [note, ""]
        out += table(["Stage", "Valid JSON", "Same number of problems as the reference"],
                     [[k.replace("_", " "), (v or {}).get("valid_json", "-"), (v or {}).get("same_problem_counts", "-")] for k, v in s.items()])
    else:
        out += ["not run: save the notebook's `finetune_results.json` as `docs/evidence/finetune_results.json`", ""]

    out += ["## Speed and payment replay", ""]
    if s := load("speed"):
        out += [f"{s['parallel_users']} requests at the same time (measured {s['measured_on']}). {s.get('note', '')}", ""]
        out += table(["Page", "Requests", "Errors", "Half are faster than", "95% are faster than", "Per second"],
                     [[x["name"], x["requests"], x["errors"], f"{x['p50_ms']} ms", f"{x['p95_ms']} ms", x["per_second"]] for x in s["pages"]])
        if j := s.get("automatic_checks_seconds"):
            out += [f"All automatic checks of one claim: {j['median']} s typically, {j['longest']} s at most ({j['claims']} claims, template summaries).", ""]
        if r := s.get("payment_replay"):
            out += [f"**Payment replay:** claim {r['claim']} was paid, then the same payment was requested {r['repeated_requests']} more times, 10 at a time. "
                    f"Different receipts: {r['different_receipts']}. Payments stored: {r['payments_stored']}.", ""]
    else:
        out += ["not run", ""]

    out += ["## Every test", ""]
    out += table(["Suite", "Test", "Result", "Seconds"],
                 [[t["suite"], t["name"].removeprefix("test_").replace("_", " ").replace("|", "/")[:140], t["result"], f"{t['seconds']:.1f}"] for t in tests])
    OUT.write_text("\n".join(out), encoding="utf-8", newline="\n")
    print(f"{OUT}: {count['passed']} passed, {count['FAILED']} failed, {count['skipped']} skipped")
    return 1 if count["FAILED"] else 0


if __name__ == "__main__":
    sys.exit(main())
