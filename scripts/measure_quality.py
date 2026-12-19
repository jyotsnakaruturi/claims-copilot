"""
Measures how well the system works and writes the numbers to docs/evidence/*.json (scripts/make_evidence.py puts
them into docs/TEST_EVIDENCE.md). Each part takes about a minute.

    python scripts/measure_quality.py documents               reading accuracy and confidence, digital and scanned documents
    python scripts/measure_quality.py policy                  does the policy search find the right clause and version
    python scripts/measure_quality.py speed --url http://...  response times, and one payment requested 100 times

`documents` needs Tesseract for the scans: run it in the backend image. `policy` reads the clauses from DATABASE_URL.
`speed` approves one waiting claim: use a demo database only, never real data.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT_ROOT / "backend"), str(PROJECT_ROOT / "scripts")]

INVOICE_FIELDS = ("invoice_number", "invoice_date", "vehicle_reg_no", "policy_number", "subtotal", "gst", "total")
REPORT_FIELDS = ("accident_date", "vehicle_reg_no", "policy_number", "fault", "police_report_filed", "witness_present")


# --- Reading documents -------------------------------------------------------------------

def random_documents(rng: random.Random) -> tuple[dict, dict]:
    """The true values of one repair invoice and one accident report."""
    import seed_data as s
    city = rng.choice(list(s.GARAGES))
    garage, car = s.GARAGES[city], rng.choice(s.POLICIES)
    accident = date(2026, 1, 1) + timedelta(days=rng.randint(0, 330))
    reg = f"{rng.choice(['TS', 'KA', 'AP', 'TN', 'MH'])}{rng.randint(1, 59):02d}{rng.choice('ABCDEFGHJKLMNPRSTUVWXYZ')}" \
          f"{rng.choice('ABCDEFGHJKLMNPRSTUVWXYZ')}{rng.randint(1000, 9999)}"
    same = {"customer_name": rng.choice(s.CUSTOMERS)["name"], "vehicle_reg_no": reg, "policy_number": f"MOT-2026-{rng.randint(1, 999999):06d}",
            "vehicle": f"{car['make']} {car['model']} ({rng.randint(2012, 2026)})"}
    day = accident + timedelta(days=rng.randint(1, 12))
    total = rng.choice([rng.randrange(2500, 95000, 50), round(rng.uniform(2500, 95000), 2)])
    invoice = {"garage_name": garage["name"], "garage_address": garage["address"], **same,
               "invoice_number": f"{garage['prefix']}/2026-27/{rng.randint(1, 9999):04d}", "invoice_date": day.isoformat(),
               **s.make_bill(rng.choice(list(s.DAMAGE)), total)}
    police = rng.random() < 0.4
    report = {"policy_number": same["policy_number"], "insured_name": same["customer_name"], "vehicle_reg_no": reg, "vehicle": same["vehicle"],
              "accident_date": accident.isoformat(), "accident_time": f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}",
              "location": rng.choice(s.LOCATIONS[city]), "area": rng.choice(["Urban", "Rural"]),
              "description": rng.choice(list(s.DAMAGE.values()))["description"], "fault": rng.choice(["Policy Holder", "Third Party"]),
              "police_report_filed": police, "fir_number": f"{rng.randint(1, 999)}/2026" if police else None,
              "witness_present": rng.random() < 0.5, "report_date": day.isoformat()}
    return invoice, report


def poor_scan(text: str, rng: random.Random) -> bytes:
    """A badly photographed page: lower resolution, tilted, blurred, grey, with noise and strong JPEG compression."""
    import numpy as np
    import seed_data as s
    from PIL import Image, ImageDraw, ImageFilter
    img = Image.new("L", (1240, 1754), 255)
    draw, font = ImageDraw.Draw(img), s.mono_font(22)
    for i, line in enumerate(text.split("\n")):
        draw.text((95, 110 + i * 34), line, fill=70, font=font)
    img = img.rotate(rng.uniform(-1.2, 1.2), resample=Image.Resampling.BICUBIC, fillcolor=235).resize((930, 1316))
    img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 0.9)))
    noise = np.random.default_rng(rng.randint(0, 10**6)).normal(0, 16, (1316, 930))
    img = Image.fromarray(np.clip(np.asarray(img, dtype=float) * 0.9 + noise, 0, 255).astype("uint8"))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=45)
    return out.getvalue()


def documents(count: int = 16) -> dict:
    import os

    import seed_data as s
    from app.agents import document
    from app.config import settings
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # four pages are read at the same time, one thread each
    rng, pages = random.Random(2026), []
    for _ in range(count):
        invoice, report = random_documents(rng)
        pages += [("digital PDF", "repair_invoice", s.invoice_pdf(invoice), "application/pdf", invoice, INVOICE_FIELDS),
                  ("digital PDF", "accident_report", s.report_pdf(report), "application/pdf", report, REPORT_FIELDS),
                  ("scan", "repair_invoice", s.scanned_pdf(s.invoice_text(invoice)), "application/pdf", invoice, INVOICE_FIELDS),
                  ("scan", "accident_report", s.scanned_pdf(s.report_text(report)), "application/pdf", report, REPORT_FIELDS),
                  ("poor scan", "repair_invoice", poor_scan(s.invoice_text(invoice), rng), "image/jpeg", invoice, INVOICE_FIELDS),
                  ("poor scan", "accident_report", poor_scan(s.report_text(report), rng), "image/jpeg", report, REPORT_FIELDS)]

    def check(page: tuple) -> list[dict]:
        kind, doc_type, data, mime, truth, fields = page
        try:
            got = document.extract(doc_type, data, mime)
        except document.OcrUnavailable:
            return []
        rows = []
        for f in fields:
            value = got["fields"].get(f)
            rows.append({"kind": kind, "field": f, "expected": truth[f], "read": value,
                         "confidence": got["field_meta"].get(f, {}).get("confidence"),
                         "state": "not found" if value in (None, "") else "correct" if value == truth[f] else "wrong"})
        return rows

    kinds: dict[str, list] = {}
    with ThreadPoolExecutor(4) as pool:
        for rows in pool.map(check, pages):
            for row in rows:
                kinds.setdefault(row["kind"], []).append(row)
    if "scan" not in kinds:
        print("Tesseract is not installed here: scans were not measured (run this in the backend image)")
    return report_documents(kinds, count, settings.min_field_confidence)


def report_documents(kinds: dict, count: int, limit: float) -> dict:
    out = {"documents_per_kind": count, "flag_below": limit, "kinds": {}}
    for kind, rows in kinds.items():
        read = [r for r in rows if r["state"] != "not found"]
        flagged = [r for r in read if r["confidence"] is not None and r["confidence"] < limit]
        wrong = [r for r in read if r["state"] == "wrong"]
        out["kinds"][kind] = {
            "values": len(rows), "correct": sum(r["state"] == "correct" for r in rows), "wrong": len(wrong),
            "not_found": len(rows) - len(read), "flagged_below_limit": len(flagged),
            "wrong_and_flagged": sum(r in flagged for r in wrong),
            "wrong_not_flagged": [{k: r[k] for k in ("field", "expected", "read", "confidence")} for r in wrong if r not in flagged][:10],
            "correct_by_field": {f: f"{sum(r['state'] == 'correct' for r in rows if r['field'] == f)}/{sum(r['field'] == f for r in rows)}"
                                 for f in dict.fromkeys(r["field"] for r in rows)}}
    return out


# --- Policy search -----------------------------------------------------------------------

QUESTIONS = [  # question, policy type, loss date, endorsements, expected clause, expected version
    ("Are the tyres paid for if only the tyre is damaged?", "comprehensive", "2026-06-01", [], "1.8", "2.0"),
    ("Are the tyres paid for if only the tyre is damaged?", "comprehensive", "2025-06-01", [], "1.8", "1.0"),
    ("Water got into the engine after I drove through a flooded road", "comprehensive", "2026-06-01", [], "1.7", "2.0"),
    ("Water got into the engine after I drove through a flooded road", "comprehensive", "2025-06-01", [], "1.7", "1.0"),
    ("Water got into the engine after I drove through a flooded road", "comprehensive", "2026-06-01", ["ENG-PROTECT"], "E.1", "1.0"),
    ("How much is deducted for depreciation of plastic and rubber parts?", "comprehensive", "2026-06-01", [], "1.3", "2.0"),
    ("The driver had been drinking alcohol", "comprehensive", "2026-06-01", [], "1.9", "2.0"),
    ("The driver had no valid driving licence", "own_damage", "2026-06-01", [], "1.10", "1.0"),
    ("What is the compulsory deductible?", "own_damage", "2026-06-01", [], "1.4", "1.0"),
    ("Clutch failed because of wear and tear", "comprehensive", "2026-06-01", [], "1.6", "2.0"),
    ("What is the most you will pay for one claim?", "comprehensive", "2026-06-01", [], "1.5", "2.0"),
    ("I damaged somebody else's wall, is that covered?", "comprehensive", "2026-06-01", [], "2.2", "2.0"),
    ("Another person was injured in the accident", "third_party", "2026-06-01", [], "2.1", "1.0"),
    ("Is damage to my own car covered?", "third_party", "2026-06-01", [], "2.3", "1.0"),
]


def policy() -> dict:
    from app.agents.policy import documents_on, search_clauses
    from app.config import settings
    from app.db import connect
    rows = []
    with connect() as conn:
        tenant = conn.execute("SELECT id FROM tenants WHERE code = 'demo'").fetchone()["id"]
        for question, kind, day, codes, clause, version in QUESTIONS:
            found = search_clauses(conn, question, documents_on(conn, kind, date.fromisoformat(day), tenant, codes), limit=4)
            place = next((i for i, c in enumerate(found, 1) if c["clause"] == clause and c["version"] == version), None)
            allowed = {(d["document_name"], d["version"]) for d in documents_on(conn, kind, date.fromisoformat(day), tenant, codes)}
            rows.append({"question": question, "policy": kind, "loss_date": day, "endorsements": codes, "expected": f"{clause} v{version}",
                         "found_at": place, "only_valid_documents": all((c["document"], c["version"]) in allowed for c in found)})
    return {"embedding_model": settings.embedding_model, "questions": len(rows), "first_place": sum(r["found_at"] == 1 for r in rows),
            "in_first_4": sum(r["found_at"] is not None for r in rows),
            "only_valid_documents": sum(r["only_valid_documents"] for r in rows), "details": rows}


# --- Speed and payment replay --------------------------------------------------------------

def speed(url: str, requests: int = 120, users: int = 10) -> dict:
    import httpx
    http = httpx.Client(base_url=url.rstrip("/") + "/api", timeout=30, limits=httpx.Limits(max_connections=users))

    def login(email: str) -> dict:
        r = http.post("/auth/login", json={"email": email, "password": "Demo@1234"})  # demo data only
        r.raise_for_status()
        return {"Authorization": f"Bearer {r.json()['token']}"}

    manager, customer = login("manager@example.com"), login("customer@example.com")
    claims = http.get("/claims", headers=manager).json()
    own = http.get("/claims", headers=customer).json()[0]["id"]

    def measure(name: str, path: str, headers: dict) -> dict:
        def one(_):
            t = time.perf_counter()
            status = http.get(path, headers=headers).status_code
            return (time.perf_counter() - t) * 1000, status
        started = time.perf_counter()
        with ThreadPoolExecutor(users) as pool:
            results = list(pool.map(one, range(requests)))
        ms = sorted(r[0] for r in results)
        return {"name": name, "requests": requests, "errors": sum(r[1] != 200 for r in results), "p50_ms": round(ms[len(ms) // 2]),
                "p95_ms": round(ms[int(len(ms) * 0.95)]), "per_second": round(requests / (time.perf_counter() - started))}

    pages = [measure("Customer: own claims", "/claims", customer), measure("Customer: one claim", f"/claims/{own}", customer),
             measure("Manager: review queue", "/claims", manager), measure("Manager: one claim", f"/claims/{claims[0]['id']}", manager),
             measure("Manager: reports", "/reports/summary", manager)]
    jobs = [j["seconds"] for j in http.get("/admin/jobs?status=succeeded", headers=manager).json()["jobs"] if j["seconds"]]

    replay = None
    for c in [c for c in claims if c["status"] in ("Pending review", "Escalated")]:
        approved = http.post(f"/claims/{c['id']}/review", headers=manager, json={"action": "approve", "reason": "Measurement"})
        if approved.status_code == 200 and approved.json()["status"] == "Paid":
            first = approved.json()["payment"]["transaction_ref"]
            with ThreadPoolExecutor(users) as pool:
                answers = list(pool.map(lambda _: http.post(f"/claims/{c['id']}/pay", headers=manager), range(100)))
            detail = http.get(f"/claims/{c['id']}", headers=manager).json()
            replay = {"claim": c["claim_number"], "repeated_requests": len(answers), "answers_ok": sum(a.status_code == 200 for a in answers),
                      "different_receipts": len({first, *(a.json().get("transaction_ref") for a in answers)}),
                      "payments_stored": len(detail["payments"])}
            break
    return {"parallel_users": users, "pages": pages, "payment_replay": replay,
            "automatic_checks_seconds": {"claims": len(jobs), "median": round(sorted(jobs)[len(jobs) // 2], 1), "longest": round(max(jobs), 1)} if jobs else None}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("part", choices=["documents", "policy", "speed"])
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--out", default=str(PROJECT_ROOT / "docs" / "evidence"), help="folder for the JSON file, or - to print it")
    parser.add_argument("--note", help="speed only: which machine, and anything the reader must know")
    args = parser.parse_args()
    result = {"measured_on": date.today().isoformat(), **({"documents": documents, "policy": policy}[args.part]() if args.part != "speed" else speed(args.url))}
    if args.note:
        result["note"] = args.note
    text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
    if args.out == "-":
        print(text)
        return
    Path(args.out).mkdir(parents=True, exist_ok=True)
    (Path(args.out) / f"{args.part}.json").write_text(text, encoding="utf-8")
    print(text[:3000])


if __name__ == "__main__":
    main()
