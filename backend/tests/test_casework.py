"""
Integration tests for working on a claim: submitting once, file checks and versions, evidence and corrections,
assignment, duplicate investigation, document requests, disputes, reopening, reports and the audit trail.
"""

from __future__ import annotations

import csv
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from helpers import claim_form, detail, documents, new_claim, new_policy, review, submit

from app import clock

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("processed")]

WHY = "Checked with the garage by phone"


@pytest.fixture()
def manager(login):
    return login("manager@example.com")


def staff_id(client, manager, name: str) -> int:
    return next(r["id"] for r in client.get("/api/reviewers", headers=manager).json() if r["full_name"] == name)


# --- submitting a claim once ---------------------------------------------------------

def test_sending_the_same_form_twice_gives_one_claim(client, login, db):
    policy = new_policy(db)
    accident = clock.today() - timedelta(days=12)
    form, me = claim_form(policy, accident, 6100), login(policy["email"])
    with ThreadPoolExecutor(6) as pool:  # an impatient customer clicks six times at the same moment
        answers = list(pool.map(lambda _: submit(client, me, form), range(6)))
    assert {r.status_code for r in answers} <= {200, 201}, [r.text for r in answers]
    assert len({r.json()["claim_number"] for r in answers}) == 1
    assert sum(not r.json()["already_submitted"] for r in answers) == 1
    # The same content from a freshly opened form is the same claim too; another amount is a new claim
    again = submit(client, me, claim_form(policy, accident, 6100))
    assert again.status_code == 200 and again.json()["claim_number"] == answers[0].json()["claim_number"]
    other = submit(client, me, claim_form(policy, accident - timedelta(days=3), 7300))
    assert other.status_code == 201 and other.json()["claim_number"] != again.json()["claim_number"]


# --- files ------------------------------------------------------------------------------

def test_unsafe_or_fake_files_are_refused(client, login, db):
    policy = new_policy(db)
    me, accident = login(policy["email"]), clock.today() - timedelta(days=20)
    good = documents(policy, accident, 5000)["repair_invoice"]
    from fpdf import FPDF
    script = FPDF()
    script.add_page()
    script.set_font("Helvetica", size=12)
    script.cell(0, 10, "Invoice")
    script = bytes(script.output()).replace(b"/Type /Catalog", b"/Type /Catalog /OpenAction << /S /JavaScript /JS (app.alert(1)) >>")
    cases = {
        "not a PDF inside": ("bill.pdf", b"MZ\x90\x00 this is a program", 415),
        "picture named pdf": ("bill.pdf", b"\x89PNG\r\n\x1a\n" + b"0" * 50, 415),
        "program": ("bill.exe", b"MZ\x90\x00", 415),
        "damaged PDF": ("bill.pdf", good[:300], 422),
        "script in the PDF": ("bill.pdf", script, 422),
        "virus test file": ("bill.pdf", good + b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE", 422),
        "empty": ("bill.pdf", b"", 422),
        "too large": ("bill.pdf", good + b"0" * (10 * 1024 * 1024), 413),
    }
    before = db.execute("SELECT count(*) AS n FROM claims").fetchone()["n"]
    for name, (file_name, data, expected) in cases.items():
        r = client.post("/api/claims", headers=me, data={**claim_form(policy, accident, 5000), "doc_types": ["repair_invoice"]},
                        files=[("files", (file_name, data, "application/pdf"))])
        assert r.status_code == expected, (name, r.status_code, r.text)
    assert db.execute("SELECT count(*) AS n FROM claims").fetchone()["n"] == before


def test_new_upload_keeps_the_earlier_version(client, login, db):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 45000, 22)
    claim_id, me = claim["claim"]["id"], login(policy["email"])
    old = next(d for d in claim["documents"] if d["doc_type"] == "repair_invoice")
    newer = documents(policy, clock.today() - timedelta(days=22), 45000)["repair_invoice"]
    upload = {"headers": me, "data": {"doc_type": "repair_invoice"}, "files": {"file": ("corrected.pdf", newer, "application/pdf")}}
    r = client.post(f"/api/claims/{claim_id}/documents", **upload)
    assert r.status_code == 201 and r.json()["version"] == 2 and r.json()["scan_status"] == "clean"
    repeat = client.post(f"/api/claims/{claim_id}/documents", **upload).json()
    assert repeat["unchanged"] and repeat["id"] == r.json()["id"]
    versions = [d for d in detail(client, login, claim_id)["documents"] if d["doc_type"] == "repair_invoice"]
    assert [(d["version"], d["superseded_by"]) for d in versions] == [(1, r.json()["id"]), (2, None)]
    assert client.get(f"/api/documents/{old['id']}/file", headers=me).status_code == 200
    # The reviewer cannot decide on checks that did not see the new invoice
    manager = login("manager@example.com")
    assert review(client, manager, claim_id, "approve", approved_loss=40000).status_code == 409
    assert client.post(f"/api/claims/{claim_id}/reprocess", headers=manager).status_code == 200
    assert detail(client, login, claim_id)["claim"]["status"] == "Pending review"


