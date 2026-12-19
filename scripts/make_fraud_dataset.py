"""
Synthetic motor insurance claims for training the fraud model (no real customer data, no API calls).

Why not the public dataset: the Kaggle "Vehicle Claim Fraud Detection" file (US claims, 1994-1996) has no rupee
amounts, no invoices, no document checks and no invoice or file matching. A model trained on it cannot see
anything our customers upload (docs/FRAUD_MODEL.md).

How a claim is made: a policy, a claim form, the fields the Document agent would read from the invoice, the
estimate and the accident report, and the claim history. Then app.fraud.features.build_features() turns it into
features: the same function that scores real claims.

About 12% are fraudulent, in five patterns that claims teams describe: staged accident soon after the policy
starts, altered or inflated invoice, the same bill or accident claimed twice, papers of another vehicle, and
repeat claimants using the same garage. To keep it realistic the two classes overlap: about 1 in 8 fraudulent
claims shows no sign at all, and genuine claims also have typing mistakes, missing estimates, unreadable invoices,
late invoices, accidents in the first weeks and amounts near the approval limit.

    python scripts/make_fraud_dataset.py                 # 12,000 claims -> data/fraud/motor_claims_synthetic.csv
"""

from __future__ import annotations

import argparse
import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app.fraud.features import FEATURES, build_features  # noqa: E402

OUT = PROJECT_ROOT / "data" / "fraud" / "motor_claims_synthetic.csv"
AUTO_LIMIT = 20_000.0
PATTERNS = {"staged": 0.30, "invoice": 0.28, "duplicate": 0.17, "papers": 0.13, "repeat": 0.12}
NAMES = ["Kiran Reddy", "Priya Sharma", "Ravi Kumar", "Anjali Nair", "Suresh Rao", "Meera Iyer", "Imran Khan",
         "Divya Menon", "Arjun Das", "Neha Gupta", "Harpreet Singh", "Joseph Fernandes"]


def reg(rng: random.Random) -> str:
    letters = "ABCDEFGHJKMNPRSTUVWXYZ"
    return (rng.choice(["TS", "AP", "KA", "TN", "MH"]) + f"{rng.randint(1, 39):02d}" + rng.choice(letters)
            + rng.choice(letters) + f"{rng.randint(1000, 9999)}")


def poisson(rng: random.Random, mean: float) -> int:
    n, t = 0, rng.expovariate(1.0)
    while t < mean:
        n, t = n + 1, t + rng.expovariate(1.0)
    return n


