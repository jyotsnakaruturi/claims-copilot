"""
Integration tests for things that go wrong: payment timeouts and replays, crashed jobs, a fraud service that is down.
Also policy versions and endorsements by loss date, and a fraud score for every claim.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import pytest
from helpers import claim_form, detail, documents, new_claim, new_policy, review, submit

from app import clock, gateway, jobs, maintenance, payments
from app.config import reload_settings

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("processed")]



@pytest.fixture()
def manager(login):
    return login("manager@example.com")


@pytest.fixture()
def environment():
    """Changes settings for one test and puts them back."""
    saved = dict(os.environ)

    def change(**values):
        os.environ.update(values)
        reload_settings()
    yield change
    os.environ.clear()
    os.environ.update(saved)
    reload_settings()


def ledger_rows(claim_number: str) -> int:
    from app.services.payment_gateway import ledger
    db = ledger()._open()
    try:
        return db.execute("SELECT count(*) FROM receipts WHERE claim_number = ?", (claim_number,)).fetchone()[0]
    finally:
        db.close()


# --- payments ------------------------------------------------------------------------------

def test_timeout_after_the_money_was_sent_finds_the_receipt(client, login, manager, db, monkeypatch):
    claim = new_claim(client, login, new_policy(db), 44000, 5)["claim"]
    real, calls = gateway.pay, []

    def paid_but_silent(*args):
        calls.append(args)
        real(*args)
        raise gateway.GatewayTimeout("no answer")
    monkeypatch.setattr(gateway, "pay", paid_but_silent)
    r = review(client, manager, claim["id"], "approve").json()
    assert r["status"] == "Paid" and len(calls) == 1 and ledger_rows(claim["claim_number"]) == 1
    attempts = detail(client, login, claim["id"])["payments"][0]["attempts"]
    assert [(a["action"], a["outcome"]) for a in attempts] == [("pay", "timeout"), ("receipt_check", "receipt_found")]


def test_timeout_before_anything_was_sent_retries_with_the_same_key(client, login, manager, db, monkeypatch):
    claim = new_claim(client, login, new_policy(db), 43500, 7)["claim"]
    real, keys = gateway.pay, []

    def lost_once(key, *args):
        keys.append(key)
        if len(keys) == 1:
            raise gateway.GatewayTimeout("connection lost")
        return real(key, *args)
    monkeypatch.setattr(gateway, "pay", lost_once)
    assert review(client, manager, claim["id"], "approve").json()["status"] == "Paid"
    assert len(keys) == 2 and len(set(keys)) == 1 and ledger_rows(claim["claim_number"]) == 1


def test_gateway_down_then_recovered_by_maintenance(client, login, manager, db, monkeypatch):
    policy = new_policy(db)
    claim = new_claim(client, login, policy, 43000, 9)["claim"]
    limit = db.execute("SELECT remaining_limit FROM policies WHERE id = %s", (policy["id"],)).fetchone()["remaining_limit"]
    real = gateway.pay

    def down(*_):
        raise gateway.GatewayTimeout("gateway down")
    monkeypatch.setattr(gateway, "pay", lambda *args: (real(*args), down())[1])  # the money goes out, no answer comes back
    monkeypatch.setattr(gateway, "receipt", down)
    r = review(client, manager, claim["id"], "approve").json()
    assert r["status"] == "Payment initiated" and r["payment"]["status"] == "initiated" and not r["payment"]["transaction_ref"]
    monkeypatch.undo()
    db.execute("UPDATE payments SET created_at = now() - interval '10 minutes' WHERE claim_id = %s", (claim["id"],))
    assert maintenance.recover_payments() == 1 and maintenance.recover_payments() == 0
    now = detail(client, login, claim["id"])
    assert now["claim"]["status"] == "Paid" and len(now["payments"]) == 1 and ledger_rows(claim["claim_number"]) == 1
    left = db.execute("SELECT remaining_limit FROM policies WHERE id = %s", (policy["id"],)).fetchone()["remaining_limit"]
    assert float(limit) - float(left) == now["payments"][0]["amount"]  # taken off once


def test_replaying_a_payment_never_pays_twice(client, login, manager, db):
    claim = new_claim(client, login, new_policy(db), 42500, 11)["claim"]
    db.execute("INSERT INTO decisions (claim_id, decided_by, user_id, outcome, approved_loss, reason) "
               "SELECT %s, 'manager', id, 'approved', 42500, 'test' FROM users WHERE email = 'manager@example.com'", (claim["id"],))
    db.execute("UPDATE claims SET status = 'Approved' WHERE id = %s", (claim["id"],))
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: client.post(f"/api/claims/{claim['id']}/pay", headers=manager), range(16)))
    assert {r.status_code for r in answers} == {200}
    assert len({r.json()["transaction_ref"] for r in answers if r.json()["transaction_ref"]}) == 1
    assert sum(not r.json()["already_paid"] and r.json()["status"] == "completed" for r in answers) == 1
    assert db.execute("SELECT count(*) AS n FROM payments WHERE claim_id = %s", (claim["id"],)).fetchone()["n"] == 1
    assert ledger_rows(claim["claim_number"]) == 1


def test_real_gateway_service_that_answers_too_late(client, login, manager, db, environment, tmp_path):
    """The payment service as its own process, set to answer after the caller has given up."""
    claim = new_claim(client, login, new_policy(db), 42200, 13)["claim"]
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "GATEWAY_SIMULATE": "timeout_after_payment", "PAYMENT_LEDGER_PATH": str(tmp_path / "ledger.sqlite"),
           "PAYMENT_TIMEOUT_SECONDS": "1", "SERVICE_KEY": "test-service-key"}
    process = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.services.payment_gateway:app", "--port", str(port), "--log-level", "warning"],
                               cwd=Path(__file__).resolve().parents[1], env=env)
    try:
        import httpx
        for _ in range(60):
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.25)
        url = f"http://127.0.0.1:{port}"
        assert httpx.post(f"{url}/payments", json={"key": "a" * 10, "amount": 5, "claim_number": "x"}).status_code == 401  # needs the key
        environment(PAYMENT_GATEWAY_URL=url, PAYMENT_TIMEOUT_SECONDS="1", SERVICE_KEY="test-service-key")
        r = review(client, manager, claim["id"], "approve").json()
        assert r["status"] == "Paid", r
        attempts = detail(client, login, claim["id"])["payments"][0]["attempts"]
        assert [(a["action"], a["outcome"]) for a in attempts] == [("pay", "timeout"), ("receipt_check", "receipt_found")]
    finally:
        process.terminate()
        process.wait(10)


# --- background jobs ---------------------------------------------------------------------------

def fresh_claim(client, login, db, amount: float, days: int) -> int:
    """A submitted claim whose automatic checks have not run."""
    policy = new_policy(db)
    accident = clock.today() - timedelta(days=days)
    original, jobs.run_with_retries = jobs.run_with_retries, lambda job_id: {}
    try:
        r = submit(client, login(policy["email"]), claim_form(policy, accident, amount), documents(policy, accident, amount))
    finally:
        jobs.run_with_retries = original
    return r.json()["id"]


def test_crashed_job_is_retried_and_succeeds(client, login, db, environment, monkeypatch):
    from app import workflow
    environment(JOB_RETRY_SECONDS="0")
    claim_id = fresh_claim(client, login, db, 5200, 15)
    real, crashes = workflow.run_claim_workflow, []

    def flaky(*args):
        if len(crashes) < 2:
            crashes.append(1)
            raise ConnectionError("database restarting")
        return real(*args)
    monkeypatch.setattr(workflow, "run_claim_workflow", flaky)
    job = db.execute("SELECT id FROM jobs WHERE claim_id = %s", (claim_id,)).fetchone()["id"]
    jobs.run_with_retries(job)
    row = db.execute("SELECT status, attempts FROM jobs WHERE id = %s", (job,)).fetchone()
    assert row == {"status": "succeeded", "attempts": 3}
    assert detail(client, login, claim_id)["claim"]["status"] not in ("Submitted", "Processing")


def test_job_that_keeps_failing_goes_to_a_person_and_can_be_restarted(client, login, manager, db, environment, monkeypatch):
    from app import workflow
    environment(JOB_RETRY_SECONDS="0")
    claim_id = fresh_claim(client, login, db, 5300, 17)

    def broken(*_):
        raise RuntimeError("model file damaged")
    monkeypatch.setattr(workflow, "run_claim_workflow", broken)
    job = db.execute("SELECT id FROM jobs WHERE claim_id = %s", (claim_id,)).fetchone()["id"]
    jobs.run_with_retries(job)
    claim = detail(client, login, claim_id)
    assert claim["claim"]["status"] == "Pending review" and claim["assigned_to"]
    assert any("automatic checks failed" in n["message"] for n in client.get("/api/notifications", headers=manager).json())
    listed = client.get("/api/admin/jobs?status=failed", headers=manager).json()["jobs"]
    assert next(j for j in listed if j["id"] == job)["last_error"] == "RuntimeError: model file damaged"
    monkeypatch.undo()
    assert client.post(f"/api/admin/jobs/{job}/retry", headers=login("customer@example.com")).status_code == 403
    assert client.post(f"/api/admin/jobs/{job}/retry", headers=manager).status_code == 200
    assert detail(client, login, claim_id)["fraud"]["score"] is not None


def test_job_lost_by_a_killed_worker_is_restarted(client, login, db):
    claim_id = fresh_claim(client, login, db, 5400, 19)
    db.execute("UPDATE jobs SET status = 'running', attempts = 1, started_at = now() - interval '2 hours' WHERE claim_id = %s", (claim_id,))
    db.execute("UPDATE claims SET status = 'Processing', status_since = now() - interval '2 hours' WHERE id = %s", (claim_id,))
    maintenance.restart_lost_jobs()                  # counts as a failed attempt, retried after a short wait
    db.execute("UPDATE jobs SET next_retry_at = now() - interval '5 minutes' WHERE claim_id = %s AND status = 'retrying'", (claim_id,))
    maintenance.restart_lost_jobs()
    assert db.execute("SELECT status FROM jobs WHERE claim_id = %s ORDER BY id DESC LIMIT 1", (claim_id,)).fetchone()["status"] == "succeeded"


# --- a fraud score for every claim ------------------------------------------------------------------

def test_fraud_service_down_means_review_and_the_score_follows(client, login, db, environment):
    environment(FRAUD_SERVICE_URL="http://127.0.0.1:9")  # nothing listens there
    claim = new_claim(client, login, new_policy(db), 3900, 6)
    assert claim["claim"]["status"] in ("Pending review", "Escalated") and claim["fraud"] is None  # never approved without the check
    rules = next(d for d in claim["decisions"] if d["rule_checks"])["rule_checks"]
    assert rules["availability"]["passed"] is False and rules["fraud"]["passed"] is None
    environment(FRAUD_SERVICE_URL="")
    maintenance.score_missing()
    assert detail(client, login, claim["claim"]["id"])["fraud"]["risk_level"] in ("Low", "Medium", "High")


def test_every_claim_gets_a_score_and_a_level_that_agree(client, manager, db):
    while maintenance.score_missing():
        pass
    rows = db.execute("SELECT c.claim_number, f.score, f.risk_level, f.model_version, f.indicators FROM claims c "
                      "LEFT JOIN fraud_scores f ON f.claim_id = c.id").fetchall()
    assert len(rows) > 21 and all(r["score"] is not None for r in rows), [r["claim_number"] for r in rows if r["score"] is None]
    for r in rows:
        assert r["risk_level"] == ("Low" if r["score"] < 30 else "Medium" if r["score"] < 60 else "High"), r
        assert r["model_version"].startswith("motor-xgb-") and len(r["indicators"]["features"]) == 27
    assert len({r["score"] for r in rows}) > len(rows) / 2  # real predictions, not one repeated value
    listed = client.get("/api/claims", headers=manager).json()
    assert all(c["fraud_risk"] and c["fraud_score"] is not None for c in listed)


def test_missing_checks_are_added_without_changing_any_decision(client, login, db, scenarios):
    """The past claims were loaded as finished: no policy check, no duplicate check, no summary."""
    def unchanged():
        return [db.execute(sql).fetchall() for sql in (
            "SELECT id, status, status_since, assigned_to FROM claims ORDER BY id", "SELECT * FROM decisions ORDER BY id",
            "SELECT * FROM payments ORDER BY id", "SELECT id, remaining_limit FROM policies ORDER BY id",
            "SELECT claim_id, score FROM fraud_scores ORDER BY claim_id", "SELECT count(*) AS n FROM notifications")]
    while maintenance.score_missing():
        pass
    before = unchanged()
    assert maintenance.complete_checks() >= 12 and maintenance.complete_checks() == 0
    assert unchanged() == before

    rows = db.execute("SELECT c.id, c.claim_number, c.status, c.policy_id, c.created_at, p.verdict, p.coverage_limit, d.matches, s.summary, "
                      "(SELECT reason_code FROM decisions x WHERE x.claim_id = c.id AND x.outcome = 'rejected' LIMIT 1) AS code "
                      "FROM claims c LEFT JOIN policy_checks p ON p.claim_id = c.id LEFT JOIN duplicate_checks d ON d.claim_id = c.id "
                      "LEFT JOIN claim_summaries s ON s.claim_id = c.id WHERE c.status NOT IN ('Submitted', 'Processing')").fetchall()
    assert all(r["verdict"] and r["matches"] and r["summary"]["summary"] for r in rows)
    past = [r for r in rows if r["created_at"] < min(x["created_at"] for x in rows if x["id"] == scenarios[1]["claim_id"])]
    assert len(past) >= 12
    for r in past:  # the check agrees with what a person decided at the time
        assert r["verdict"] == ("not_covered" if r["code"] == "not_covered" else "covered"), r["claim_number"]
    # A later claim copied this invoice: the genuine claim is not marked because of it
    original = next(r for r in rows if r["claim_number"] == scenarios[5]["expected"]["duplicate_of_claim"])
    assert original["matches"]["matches"] == []
    # The cover shown is what was left when the claim was made, not what is left today
    paid = db.execute("SELECT c.policy_id, p.amount, p.created_at FROM payments p JOIN claims c ON c.id = p.claim_id WHERE p.status = 'completed'").fetchall()
    left = {p["id"]: p["remaining_limit"] for p in db.execute("SELECT id, remaining_limit FROM policies").fetchall()}
    for r in past:
        later = sum(p["amount"] for p in paid if p["policy_id"] == r["policy_id"] and p["created_at"] >= r["created_at"])
        assert r["coverage_limit"] == left[r["policy_id"]] + later, r["claim_number"]


def test_a_claim_waiting_for_documents_shows_its_checks(client, login, db):
    policy, accident = new_policy(db), clock.today() - timedelta(days=4)
    files = documents(policy, accident, 8200)
    invoice = files.pop("repair_invoice")
    claim_id = submit(client, login(policy["email"]), claim_form(policy, accident, 8200), files).json()["id"]
    claim = detail(client, login, claim_id)
    assert claim["claim"]["status"] == "Awaiting documents"
    assert claim["policy_check"]["verdict"] == "covered" and claim["duplicate_check"]["is_clear"] and claim["fraud"]
    assert claim["summary"]["summary"]["missing_information"] == ["Missing document: repair invoice"]
    r = client.post(f"/api/claims/{claim_id}/documents", headers=login(policy["email"]), data={"doc_type": "repair_invoice"},
                    files={"file": ("repair_invoice.pdf", invoice, "application/pdf")})
    assert r.status_code == 201, r.text
    claim = detail(client, login, claim_id)
    assert claim["claim"]["status"] == "Paid" and claim["summary"]["summary"]["missing_information"] == []


def test_documents_change_the_score(client, login, db):
    """The same claim form with an honest and with a doctored invoice."""
    honest = new_claim(client, login, new_policy(db), 18000, 8)["fraud"]
    doctored = new_claim(client, login, new_policy(db), 18000, 10, invoice_total=26500, plate="MH14ZZ0001",
                         invoice_day=clock.today() - timedelta(days=16))["fraud"]
    assert doctored["score"] >= 60 > 30 > honest["score"], (honest["score"], doctored["score"])
    labels = " ".join(f["label"] for f in doctored["indicators"]["top_factors"])
    assert "invoice" in labels or "differs" in labels


# --- policy versions and endorsements -----------------------------------------------------------------

def test_wording_valid_on_the_loss_date_is_used(client, login, db):
    """Priya's policy of last year: a loss in 2025 is checked against version 1.0, a loss in 2026 against 2.0."""
    previous = db.execute("SELECT p.*, u.full_name, u.email FROM policies p JOIN users u ON u.id = p.customer_id "
                          "WHERE vehicle_reg_no = 'KA03MN6642' ORDER BY start_date LIMIT 1").fetchone()
    used = {}
    for loss in (date(2025, 12, 20), date(2026, 1, 10)):
        r = submit(client, login(previous["email"]), claim_form(previous, loss, 5100 + loss.day), documents(previous, loss, 5100 + loss.day))
        check = detail(client, login, r.json()["id"])["policy_check"]
        used[loss.year] = check["wording_version"]
        for clause in check["evidence"]["clauses"]:
            assert clause["version"] == check["wording_version"] and clause["clause"] and clause["page"] >= 1 and clause["text"]
    assert used == {2025: "1.0", 2026: "2.0"}


