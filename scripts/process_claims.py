"""
Runs the claim workflow (Document > Policy + Duplicates > Fraud > Summary > Decision engine > Payment)
on every claim with status "Submitted", for example the 8 test scenarios right after seed_data.py.
If data/generated/scenarios.json exists, each result is compared with the expected result.

Run from the project root (with Docker running):
    python scripts/process_claims.py
    python scripts/process_claims.py --claim CLM-2026-000013

Scenario 7 tests "fraud service unavailable": the script switches fraud scoring off for that claim only.
Summaries use the template (no LLM cost) unless you pass --use-llm.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))


def main():
    parser = argparse.ArgumentParser(description="Process submitted claims through the agent workflow.")
    parser.add_argument("--claim", action="append", help="claim number to process (repeatable); default: all Submitted")
    parser.add_argument("--use-llm", action="store_true", help="write summaries with the LLM (SUMMARY_PROVIDERS)")
    args = parser.parse_args()

    if not args.use_llm:
        os.environ["SUMMARY_PROVIDERS"] = "template"
    from app.config import reload_settings, settings
    from app.db import connect
    from app.workflow import run_claim_workflow
    reload_settings()
    logging.basicConfig(level=logging.WARNING)

    scenarios_file = PROJECT_ROOT / "data" / "generated" / "scenarios.json"
    scenarios = {}
    if scenarios_file.exists():
        scenarios = {s["claim_number"]: s for s in json.loads(scenarios_file.read_text(encoding="utf-8"))["scenarios"]}

    with connect() as conn:
        if args.claim:
            rows = conn.execute("SELECT id, claim_number FROM claims WHERE claim_number = ANY(%s) ORDER BY id",
                                (args.claim,)).fetchall()
        else:
            rows = conn.execute("SELECT id, claim_number FROM claims WHERE status = 'Submitted' ORDER BY id").fetchall()
    if not rows:
        sys.exit("No claims to process (none with status 'Submitted').")

    fraud_default = os.getenv("FRAUD_SERVICE_ENABLED", "true")
    matched = checked = 0
    print(f"Processing {len(rows)} claim(s). The first one also loads the models, so it is slower.\n")
    for row in rows:
        scenario = scenarios.get(row["claim_number"])
        fraud_off = bool(scenario and scenario["scenario"] == 7)
        os.environ["FRAUD_SERVICE_ENABLED"] = "false" if fraud_off else fraud_default
        reload_settings()
        started = time.time()
        result = run_claim_workflow(row["id"])
        with connect() as conn:
            final = conn.execute("SELECT c.status, u.full_name AS assigned, (SELECT sum(amount) FROM payments WHERE claim_id = c.id "
                                 "AND status = 'completed') AS paid, f.score, f.risk_level FROM claims c LEFT JOIN users u ON u.id = c.assigned_to "
                                 "LEFT JOIN fraud_scores f ON f.claim_id = c.id WHERE c.id = %s", (row["id"],)).fetchone()
        decision = result.get("decision") or {}
        failed = decision.get("failed_rules") or []
        line = (f"{row['claim_number']}  {time.time() - started:5.1f}s  {final['status']:<18}"
                + (f" fraud {final['score']:3.0f} {final['risk_level']:<6}" if final["score"] is not None else " fraud   - not scored")
                + (f" paid Rs {final['paid']:,.2f}" if final["paid"] else "")
                + (f" -> {final['assigned']}" if final["assigned"] else "")
                + (f"  failed: {', '.join(failed)}" if failed else "")
                + ("  [fraud service switched off]" if fraud_off else ""))
        if scenario:
            exp = scenario["expected"]
            want_status = exp.get("status_after_workflow") or exp.get("final_status")
            ok = final["status"] == want_status and (exp.get("decision") is None or sorted(failed) == sorted(exp["failing_rules"]))
            checked += 1
            matched += ok
            line = f"S{scenario['scenario']} {'OK  ' if ok else 'DIFF'} " + line
            if not ok:
                line += f"\n        expected {want_status}, failing {exp['failing_rules']}"
                if "evidence" in failed and not settings.tesseract_cmd:
                    line += " (no Tesseract OCR here? scanned documents need it)"
        print(line)
    os.environ["FRAUD_SERVICE_ENABLED"] = fraud_default
    if checked:
        print(f"\n{matched}/{checked} scenarios as expected.")
    if not args.claim:  # the past claims of the demo data were loaded as finished; the API would do this within minutes too
        from app import missing_checks
        reload_settings()
        added = sum(missing_checks.complete(claim_id) for claim_id in missing_checks.find(1000))
        if added:
            print(f"Policy check, duplicate check and summary added to {added} earlier claim(s).")


if __name__ == "__main__":
    main()