def make_claim(rng: random.Random, fraud: bool) -> tuple[dict, str]:
    """Returns the arguments of build_features() and the fraud pattern ('' for a genuine claim)."""
    def yes(p: float) -> bool:
        return rng.random() < p

    pattern = rng.choices(list(PATTERNS), list(PATTERNS.values()))[0] if fraud else ""
    signs = pattern if not yes(0.12) else "hidden"  # some fraud shows no sign at all

    # --- policy, accident and claim form (the same for everybody to begin with) ---
    start = date(2026, 1, 1) + timedelta(days=rng.randint(0, 364))
    since_start = rng.randint(0, 364)
    insured = round(rng.lognormvariate(13.45, 0.45), -4)            # most cars Rs 3 lakh to 15 lakh
    vehicle_age = min(int(rng.expovariate(1 / 4.5)), 16)
    amount = float(round(min(max(rng.lognormvariate(9.95, 0.85), 2500), insured * 0.75), -1))
    near_limit = yes(0.05)
    own_fault, rural, night, witness = yes(0.45), yes(0.22), yes(0.10), yes(0.58)
    moved = rng.randint(10, 2200) if yes(0.30) else None
    earlier = poisson(rng, 0.8)
    recent = sum(yes(0.45) for _ in range(earlier))
    flagged = sum(yes(0.05) for _ in range(earlier))
    garage_flagged = poisson(rng, 0.12)
    same = {"same_invoice": int(yes(0.004)), "same_file": int(yes(0.004)), "same_accident": int(yes(0.006))}

    if signs == "staged":
        since_start = int(rng.expovariate(1 / 14))
        near_limit = yes(0.45)
        own_fault, rural, night, witness = yes(0.72), yes(0.42), yes(0.45), yes(0.12)
        moved = rng.randint(5, 200) if yes(0.45) else moved
    elif signs == "duplicate":
        kind = rng.choices(["same_invoice", "same_file", "same_accident"], [0.6, 0.25, 0.15])[0]
        same[kind] = 1 + int(yes(0.1))
        if kind == "same_file":
            same["same_invoice"] = int(yes(0.7))
        garage_flagged += int(yes(0.3))
    elif signs == "repeat":
        earlier += rng.randint(2, 5)
        recent = min(recent + rng.randint(1, 4), earlier)
        flagged += rng.choices([0, 1, 2, 3], [0.15, 0.45, 0.28, 0.12])[0]
        garage_flagged += rng.choices([0, 1, 2, 4], [0.25, 0.35, 0.25, 0.15])[0]
        witness = yes(0.3)
    if near_limit:
        amount = float(round(rng.uniform(0.9, 1.0) * AUTO_LIMIT, -1))
    police = yes(0.08 if signs == "staged" else 0.15 if amount < 20_000 else 0.4 if amount < 75_000 else 0.7)
    accident = start + timedelta(days=min(since_start, 364))
    invoice_day = accident + timedelta(days=1 + int(rng.expovariate(1 / 5)))
    claim_day = max(accident + timedelta(days=int(rng.expovariate(1 / 4))), invoice_day - timedelta(days=rng.randint(0, 1)))

    vehicle, customer = reg(rng), rng.choice(NAMES)
    number = f"MOT-{start.year}-{rng.randint(1, 999999):06d}"
    header = {"vehicle_reg_no": vehicle, "policy_number": number, "customer_name": customer}

    # --- repair invoice and estimate, as the Document agent reads them ---
    weights = [rng.uniform(0.4, 3) for _ in range(rng.randint(2, 8))]
    if signs == "invoice" and yes(0.45):
        weights[0] = sum(weights) * rng.uniform(1.2, 3)              # one inflated part dominates the bill
    total = amount if yes(0.95) else round(amount * rng.uniform(0.93, 1.08), 2)
    subtotal = round(total / 1.18, 2)
    gst = round(total - subtotal, 2)
    quoted = round(total * rng.uniform(0.98, 1.10), -1) if yes(0.9) else round(total * rng.uniform(0.75, 0.98), -1)
    if signs == "invoice":
        kinds = rng.sample(["raised", "sums", "estimate", "date"], rng.choices([1, 2, 3], [0.45, 0.4, 0.15])[0])
        if "raised" in kinds:
            total = round(amount * rng.choice([rng.uniform(0.45, 0.9), rng.uniform(1.1, 1.6)]), 2)
        if "sums" in kinds:
            subtotal = round(subtotal * rng.uniform(0.6, 0.93), 2)   # the total was changed, the lines were not
        if "estimate" in kinds:
            quoted = round(total / rng.uniform(1.25, 2.2), -1)
        if "date" in kinds:
            invoice_day = accident - timedelta(days=rng.randint(1, 25))
    elif yes(0.012):
        subtotal = round(subtotal * rng.uniform(0.9, 1.1), 2)        # an honest billing mistake or a misread digit
    elif yes(0.008):
        invoice_day = accident - timedelta(days=rng.randint(1, 4))   # a wrong date typed by the garage
    invoice = {**header, "invoice_date": invoice_day.isoformat(), "invoice_number": f"INV/{rng.randint(1000, 99999)}",
               "line_items": [{"amount": round(subtotal * w / sum(weights), 2)} for w in weights],
               "subtotal": subtotal, "gst": gst, "total": total}
    estimate = {**header, "total": quoted} if yes(0.62) else None

    hour = rng.choice([22, 23, 0, 1, 2, 3, 4]) if night else rng.randint(5, 21)
    report = {"vehicle_reg_no": vehicle, "policy_number": number, "accident_date": accident.isoformat(),
              "accident_time": f"{hour:02d}:{rng.randint(0, 59):02d}",
              "fault": "Policy Holder" if own_fault else "Third Party", "police_report_filed": police,
              "witness_present": witness}

    def disagree(times: int):
        for key in rng.sample(["accident_date", "fault", "police_report_filed", "witness_present"], times):
            if key == "accident_date":
                report[key] = (accident + timedelta(days=rng.choice([-9, -3, -1, 1, 2, 7]))).isoformat()
            elif key == "fault":
                report[key] = "Third Party" if own_fault else "Policy Holder"
            else:
                report[key] = not report[key]

    if signs == "papers":
        wrong = rng.sample(["vehicle_reg_no", "policy_number", "customer_name"], rng.choices([1, 2, 3], [0.5, 0.35, 0.15])[0])
        for key in wrong:
            invoice[key] = {"vehicle_reg_no": reg(rng), "policy_number": f"MOT-2025-{rng.randint(1, 999999):06d}",
                            "customer_name": rng.choice([n for n in NAMES if n.split()[1] != customer.split()[1]])}[key]
        disagree(rng.choices([0, 1, 2], [0.35, 0.4, 0.25])[0])
    elif signs in ("staged", "duplicate") and yes(0.35):
        disagree(rng.choice([1, 2]))
    elif yes(0.08):
        disagree(1)                                                  # people tick the wrong box
    if signs != "papers" and yes(0.012):
        invoice["vehicle_reg_no"] = vehicle[:-1] + rng.choice("0123456789")  # one misread character

    # --- what has not arrived yet or could not be read ---
    documents = []
    nothing_yet = yes(0.06)                                          # scored while waiting for the documents
    if nothing_yet:
        estimate = None
        same["same_invoice"] = same["same_file"] = 0
    if not (nothing_yet or yes(0.05)):
        for key in ("subtotal", "invoice_date", "invoice_number", "customer_name"):
            if yes(0.02):
                invoice[key] = None
        documents.append({"doc_type": "repair_invoice", "fields": invoice})
    if estimate:
        documents.append({"doc_type": "repair_estimate", "fields": estimate})
    if not (nothing_yet or yes(0.04)):
        documents.append({"doc_type": "accident_report", "fields": report})

    return {
        "claim": {"accident_date": accident, "claim_date": claim_day, "claimed_amount": amount,
                  "fault": "Policy Holder" if own_fault else "Third Party", "police_report_filed": police,
                  "witness_present": witness, "accident_area": "Rural" if rural else "Urban"},
        "policy": {"start_date": start, "sum_insured": insured, "vehicle_year": accident.year - vehicle_age,
                   "vehicle_reg_no": vehicle, "policy_number": number},
        "customer": {"full_name": customer, "address_changed_at": claim_day - timedelta(days=moved) if moved else None},
        "documents": documents,
        "history": {"earlier_claims": earlier, "claims_last_12_months": recent, "earlier_flagged": flagged,
                    "garage_flagged": garage_flagged},
        "duplicates": same,
        "auto_approve_limit": AUTO_LIMIT,
    }, pattern


def generate(count: int, fraud_rate: float = 0.12, seed: int = 2026) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for _ in range(count):
        fraud = rng.random() < fraud_rate
        raw, pattern = make_claim(rng, fraud)
        rows.append({**build_features(**raw), "pattern": pattern, "fraud": int(fraud)})
    return rows


def write(count: int = 12_000, fraud_rate: float = 0.12, seed: int = 2026) -> Path:
    rows = generate(count, fraud_rate, seed)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, [*FEATURES, "pattern", "fraud"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows):,} claims ({sum(r['fraud'] for r in rows):,} fraudulent) to {OUT}")
    return OUT


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create the synthetic motor claims used to train the fraud model.")
    parser.add_argument("--count", type=int, default=12_000)
    parser.add_argument("--fraud-rate", type=float, default=0.12)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    write(args.count, args.fraud_rate, args.seed)