def test_policy_question_answers_from_the_version_of_that_day(client, manager):
    def ask(**extra):
        return client.post("/api/policy/ask", headers=manager, json={"question": "Are tyres covered? tyres and tubes", **extra}).json()
    old, new = ask(on_date="2025-06-01"), ask(on_date="2026-06-01")
    tyres = {name: next(c for c in a["citations"] if c["clause"] == "1.8") for name, a in (("old", old), ("new", new))}
    assert tyres["old"]["version"] == "1.0" and "in any event" in tyres["old"]["text"]
    assert tyres["new"]["version"] == "2.0" and "50 percent" in tyres["new"]["text"]


def test_endorsement_counts_only_from_its_start_date(client, login, db):
    """Engine protection that started 100 days ago covers a later loss, not an earlier one."""
    flood = "Car stalled while driving through a flooded underpass; water entered the engine."
    results = {}
    for days in (60, 130):
        claim = new_claim(client, login, new_policy(db, endorsement_days_ago=100), 39000 + days, days, form={"description": flood}, description=flood)
        results[days] = claim["policy_check"]
    assert results[60]["verdict"] == "covered" and [e["code"] for e in results[60]["endorsements"]] == ["ENG-PROTECT"]
    assert any(c["clause"] == "E.1" for c in results[60]["evidence"]["clauses"])
    assert results[130]["verdict"] == "not_covered" and results[130]["endorsements"] == []


def test_blocked_claims_cannot_be_paid_directly(db, scenarios):
    with pytest.raises(payments.PaymentError):
        from app.db import connect
        with connect() as conn:
            payments.begin(conn, scenarios[5]["claim_id"])
