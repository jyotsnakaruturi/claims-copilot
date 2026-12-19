"""
Security tests: customers and insurers never see each other's claims, files, reports or audit trail.
The second insurer (Northstar) comes from the seed data. Checked twice: through the API, and directly in PostgreSQL.
"""

from __future__ import annotations

import psycopg
import pytest

pytestmark = pytest.mark.integration

OTHER_MANAGER, OTHER_CUSTOMER = "manager@northstar.example.com", "customer@northstar.example.com"


@pytest.fixture(scope="module")
def ours(client, login):
    """One claim of the first insurer with a document."""
    claim = next(c for c in client.get("/api/claims", headers=login("manager@example.com")).json() if c["customer_name"] == "Ravi Kumar")
    doc = client.get(f"/api/claims/{claim['id']}", headers=login("manager@example.com")).json()["documents"][0]
    return {"claim": claim["id"], "number": claim["claim_number"], "document": doc["id"]}


@pytest.mark.parametrize("email", ["customer@example.com", OTHER_CUSTOMER, OTHER_MANAGER])
def test_someone_elses_claim_looks_like_it_does_not_exist(client, login, ours, email):
    me = login(email)
    assert client.get(f"/api/claims/{ours['claim']}", headers=me).status_code == 404
    assert client.get(f"/api/documents/{ours['document']}/file", headers=me).status_code == 404
    assert client.get(f"/api/documents/{ours['document']}/pages/1", headers=me).status_code == 404
    assert ours["number"] not in client.get("/api/claims", headers=me).text


def test_other_insurers_manager_cannot_act_on_our_claim(client, login, ours):
    me = login(OTHER_MANAGER)
    claim, why = f"/api/claims/{ours['claim']}", "a good enough reason"
    for path, body in ((f"{claim}/review", {"action": "approve"}), (f"{claim}/assign", {"to_user": 1, "reason": why}),
                       (f"{claim}/reopen", {"reason": why}), (f"{claim}/pay", None), (f"{claim}/reprocess", None),
                       (f"{claim}/duplicates", {"match_key": "x", "status": "cleared", "reason": why})):
        assert client.post(path, headers=me, json=body).status_code == 404, path
    assert client.patch(f"/api/documents/{ours['document']}/fields", headers=me, json={"fields": {"total": 1}}).status_code == 404
    bulk = client.post("/api/claims/bulk-assign", headers=me, json={"claim_ids": [ours["claim"]], "to_user": 999999, "reason": why})
    assert bulk.status_code == 422


def test_reports_export_audit_and_staff_lists_are_per_insurer(client, login):
    ours, theirs = login("manager@example.com"), login(OTHER_MANAGER)
    assert client.get("/api/reports/summary", headers=theirs).json()["totals"]["claims"] == 1
    assert client.get("/api/reports/summary", headers=ours).json()["totals"]["claims"] >= 20
    assert len(client.get("/api/reports/claims.csv", headers=theirs).text.strip().splitlines()) == 2  # header + 1 claim
    assert {r["full_name"] for r in client.get("/api/reviewers", headers=theirs).json()} == {"Nisha Varma"}
    assert "Nisha Varma" not in client.get("/api/reviewers", headers=ours).text
    audit = client.get("/api/admin/audit?limit=1000", headers=theirs).json()
    assert audit and not any("@example.com" in a["actor"] for a in audit)
    assert "northstar" not in client.get("/api/admin/audit?limit=1000", headers=ours).text


def test_assistant_tools_only_return_the_callers_claims(client, login, ours):
    from app import tools
    token = login(OTHER_CUSTOMER)["Authorization"].split()[1]
    assert len(tools.claims_my_overview(token)["claims"]) == 1
    for call in (tools.claims_get, tools.payment_get, tools.document_list, tools.policy_get):
        with pytest.raises(ValueError, match="not found"):
            call(token, ours["claim"])


def as_role(db, tenant: str, customer_email: str | None = None) -> None:
    """Puts the connection in the state every API request runs in (db.scope)."""
    row = db.execute("SELECT t.id AS tenant, (SELECT id FROM users WHERE email = %s) AS customer FROM tenants t WHERE code = %s",
                     (customer_email, tenant)).fetchone()
    person = str(row["customer"] or "")
    db.execute("SELECT set_config('app.tenant_id', %s, false), set_config('app.user_id', %s, false), set_config('app.customer_id', %s, false)",
               (str(row["tenant"]), person, person))
    db.execute("SET ROLE claims_app")


def test_database_hides_rows_even_without_a_where_clause(db):
    everything = db.execute("SELECT count(*) AS n FROM claims").fetchone()["n"]
    as_role(db, "northstar")
    assert db.execute("SELECT count(*) AS n FROM claims").fetchone()["n"] == 1
    for table in ("claim_documents", "extracted_fields", "payments", "decisions", "policies", "policy_endorsements"):
        rows = db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
        db.execute("RESET ROLE")
        total = db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]
        db.execute("SET ROLE claims_app")
        assert rows < total, table
    db.execute("RESET ROLE")
    as_role(db, "demo", "customer@example.com")
    own = db.execute("SELECT count(*) AS n, count(DISTINCT customer_id) AS people FROM claims").fetchone()
    assert 0 < own["n"] < everything and own["people"] == 1
    assert db.execute("SELECT count(*) AS n FROM audit_logs").fetchone()["n"] == 0  # customers never read the audit trail
    assert db.execute("SELECT count(*) AS n FROM users WHERE role = 'customer'").fetchone()["n"] == 1