# --- evidence and corrections ------------------------------------------------------------

def test_values_show_their_source_and_corrections_keep_the_original(client, login, manager, db):
    claim = new_claim(client, login, new_policy(db), 47000, 25, invoice_total=49000)
    claim_id = claim["claim"]["id"]
    invoice = next(d for d in claim["documents"] if d["doc_type"] == "repair_invoice")
    for field in ("invoice_number", "invoice_date", "total", "vehicle_reg_no"):
        meta = invoice["field_meta"][field]
        assert meta["page"] == 1 and 0.95 <= meta["confidence"] <= 0.995 and meta["source_text"]
        assert len(meta["box"]) == 4 and all(0 <= v <= 1 for v in meta["box"])
    page = client.get(f"/api/documents/{invoice['id']}/pages/1", headers=manager)
    assert page.status_code == 200 and page.content.startswith(b"\x89PNG")
    assert client.get(f"/api/documents/{invoice['id']}/pages/9", headers=manager).status_code == 404

    url = f"/api/documents/{invoice['id']}/fields"
    assert client.patch(url, headers=manager, json={"fields": {"total": "abc"}}).status_code == 422
    r = client.patch(url, headers=manager, json={"fields": {"total": "47,000.00", "invoice_date": invoice["fields"]["invoice_date"]},
                                                 "reason": "Round-off line was read as the total"})
    assert r.json() == {"saved": True, "changed": ["total"]}
    assert client.post(f"/api/claims/{claim_id}/reprocess", headers=manager).status_code == 200  # reads the file again
    after = detail(client, login, claim_id)
    invoice = next(d for d in after["documents"] if d["doc_type"] == "repair_invoice")
    assert (invoice["fields"]["total"], invoice["original_fields"]["total"]) == (47000.0, 49000.0)
    assert [(c["field"], c["original_value"], c["new_value"], c["corrected_by"]) for c in after["corrections"]] == \
        [("total", 49000.0, 47000.0, "Demo Manager")]


def test_uncertain_values_are_flagged_and_checked_by_a_person(client, login, db, monkeypatch):
    from app.agents import document
    real = document.read_pages

    def blurred(data, content_type, file_name=""):
        pages, _ = real(data, content_type, file_name)
        for p in pages:  # one number is hard to read, as Tesseract would report for a bad scan
            at = p.text.find("TMW/")
            if at >= 0:
                p.confidence[at:at + 10] = [0.71] * 10
        return pages, "ocr"
    monkeypatch.setattr(document, "read_pages", blurred)
    claim = new_claim(client, login, new_policy(db), 9000, 30)
    invoice = next(d for d in claim["documents"] if d["doc_type"] == "repair_invoice")
    assert invoice["low_confidence"] == ["invoice_number"] and invoice["field_meta"]["invoice_number"]["confidence"] == 0.71
    assert claim["claim"]["status"] == "Pending review"
    evidence = next(d for d in claim["decisions"] if d["rule_checks"])["rule_checks"]["evidence"]
    assert not evidence["passed"] and "invoice number" in evidence["detail"] and "90%" in evidence["detail"]


# --- assignment ---------------------------------------------------------------------------

