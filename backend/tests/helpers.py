"""Builds new claims with real PDF documents for the integration tests."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from itertools import count

import seed_data

from app import clock

_numbers = count(1)


def new_policy(db, started_days_ago: int = 300, endorsement_days_ago: int | None = None) -> dict:
    """A new customer (password Demo@1234) with a package policy, so tests do not influence each other's history checks."""
    n = next(_numbers)
    start = clock.today() - timedelta(days=started_days_ago)
    user = db.execute("INSERT INTO users (full_name, email, password_hash, role, date_of_birth, tenant_id) VALUES (%s, %s, "
                      "crypt('Demo@1234', gen_salt('bf', 4)), 'customer', '1988-05-05', (SELECT id FROM tenants WHERE code = 'demo')) "
                      "RETURNING id, full_name, email", (f"Asha Testcase{n}", f"asha{n}@example.com")).fetchone()
    policy = db.execute(
        "INSERT INTO policies (policy_number, customer_id, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, vehicle_year, "
        "vehicle_category, start_date, end_date, sum_insured, deductible, remaining_limit, status, created_at) VALUES (%s, %s, "
        "'comprehensive', %s, 'Hyundai', 'i20 Asta', 2022, 'Sedan', %s, %s, 700000, 2000, 700000, 'active', %s) RETURNING *",
        (f"MOT-{start.year}-9{n:05d}", user["id"], f"TS11KL{n:04d}", start, start + timedelta(days=364), start)).fetchone()
    if endorsement_days_ago is not None:
        db.execute("INSERT INTO policy_endorsements (policy_id, code, effective_from) VALUES (%s, 'ENG-PROTECT', %s)",
                   (policy["id"], clock.today() - timedelta(days=endorsement_days_ago)))
    return {**policy, "full_name": user["full_name"], "email": user["email"]}


def documents(policy: dict, accident: date, amount: float, *, damage: str = "rear", invoice_number: str | None = None,
              invoice_total: float | None = None, invoice_day: date | None = None, plate: str | None = None,
              description: str = "Another car hit the rear at a signal.", fault: str = "Third Party", police: bool = False,
              witness: bool = True) -> dict[str, bytes]:
    """Repair invoice and accident report PDFs that agree with the claim, unless an argument says otherwise."""
    header = {"garage_name": f"Test Motor Works {policy['vehicle_reg_no'][-2:]}", "garage_address": "Plot 1, Hyderabad",
              "customer_name": policy["full_name"],
              "vehicle_reg_no": plate or policy["vehicle_reg_no"],
              "vehicle": f"{policy['vehicle_make']} {policy['vehicle_model']} ({policy['vehicle_year']})",
              "policy_number": policy["policy_number"]}
    day = invoice_day or min(accident + timedelta(days=2), clock.today())
    invoice = {"document_type": "repair_invoice", "invoice_number": invoice_number or f"TMW/2026-27/{next(_numbers):04d}",
               "invoice_date": day.isoformat(), **header, **seed_data.make_bill(damage, invoice_total or amount)}
    report = {"document_type": "accident_report", "policy_number": policy["policy_number"], "insured_name": policy["full_name"],
              "vehicle_reg_no": header["vehicle_reg_no"], "vehicle": header["vehicle"], "accident_date": accident.isoformat(),
              "accident_time": "11:20", "location": "Hyderabad", "area": "Urban", "description": description, "fault": fault,
              "police_report_filed": police, "fir_number": f"300/{accident.year}" if police else None,
              "witness_present": witness, "report_date": day.isoformat()}
    return {"repair_invoice": seed_data.invoice_pdf(invoice), "accident_report": seed_data.report_pdf(report)}


def claim_form(policy: dict, accident: date, amount: float, **extra) -> dict:
    return {"policy_id": policy["id"], "accident_date": accident.isoformat(), "accident_location": "Test Road, Hyderabad",
            "description": "Another car hit the rear at a signal.", "claimed_amount": amount, "accident_area": "Urban",
            "fault": "Third Party", "police_report_filed": "false", "witness_present": "true",
            "submission_key": uuid.uuid4().hex, **extra}


def submit(client, headers: dict, form: dict, files: dict[str, bytes] | None = None):
    """POST /api/claims. The TestClient runs the workflow before it returns."""
    files = files or {}
    return client.post("/api/claims", headers=headers, data={**form, "doc_types": list(files)},
                       files=[("files", (f"{kind}.pdf", data, "application/pdf")) for kind, data in files.items()])


def new_claim(client, login, policy: dict, amount: float, days_ago: int = 5, *, form: dict | None = None, **document_options) -> dict:
    """Submits a claim with matching documents and returns its details as a manager sees them."""
    accident = clock.today() - timedelta(days=days_ago)
    r = submit(client, login(policy["email"]), claim_form(policy, accident, amount, **(form or {})),
               documents(policy, accident, amount, **document_options))
    assert r.status_code == 201, r.text
    return detail(client, login, r.json()["id"])


def detail(client, login, claim_id: int) -> dict:
    r = client.get(f"/api/claims/{claim_id}", headers=login("manager@example.com"))
    assert r.status_code == 200, r.text
    return r.json()


def review(client, headers: dict, claim_id: int, action: str, **body):
    return client.post(f"/api/claims/{claim_id}/review", headers=headers, json={"action": action, **body})
