"""
Integration tests: the 8 test scenarios through the real workflow, then the API for each role.
Needs Docker (docker compose up -d). Uses its own database (claims_test) and bucket (claims-test).
"""

from __future__ import annotations

import asyncio
import shutil

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("processed")]


def tesseract_available() -> bool:
    from app.config import settings
    return bool(settings.tesseract_cmd or shutil.which("tesseract"))


def claim_row(claim_id: int) -> dict:
    from app.db import connect
    with connect() as conn:
        return conn.execute("SELECT c.status, u.role AS assigned_role FROM claims c LEFT JOIN users u "
                            "ON u.id = c.assigned_to WHERE c.id = %s", (claim_id,)).fetchone()


# --- the 8 scenarios -----------------------------------------------------------

@pytest.mark.parametrize("number", range(1, 9))
def test_scenario(number, scenarios, processed):
    s, result = scenarios[number], processed[number]
    expected = s["expected"]
    row = claim_row(s["claim_id"])
    assert row["status"] == (expected.get("status_after_workflow") or expected.get("final_status")), result["steps"]

    if number == 3:  # stops before the engine: asks for the missing invoice
        assert result["decision"]["outcome"] == "more_info_requested"
        return
    failed = sorted(result["decision"]["failed_rules"])
    want = sorted(expected["failing_rules"])
    if number == 2 and not tesseract_available():
        want = sorted({*want, "evidence", "availability"})  # no Tesseract: the scanned invoice cannot be read or scored
    assert failed == want
    assert result["decision"]["outcome"] == expected["decision"]


def test_auto_approved_claim_is_paid_once(scenarios, processed):
    from app.db import connect
    s = scenarios[1]
    with connect() as conn:
        rows = conn.execute("SELECT amount, status FROM payments WHERE claim_id = %s", (s["claim_id"],)).fetchall()
    assert len(rows) == 1 and float(rows[0]["amount"]) == s["expected"]["payment_amount"]


def test_suspicious_claim_goes_to_a_manager(scenarios, processed):
    assert claim_row(scenarios[6]["claim_id"])["assigned_role"] == "manager"


def test_duplicate_points_to_original(scenarios, processed):
    from app.db import connect
    with connect() as conn:
        dup = conn.execute("SELECT matches FROM duplicate_checks WHERE claim_id = %s", (scenarios[5]["claim_id"],)).fetchone()
    assert dup["matches"]["matches"][0]["claim_number"] == scenarios[5]["expected"]["duplicate_of_claim"]


# --- API: logins and who sees what -------------------------------------------------

def test_login(client):
    assert client.post("/api/auth/login", json={"email": "customer@example.com", "password": "nope"}).status_code == 401
    r = client.post("/api/auth/login", json={"email": "customer@example.com", "password": "Demo@1234"})
    assert r.status_code == 200 and r.json()["user"]["role"] == "customer"


def test_customer_sees_only_own_claims_and_no_fraud(client, login, scenarios):
    me = login("customer@example.com")
    claims = client.get("/api/claims", headers=me).json()
    own = {scenarios[n]["claim_number"] for n in (1, 3, 8)}
    assert {c["claim_number"] for c in claims} == own
    assert all("fraud_score" not in c for c in claims)
    assert client.get(f"/api/claims/{scenarios[6]['claim_id']}", headers=me).status_code == 404
    detail = client.get(f"/api/claims/{scenarios[8]['claim_id']}", headers=me).json()
    assert "fraud" not in detail and "summary" not in detail


def test_role_limits(client, login, scenarios):
    admin, customer = login("admin@example.com"), login("customer@example.com")
    assert client.get("/api/claims", headers=admin).status_code == 403
    assert client.post(f"/api/claims/{scenarios[2]['claim_id']}/review", headers=admin, json={"action": "approve"}).status_code == 403
    assert client.get("/api/reports/summary", headers=customer).status_code == 403
    assert client.get("/api/admin/users", headers=customer).status_code == 403
    assert len(client.get("/api/admin/users", headers=admin).json()) == 10


def test_upload_rules(client, login):
    me = login("customer@example.com")
    policy_id = client.get("/api/policies", headers=me).json()[0]["id"]
    form = {"policy_id": policy_id, "accident_date": "2026-12-01", "accident_location": "Hyderabad",
            "description": "Rear bumper hit at a signal.", "claimed_amount": 5000, "fault": "Third Party",
            "doc_types": ["vehicle_photo"]}
    r = client.post("/api/claims", headers=me, data=form, files=[("files", ("note.txt", b"hello", "text/plain"))])
    assert r.status_code == 415
    form["policy_id"] = 999999
    assert client.post("/api/claims", headers=me, data={**form, "doc_types": []}).status_code == 404