def test_assign_transfer_and_bulk_with_reason_and_history(client, login, manager, db):
    a, b = (new_claim(client, login, new_policy(db), amount, days)["claim"] for amount, days in ((51000, 31), (52000, 33)))
    approver, karthik = staff_id(client, manager, "Demo Approver"), staff_id(client, manager, "Karthik Menon")
    now = detail(client, login, a["id"])["assigned_to"]["id"]
    target = karthik if now == approver else approver
    url = f"/api/claims/{a['id']}/assign"
    assert client.post(url, headers=manager, json={"to_user": target, "reason": ""}).status_code == 422  # a reason is needed
    assert client.post(url, headers=login("approver@example.com"), json={"to_user": target, "reason": WHY}).status_code == 403
    assert client.post(url, headers=manager, json={"to_user": target, "reason": WHY}).status_code == 200
    assert client.post(url, headers=manager, json={"to_user": target, "reason": WHY}).status_code == 409  # already there
    history = detail(client, login, a["id"])["assignments"]
    assert history[-1]["action"] == "transferred" and history[-1]["reason"] == WHY and history[-1]["changed_by"] == "Demo Manager"
    assert history[0]["action"] == "auto"

    paid = next(c["id"] for c in client.get("/api/claims", headers=manager).json() if c["status"] == "Paid")
    r = client.post("/api/claims/bulk-assign", headers=manager,
                    json={"claim_ids": [a["id"], b["id"], paid, 999999], "to_user": staff_id(client, manager, "Demo Manager"), "reason": "Holiday cover"})
    assert r.status_code == 200 and sorted(r.json()["moved"]) == sorted([a["claim_number"], b["claim_number"]])
    assert {s["reason"] for s in r.json()["skipped"]} == {"is Paid", "was not found"}
    assert detail(client, login, b["id"])["assignments"][-1]["action"] == "bulk"


def test_claim_is_not_given_to_someone_who_may_not_decide_it(client, login, manager, db, scenarios):
    karthik = staff_id(client, manager, "Karthik Menon")
    escalated = client.post(f"/api/claims/{scenarios[6]['claim_id']}/assign", headers=manager, json={"to_user": karthik, "reason": WHY})
    assert escalated.status_code == 409 and "only a manager" in escalated.json()["detail"]


# --- duplicate investigation ----------------------------------------------------------------

def test_possible_duplicate_blocks_payment_until_a_manager_clears_it(client, login, manager, scenarios):
    claim_id = scenarios[5]["claim_id"]
    url = f"/api/claims/{claim_id}/duplicates"
    claim = detail(client, login, claim_id)
    assert claim["claim"]["status"] == "Escalated" and claim["assigned_to"]["role"] == "manager"
    key = claim["duplicate_check"]["matches"]["matches"][0]["key"]
    assert review(client, manager, claim_id, "approve").status_code == 409  # not investigated yet
    assert client.post(url, headers=login("approver@example.com"), json={"match_key": key, "status": "cleared", "reason": WHY}).status_code == 403
    for status in ("pending_evidence", "confirmed"):
        r = client.post(url, headers=manager, json={"match_key": key, "status": status, "reason": f"{WHY} ({status})"})
        assert r.json() == {"status": status, "payment_blocked": True}
        refused = review(client, manager, claim_id, "approve")
        assert refused.status_code == 409 and "blocked" in refused.json()["detail"]
        assert client.post(f"/api/claims/{claim_id}/pay", headers=manager).status_code == 409
    assert client.post(url, headers=manager, json={"match_key": key, "status": "cleared", "reason": "The garage confirmed a typing mistake"}).status_code == 200
    match = detail(client, login, claim_id)["duplicate_check"]["matches"]["matches"][0]
    assert match["review"]["status"] == "cleared" and match["review"]["reviewed_by"] == "Demo Manager"
    assert review(client, manager, claim_id, "approve", approved_loss=14000).json()["status"] == "Paid"


# --- asking for documents -----------------------------------------------------------------------

