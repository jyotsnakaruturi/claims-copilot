"""
Builds the fine-tuning dataset for the summary model (Qwen2.5-1.5B-Instruct, QLoRA in Colab).

Each example is exactly what the Summary agent sends at run time (agents/summary.build_messages) plus the
answer we want. Claims are synthetic and varied: missing or unreadable documents, wrong totals, lapsed
policies, exclusions, duplicate invoices, high fraud risk, services down. Evidence problems come from the
real Document agent code, and the other reasons use the same wording as the agents.

Targets:
- default: the built-in template summary (free, always correct, teaches the JSON format and facts-only style)
- --teacher gemini --teacher-share 0.3: about 30% of targets are written by Gemini from the same facts
  (more natural wording) and kept only if they have the right JSON structure. Costs a little:
  roughly 1,500 tokens per example with a Flash-Lite model.

    python scripts/make_summary_dataset.py                    # 1,200 examples, no API calls
    python scripts/make_summary_dataset.py --count 2000 --teacher gemini --teacher-share 0.3

Writes data/generated/summary_dataset/{train,val}.jsonl in chat format: {"messages": [system, user, assistant]}.
Upload both files to the Colab notebook (notebooks/qlora_summary_finetune.ipynb).
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

from app.agents import document  # noqa: E402
from app.agents.summary import build_messages, parse_json, template_summary, valid_structure  # noqa: E402
from app.fraud.model import risk_level  # noqa: E402
from seed_data import DAMAGE, GARAGES, LOCATIONS, make_bill  # noqa: E402

OUT_DIR = PROJECT_ROOT / "data" / "generated" / "summary_dataset"

FIRST = ["Aarav", "Vivaan", "Aditya", "Sai", "Krishna", "Ishaan", "Rohan", "Kiran", "Ananya", "Diya", "Saanvi",
         "Lakshmi", "Kavya", "Meenakshi", "Farhan", "Imran", "Joseph", "Mary", "Harpreet", "Gurpreet", "Neha",
         "Pooja", "Suresh", "Ramesh", "Venkatesh", "Divya", "Sneha", "Rahul", "Arjun", "Nikhil"]
LAST = ["Reddy", "Rao", "Sharma", "Iyer", "Nair", "Menon", "Gupta", "Patel", "Singh", "Khan", "Das", "Pillai",
        "Kulkarni", "Joshi", "Naidu", "Fernandes", "Chowdary", "Mehta", "Bose", "Varma"]
VEHICLES = [("Maruti Suzuki", "Swift VXi"), ("Maruti Suzuki", "Baleno Zeta"), ("Hyundai", "i20 Asta"),
            ("Hyundai", "Creta SX"), ("Hyundai", "Venue SX"), ("Tata", "Nexon XZ+"), ("Tata", "Punch Creative"),
            ("Kia", "Sonet HTX"), ("Honda", "City V"), ("Mahindra", "XUV300 W8"), ("Toyota", "Glanza G"),
            ("Kia", "Seltos HTK")]
STATE_CODES = {"Hyderabad": "TS", "Bengaluru": "KA", "Vijayawada": "AP", "Chennai": "TN", "Pune": "MH"}
FRAUD_FACTORS = [  # labels and value format as in app/fraud/features.py
    ("days from policy start to accident", ["4", "11", "58", "210"]),
    ("claim as a share of the insured value", ["2.1%", "8.4%", "19.7%", "41.0%"]),
    ("witness present", ["No", "Yes"]),
    ("accident at night (10 pm to 5 am)", ["No", "Yes"]),
    ("claims in the last 12 months", ["0", "1", "2", "4"]),
    ("earlier claims with duplicate or fraud findings", ["0", "1", "2"]),
    ("invoice number already used in another claim", ["0", "1"]),
    ("invoice total compared with the estimate", ["97% of the estimate", "104% of the estimate", "138% of the estimate"]),
    ("invoice total differs from the claimed amount", ["0.0%", "6.5%", "22.4%"]),
    ("vehicle, policy or customer differs between documents", ["0", "1"]),
]
SPECIAL_DESCRIPTIONS = [
    ("water damage to the engine", "Car stalled while driving through a flooded underpass; water entered the engine."),
    ("wear and tear or mechanical breakdown", "Clutch plate worn out and clutch slipping on the highway."),
    ("driver without a valid licence", "Hit a divider at night; the driver's licence had expired last month."),
]


def reg_no(rng: random.Random, city: str) -> str:
    return f"{STATE_CODES[city]}{rng.randint(1, 15):02d}{rng.choice('ABCDEFGHJKMNPRSTUVWXYZ')}" \
           f"{rng.choice('ABCDEFGHJKMNPRSTUVWXYZ')}{rng.randint(1000, 9999)}"


def make_facts(rng: random.Random, i: int, today: date) -> dict:
    city = rng.choice(list(GARAGES))
    garage = GARAGES[city]
    make, model = rng.choice(VEHICLES)
    reg = reg_no(rng, city)
    policy_type = rng.choices(["comprehensive", "own_damage", "third_party"], [0.75, 0.2, 0.05])[0]
    start = today - timedelta(days=rng.randint(3, 360))
    end = start + timedelta(days=364)
    lapsed = rng.random() < 0.07
    accident = (end + timedelta(days=rng.randint(1, 40))) if lapsed else min(today, start + timedelta(days=rng.randint(1, 300)))
    accident = min(accident, today)
    if lapsed:  # an accident after the policy ended: move the period back
        end = accident - timedelta(days=rng.randint(1, 40))
        start = end - timedelta(days=364)
    damage_key = rng.choice(list(DAMAGE))
    description = DAMAGE[damage_key]["description"]
    exclusion = None
    if rng.random() < 0.06:
        exclusion, description = rng.choice(SPECIAL_DESCRIPTIONS)
    amount = float(rng.choice([rng.randint(30, 200) * 100, rng.randint(200, 1500) * 100]))
    deductible = float(rng.choice([1000, 2000, 2500]))
    remaining = float(rng.randint(30, 120) * 10000)
    policy_number = f"MOT-{start.year}-{rng.randint(1, 999999):06d}"
    claim_number = f"CLM-{today.year}-{rng.randint(1, 999999):06d}"
    customer = f"{rng.choice(FIRST)} {rng.choice(LAST)}"

    # --- documents (built like the Document agent's output) ---
    invoice_date = accident + timedelta(days=rng.randint(1, 6))
    invoice_total = amount
    inv = {"invoice_number": f"{garage['prefix']}/{today.year}-{(today.year + 1) % 100:02d}/{rng.randint(100, 9999):04d}",
           "invoice_date": invoice_date.isoformat(), "vehicle_reg_no": reg, "policy_number": policy_number,
           "total": invoice_total, "garage_name": garage["name"]}
    problem = rng.choices(["none", "total", "vehicle", "date", "missing_invoice", "missing_report", "unreadable"],
                          [0.62, 0.08, 0.05, 0.05, 0.08, 0.06, 0.06])[0]
    if problem == "total":
        inv["total"] = round(amount * rng.uniform(1.06, 1.4), -1)
    elif problem == "vehicle":
        inv["vehicle_reg_no"] = reg_no(rng, city)
    elif problem == "date":
        inv["invoice_date"] = (accident - timedelta(days=rng.randint(2, 20))).isoformat()
    docs = []
    if problem != "missing_invoice":
        docs.append({"doc_type": "repair_invoice", "fields": inv, "missing_fields": [],
                     "error": "Scanned document could not be read (OCR unavailable)" if problem == "unreadable" else None})
    if rng.random() < 0.5:
        docs.append({"doc_type": "repair_estimate", "missing_fields": [], "error": None,
                     "fields": {"estimate_number": f"{garage['prefix']}/EST/{rng.randint(1000, 9999)}",
                                "total": round(amount * rng.uniform(1.0, 1.08), -1), "vehicle_reg_no": reg}})
    if problem != "missing_report":
        docs.append({"doc_type": "accident_report", "missing_fields": [], "error": None,
                     "fields": {"accident_date": accident.isoformat(), "vehicle_reg_no": reg, "policy_number": policy_number}})
    readable = [d for d in docs if not d["error"]]
    evidence = document.check_evidence({"accident_date": accident, "claimed_amount": amount},
                                       {"vehicle_reg_no": reg, "policy_number": policy_number}, readable, today=today)
    evidence["unreadable"] = [d["doc_type"] for d in docs if d["error"]]
    if evidence["unreadable"]:
        evidence["passed"] = False

    # --- policy check (same wording as the Policy agent) ---
    policy_check = None
    if rng.random() > 0.03:
        reasons, exclusions = [], []
        active = not lapsed
        if not active:
            reasons.append(f"Accident on {accident:%d/%m/%Y} is outside the policy period {start:%d/%m/%Y} to {end:%d/%m/%Y}.")
            verdict = "not_covered"
        elif policy_type == "third_party":
            reasons.append("Liability-only policy: damage to the insured's own vehicle is not covered.")
            verdict = "not_covered"
        elif exclusion:
            exclusions = [exclusion]
            reasons.append(f"Possible exclusion: {exclusion}. A reviewer must confirm.")
            verdict = "not_covered"
        else:
            reasons.append("Accidental damage to the insured vehicle during the policy period is covered "
                           "under the own damage section, subject to the deductible and depreciation.")
            verdict = "covered"
        doc_name = {"comprehensive": "package_policy.pdf", "own_damage": "standalone_own_damage_policy.pdf",
                    "third_party": "liability_only_policy.pdf"}[policy_type]
        clauses = rng.sample(["1.1", "1.2", "1.3", "1.4", "1.6", "1.7", "C.2", "C.3", "A.1"], 3)
        policy_check = {"policy_active": active, "verdict": verdict, "exclusions": exclusions, "reasons": reasons,
                        "evidence": [{"document": doc_name, "clause": c} for c in clauses]}

    # --- duplicates and history ---
    duplicates = None
    if rng.random() > 0.03:
        matches = []
        if rng.random() < 0.07:
            matches.append({"detail": f"Invoice {inv['invoice_number']} was already used in claim "
                                      f"CLM-{today.year}-{rng.randint(1, 999999):06d}"})
        if rng.random() < 0.03:
            matches.append({"detail": f"Claim CLM-{today.year}-{rng.randint(1, 999999):06d} is for the same vehicle "
                                      "and accident date"})
        duplicates = {"matches": matches, "claims_last_12_months": rng.choices([0, 1, 2, 3, 4], [0.55, 0.25, 0.1, 0.06, 0.04])[0]}

    # --- fraud ---
    fraud = None
    if rng.random() > 0.05:
        score = round(100 * (rng.betavariate(1.2, 6) if rng.random() < 0.8 else rng.uniform(0.3, 0.97)), 1)
        level = risk_level(score)
        factors = rng.sample(FRAUD_FACTORS, 3)
        fraud = {"score": score, "risk_level": level,
                 "indicators": [{"label": label, "value": rng.choice(values)} for label, values in factors]}

    from app.agents.summary import build_facts
    claim = {"claim_number": claim_number, "claimed_amount": amount, "accident_date": accident,
             "accident_location": rng.choice(LOCATIONS[city]), "description": description,
             "fault": rng.choice(["Third Party", "Third Party", "Policy Holder"]),
             "police_report_filed": rng.random() < 0.4, "witness_present": rng.random() < 0.5}
    policy = {"policy_number": policy_number, "policy_type": policy_type, "start_date": start, "end_date": end,
              "vehicle_make": make, "vehicle_model": model, "vehicle_reg_no": reg, "deductible": deductible,
              "remaining_limit": remaining}
    return build_facts(claim, policy, customer, docs, evidence, policy_check, duplicates, fraud)


def main():
    parser = argparse.ArgumentParser(description="Build the summary fine-tuning dataset (chat JSONL).")
    parser.add_argument("--count", type=int, default=1200)
    parser.add_argument("--val-share", type=float, default=0.1)
    parser.add_argument("--teacher", choices=["gemini", "groq"], help="write some targets with this LLM (costs a little)")
    parser.add_argument("--teacher-share", type=float, default=0.3)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    today = date(2026, 12, 1)
    chat = None
    if args.teacher:
        from app.llm_client import LLMUnavailable, chat  # noqa: F811

    examples, teacher_used = [], 0
    for i in range(args.count):
        facts = make_facts(rng, i, today)
        messages = build_messages(facts)
        target = json.dumps(template_summary(facts), ensure_ascii=False)
        if chat and rng.random() < args.teacher_share:
            try:
                result = chat(messages, [args.teacher], json_mode=True, max_tokens=700, validate=valid_structure)
                target = json.dumps(parse_json(result.text), ensure_ascii=False)
                teacher_used += 1
            except LLMUnavailable as e:
                print(f"Teacher failed on example {i} (template used): {str(e)[:120]}")
        examples.append({"messages": [*messages, {"role": "assistant", "content": target}]})

    rng.shuffle(examples)
    n_val = max(1, int(len(examples) * args.val_share))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, rows in (("val", examples[:n_val]), ("train", examples[n_val:])):
        with open(OUT_DIR / f"{name}.jsonl", "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"Wrote {len(examples) - n_val} training and {n_val} validation examples to {OUT_DIR}"
          + (f" ({teacher_used} targets written by {args.teacher})" if args.teacher else " (template targets, no API calls)"))


if __name__ == "__main__":
    main()