# --- API: reviewer actions and payments ---------------------------------------------

def test_approver_cannot_decide_escalated_claim(client, login, scenarios):
    r = client.post(f"/api/claims/{scenarios[6]['claim_id']}/review", headers=login("approver@example.com"),
                    json={"action": "approve"})
    assert r.status_code == 403


def test_scenario_8_approve_then_pay_twice(client, login, scenarios):
    s = scenarios[8]
    manager = login("manager@example.com")
    reviewer = client.get(f"/api/claims/{s['claim_id']}", headers=manager).json()["assigned_to"]
    email = next(u["email"] for u in client.get("/api/admin/users", headers=login("admin@example.com")).json()
                 if u["full_name"] == reviewer["full_name"])
    approver = login(email)  # the approver with the fewest open claims got it
    too_much = client.post(f"/api/claims/{s['claim_id']}/review", headers=approver,
                           json={"action": "approve", "approved_loss": s["claimed_amount"] + 1})
    assert too_much.status_code == 422
    r = client.post(f"/api/claims/{s['claim_id']}/review", headers=approver,
                    json={"action": "approve", "approved_loss": 42000, "reason": "Bills verified"})
    assert r.status_code == 200, r.text
    payment = r.json()["payment"]
    assert payment["amount"] == s["expected"]["payment_amount"]
    again = client.post(f"/api/claims/{s['claim_id']}/pay", headers=manager).json()
    assert again["already_paid"] and again["transaction_ref"] == payment["transaction_ref"]
    from app.db import connect
    with connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM payments WHERE claim_id = %s", (s["claim_id"],)).fetchone()["n"] == 1


def test_scenario_3_late_invoice_gets_paid(client, login, seeded, scenarios):
    s = scenarios[3]
    late = s["expected"]["upload_later"]
    data = (seeded["output_dir"] / late["file"]).read_bytes()
    me = login("customer@example.com")
    r = client.post(f"/api/claims/{s['claim_id']}/documents", headers=me, data={"doc_type": "repair_invoice"},
                    files={"file": ("repair_invoice.pdf", data, "application/pdf")})
    assert r.status_code == 201 and r.json()["reprocessing"]
    # TestClient runs the background workflow before returning
    detail = client.get(f"/api/claims/{s['claim_id']}", headers=me).json()
    assert detail["claim"]["status"] == "Paid"
    assert float(detail["payment"]["amount"]) == s["expected"]["after_upload"]["payment_amount"]


def test_manager_rejects_with_reason(client, login, scenarios):
    manager = login("manager@example.com")
    url = f"/api/claims/{scenarios[6]['claim_id']}/review"
    assert client.post(url, headers=manager, json={"action": "reject"}).status_code == 422
    r = client.post(url, headers=manager, json={"action": "reject", "reason": "Damage does not match the account."})
    assert r.json()["status"] == "Rejected"
    notes = client.get("/api/notifications", headers=login("arjun.rao@example.com")).json()
    assert any("rejected" in n["message"] for n in notes)
    assert not any("fraud" in n["message"].lower() for n in notes)  # customers never see fraud wording


def test_reports(client, login):
    rep = client.get("/api/reports/summary", headers=login("manager@example.com")).json()
    assert rep["totals"]["claims"] >= 20
    assert {"amount", "fraud", "duplicates"} <= {r["rule"] for r in rep["failed_rules"]}


# --- assistant and MCP tools ---------------------------------------------------------

def test_chat_is_customer_only(client, login):
    r = client.post("/api/chat", headers=login("customer@example.com"), json={"message": "status of my claims?"})
    assert r.status_code == 200 and r.json()["provider"] == "fake"
    assert client.post("/api/chat", headers=login("approver@example.com"), json={"message": "hi"}).status_code == 403


def test_mcp_tools_take_customer_from_token(client, login, scenarios):
    from app.mcp_server import ToolClient, ToolError
    token = login("customer@example.com")["Authorization"].split()[1]

    async def run():
        async with ToolClient(token) as tools:
            names = await tools.list_tools()
            mine = await tools.call("claims_my_overview")
            with pytest.raises(ToolError, match="not found"):
                await tools.call("claims_get", claim_id=scenarios[6]["claim_id"])
            with pytest.raises(ToolError):
                await tools.call("payment_pay", claim_id=scenarios[2]["claim_id"])
            return names, mine
    names, mine = asyncio.run(run())
    assert {"document_extract", "policy_verify", "claims_check_duplicates", "fraud_score", "payment_pay"} <= set(names)
    assert {c["claim_number"] for c in mine["claims"]} == {scenarios[n]["claim_number"] for n in (1, 3, 8)}