def test_document_request_with_due_date_reminder_and_restart(client, login, manager, db):
    from app import maintenance
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 53000, 35)["claim"]
    me, due = login(policy["email"]), (clock.today() + timedelta(days=3)).isoformat()
    past = (clock.today() - timedelta(days=1)).isoformat()
    wanted = {"reason": "The photo of the rear is missing.", "documents": ["vehicle_photo", "repair_estimate"]}
    assert review(client, manager, claim["id"], "request_documents", **wanted, due_date=past).status_code == 422
    assert review(client, manager, claim["id"], "request_documents", **wanted, due_date=due).json() == {"status": "Awaiting documents", "due_date": due}
    seen = client.get(f"/api/claims/{claim['id']}", headers=me).json()["document_request"]
    assert seen["due_date"] == due and sorted(seen["still_needed"]) == ["repair_estimate", "vehicle_photo"]
    assert any("Please answer by" in n["message"] for n in client.get("/api/notifications", headers=me).json())

    db.execute("UPDATE document_requests SET due_date = %s WHERE claim_id = %s AND status = 'open'", (past, claim["id"]))
    assert maintenance.remind_overdue_documents() == 1 and maintenance.remind_overdue_documents() == 0  # one reminder only
    assert any(n["message"].startswith("Reminder") for n in client.get("/api/notifications", headers=me).json())
    assert next(c for c in client.get("/api/claims", headers=manager).json() if c["id"] == claim["id"])["overdue"]

    from PIL import Image
    png = io.BytesIO()
    Image.new("RGB", (40, 30), "white").save(png, "PNG")
    first = client.post(f"/api/claims/{claim['id']}/documents", headers=me, data={"doc_type": "vehicle_photo"},
                        files={"file": ("rear.png", png.getvalue(), "image/png")}).json()
    assert not first["reprocessing"] and first["still_needed"] == ["repair_estimate"]
    last = client.post(f"/api/claims/{claim['id']}/documents", headers=me, data={"doc_type": "repair_estimate"},
                       files={"file": ("estimate.pdf", documents(policy, clock.today(), 53000)["repair_invoice"], "application/pdf")})
    assert last.json()["reprocessing"]
    assert detail(client, login, claim["id"])["claim"]["status"] in ("Pending review", "Escalated")


# --- rejection, dispute and reopening ---------------------------------------------------------------

def test_rejection_dispute_reopen_keep_the_earlier_decision(client, login, manager, db):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 61000, 38)["claim"]
    url, me = f"/api/claims/{claim['id']}", login(policy["email"])
    assert client.post(f"{url}/dispute", headers=me, json={"reason": "I do not agree"}).status_code == 409  # nothing decided yet
    review(client, manager, claim["id"], "reject", reason="The damage is older than the accident.", reason_code="other")
    seen = client.get(url, headers=me).json()
    assert seen["claim"]["status"] == "Rejected" and seen["rejection_reason"] == "The damage is older than the accident."
    assert seen["payment"] is None
    assert client.post(f"{url}/dispute", headers=me, json={"reason": "The photos show new damage."}).status_code == 201
    assert client.post(f"{url}/dispute", headers=me, json={"reason": "The photos show new damage."}).status_code == 409
    assert client.post(f"{url}/reopen", headers=me, json={"reason": "please reopen"}).status_code == 403
    assert client.post(f"{url}/reopen", headers=manager, json={"reason": "New photos need another look"}).json()["status"] == "Escalated"
    now = detail(client, login, claim["id"])
    assert [d["outcome"] for d in now["decisions"]][-2:] == ["rejected", "reopened"] and now["disputes"][0]["status"] == "reopened"
    assert review(client, manager, claim["id"], "uphold", reason="The surveyor confirmed old damage").json()["status"] == "Rejected"
    final = client.get(url, headers=me).json()
    assert final["rejection_reason"] == "The damage is older than the accident."


def test_reopened_paid_claim_keeps_its_receipt_and_only_pays_the_difference(client, login, manager, db):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 64000, 41)["claim"]
    first = review(client, manager, claim["id"], "approve", approved_loss=50000, reason="Agreed with the garage").json()["payment"]
    client.post(f"/api/claims/{claim['id']}/dispute", headers=login(policy["email"]), json={"reason": "Two parts were left out."})
    client.post(f"/api/claims/{claim['id']}/reopen", headers=manager, json={"reason": "Parts were left out of the approval"})
    assert review(client, manager, claim["id"], "approve", approved_loss=50000).status_code == 422  # nothing more to pay
    assert review(client, manager, claim["id"], "reject", reason="No").status_code == 409           # it was already paid
    second = review(client, manager, claim["id"], "approve", approved_loss=58000, reason="Door trims added").json()["payment"]
    assert (first["amount"], second["amount"], second["round"]) == (48000.0, 8000.0, 2)
    kept = detail(client, login, claim["id"])["payments"]
    assert [p["transaction_ref"] for p in kept] == [first["transaction_ref"], second["transaction_ref"]]
    assert client.post(f"/api/claims/{claim['id']}/pay", headers=manager).json()["transaction_ref"] == second["transaction_ref"]