def test_database_refuses_writes_across_insurers(db):
    theirs = db.execute("SELECT id FROM tenants WHERE code = 'northstar'").fetchone()["id"]
    outsider = db.execute("SELECT id FROM users WHERE email = %s", (OTHER_MANAGER,)).fetchone()["id"]
    claim = db.execute("SELECT id FROM claims WHERE tenant_id <> %s LIMIT 1", (theirs,)).fetchone()["id"]
    with pytest.raises(psycopg.errors.ForeignKeyViolation):  # a reviewer of another insurer, even with full access
        db.execute("UPDATE claims SET assigned_to = %s WHERE id = %s", (outsider, claim))
    as_role(db, "northstar")
    assert db.execute("UPDATE claims SET status = 'Paid' WHERE id = %s", (claim,)).rowcount == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("INSERT INTO tenants (code, name) VALUES ('evil', 'Evil')")
    db.execute("RESET ROLE")
    as_role(db, "demo", "customer@example.com")
    assert db.execute("UPDATE users SET role = 'admin'").rowcount == 0  # a customer cannot change any account


def test_audit_trail_cannot_be_changed(db):
    for statement in ("UPDATE audit_logs SET actor = 'nobody'", "DELETE FROM audit_logs"):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            db.execute(statement)


def test_files_are_stored_per_insurer(db):
    keys = db.execute("SELECT DISTINCT t.code, split_part(d.object_key, '/', 2) AS folder FROM claim_documents d "
                      "JOIN claims c ON c.id = d.claim_id JOIN tenants t ON t.id = c.tenant_id WHERE d.object_key LIKE 'tenants/%'").fetchall()
    assert {k["code"] for k in keys} == {"demo", "northstar"} and all(k["code"] == k["folder"] for k in keys)


def test_new_customers_choose_their_insurer(client, db):
    codes = {i["code"] for i in client.get("/api/auth/insurers").json()}
    assert codes == {"demo", "northstar"}
    person = {"full_name": "New Person", "email": "new.person@example.com", "password": "Secret@12345"}
    assert client.post("/api/auth/register", json=person).status_code == 422  # two insurers: the choice is needed
    r = client.post("/api/auth/register", json={**person, "insurer": "northstar"})
    assert r.status_code == 201
    row = db.execute("SELECT t.code, u.role FROM users u JOIN tenants t ON t.id = u.tenant_id WHERE u.email = %s", (person["email"],)).fetchone()
    assert row == {"code": "northstar", "role": "customer"}


def test_add_another_insurer(db):
    import create_insurer
    with db.transaction(force_rollback=True):  # nothing stays behind for the other tests
        tenant = create_insurer.create(db, "westwind", "Westwind Motor", "Admin@westwind.example.com", "First Admin", "Secret@12345")
        row = db.execute("SELECT tenant_id, role, email FROM users WHERE email = 'admin@westwind.example.com'").fetchone()
        assert row == {"tenant_id": tenant, "role": "admin", "email": "admin@westwind.example.com"}
        for code, email in (("demo", "x@westwind.example.com"), ("other", "manager@example.com")):
            with pytest.raises(ValueError, match="already"):
                create_insurer.create(db, code, "Name", email, "Name", "Secret@12345")


def test_tokens_cannot_be_forged_or_reused_after_deactivation(client, login, db):
    import jwt
    from app.auth import create_token, system_token, User
    fake = jwt.encode({"sub": "1", "role": "manager", "email": "x", "name": "x", "exp": 4102444800}, "another-secret" * 3, algorithm="HS256")
    for token in (fake, "not-a-token"):
        assert client.get("/api/claims", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    assert client.get("/api/claims", headers={"Authorization": f"Bearer {system_token()}"}).status_code == 403
    # The role comes from the database, not from the token
    customer = db.execute("SELECT * FROM users WHERE email = 'meera.iyer@example.com'").fetchone()
    raised = create_token(User(customer["id"], "admin", customer["email"], customer["full_name"], tenant_id=customer["tenant_id"]))
    assert client.get("/api/admin/users", headers={"Authorization": f"Bearer {raised}"}).status_code == 403
    db.execute("UPDATE users SET is_active = FALSE WHERE id = %s", (customer["id"],))
    assert client.get("/api/claims", headers={"Authorization": f"Bearer {raised}"}).status_code == 401
    db.execute("UPDATE users SET is_active = TRUE WHERE id = %s", (customer["id"],))


def test_failed_logins_are_recorded(client, login):
    client.post("/api/auth/login", json={"email": "manager@example.com", "password": "wrong"})
    rows = client.get("/api/admin/audit?action=login_failed", headers=login("manager@example.com")).json()
    assert any(r["actor"] == "manager@example.com" for r in rows)