def test_dispute_can_be_declined(client, login, manager, db):
    rejected = next(c for c in client.get("/api/claims", headers=login("ravi.kumar@example.com")).json() if c["status"] == "Rejected")
    url = f"/api/claims/{rejected['id']}/dispute"
    assert client.post(url, headers=login("ravi.kumar@example.com"), json={"reason": "The garage said it is covered"}).status_code == 201
    assert next(c for c in client.get("/api/claims", headers=manager).json() if c["id"] == rejected["id"])["disputed"]
    assert client.post(f"{url}/decline", headers=manager, json={"reason": "Water damage is excluded (clause 1.7)"}).status_code == 200
    seen = client.get(f"/api/claims/{rejected['id']}", headers=login("ravi.kumar@example.com")).json()
    assert seen["disputes"][0]["response"].startswith("Water damage") and seen["claim"]["status"] == "Rejected"


# --- reports, SLA, CSV, audit ---------------------------------------------------------------------------

def test_overdue_claims_and_masked_csv(client, login, manager, db):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 71000, 44)["claim"]
    before = client.get("/api/reports/summary", headers=manager).json()["sla"]["review_overdue"]
    db.execute("UPDATE claims SET status_since = now() - interval '5 days' WHERE id = %s", (claim["id"],))
    report = client.get("/api/reports/summary", headers=manager).json()
    assert report["sla"]["review_overdue"] == before + 1 and claim["claim_number"] in {c["claim_number"] for c in report["overdue_claims"]}

    db.execute("UPDATE users SET full_name = '=HYPERLINK(1) Person' WHERE email = 'anjali.nair@example.com'")
    r = client.get("/api/reports/claims.csv", headers=manager)
    db.execute("UPDATE users SET full_name = 'Anjali Nair' WHERE email = 'anjali.nair@example.com'")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("\ufeff"))))
    row = next(x for x in rows if x["Claim"] == claim["claim_number"])
    assert row["Customer (masked)"].startswith("A*** T***") and row["Vehicle (masked)"] == f"TS******{policy['vehicle_reg_no'][-2:]}" and row["Overdue"] == "Yes"
    assert not any(private in r.text for private in (policy["full_name"], policy["vehicle_reg_no"], policy["email"], "Demo Customer"))
    assert not any(v.startswith("=") for x in rows for v in x.values())
    assert client.get("/api/reports/claims.csv", headers=login("customer@example.com")).status_code == 403
    only = client.get("/api/reports/claims.csv?overdue=true", headers=manager).text
    assert claim["claim_number"] in only and "Paid" not in only.split("\n", 1)[1].split(",")[1]


def test_audit_shows_who_what_why_and_versions(client, login, manager, db):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 72000, 47)["claim"]
    review(client, manager, claim["id"], "reject", reason="Not our vehicle in the photos", reason_code="fraud_suspected")
    entry = next(a for a in client.get(f"/api/admin/audit?claim={claim['claim_number']}", headers=manager).json() if a["action"] == "claim_rejected")
    assert (entry["actor"], entry["actor_role"], entry["reason"]) == ("manager@example.com", "manager", "Not our vehicle in the photos")
    assert entry["before"] == {"status": "Pending review"} and entry["after"] == {"status": "Rejected"}
    assert entry["versions"]["policy_wording"] == "package_policy.pdf v2.0" and entry["versions"]["fraud_model"].startswith("motor-xgb-")
    # Suspected fraud on an earlier claim sends the customer's next claim to review
    later = new_claim(client, login, policy, 4000, 2)
    rules = next(d for d in later["decisions"] if d["rule_checks"])["rule_checks"]
    assert not rules["history"]["passed"] and claim["claim_number"] in rules["history"]["detail"]
