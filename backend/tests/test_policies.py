"""
Customers and policies: only an admin adds them, the dates are safe, and everyone chooses their own password.
"""

from __future__ import annotations

from datetime import date, timedelta
from itertools import count

import psycopg
import pytest

from app import clock, policies, tools
from app.auth import create_token, User

from helpers import claim_form, detail, documents, new_claim, new_policy, submit

pytestmark = pytest.mark.integration

ADMIN, MANAGER = "admin@example.com", "manager@example.com"
FIRST, OWN = "Temporary@1", "MyOwn@Password1"
_numbers = count(1)


def day(offset: int) -> str:
    return (clock.today() + timedelta(days=offset)).isoformat()


def policy_form(**changes) -> dict:
    n = next(_numbers)
    return {"policy_type": "comprehensive", "vehicle_reg_no": f"ap 39-zz {n:04d}", "vehicle_make": "Tata", "vehicle_model": "Punch",
            "vehicle_year": 2024, "vehicle_category": "Utility", "start_date": day(0), "sum_insured": 700000, "deductible": 1000, **changes}


def add_customer(client, login, **policy_changes) -> dict:
    n = next(_numbers)
    form = policy_form(**policy_changes)
    r = client.post("/api/admin/users", headers=login(ADMIN), json={
        "full_name": f"Kavya Newcomer{n}", "email": f"Kavya{n}@Example.com", "role": "customer", "password": FIRST, "policy": form})
    assert r.status_code == 201, r.text
    return {"id": r.json()["id"], "email": f"kavya{n}@example.com", "policy": r.json()["policy"], "form": form}


def add_policy(client, login, customer_id: int, **changes):
    return client.post(f"/api/admin/users/{customer_id}/policies", headers=login(ADMIN), json=policy_form(**changes))


def listed(client, login, customer_id: int) -> list[dict]:
    r = client.get(f"/api/admin/users/{customer_id}/policies", headers=login(ADMIN))
    assert r.status_code == 200, r.text
    return r.json()


def correct(client, login, policy_id: int, start: str, reason: str = "Typing mistake in the start date"):
    return client.post(f"/api/admin/policies/{policy_id}/dates", headers=login(ADMIN), json={"start_date": start, "reason": reason})


def bearer(client, email: str, password: str) -> dict:
    r = client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


# --- Adding a customer -------------------------------------------------------------

def test_admin_adds_a_customer_with_a_policy(client, login, db):
    c = add_customer(client, login, engine_protection=True)
    row = db.execute("SELECT p.*, u.tenant_id AS customer_tenant FROM policies p JOIN users u ON u.id = p.customer_id WHERE customer_id = %s",
                     (c["id"],)).fetchone()
    assert row["start_date"] == clock.today() and row["end_date"] == policies.end_of_term(clock.today())
    assert row["vehicle_reg_no"] == c["form"]["vehicle_reg_no"].upper().replace(" ", "").replace("-", "")
    assert row["policy_number"] == f"MOT-{clock.today().year}-{row['id']:06d}" and row["remaining_limit"] == row["sum_insured"]
    assert row["tenant_id"] == row["customer_tenant"]
    assert db.execute("SELECT code, effective_from FROM policy_endorsements WHERE policy_id = %s", (row["id"],)).fetchone() == \
        {"code": "ENG-PROTECT", "effective_from": clock.today()}
    note = db.execute("SELECT message FROM notifications WHERE user_id = %s", (c["id"],)).fetchone()["message"]
    assert f"{row['start_date']:%d/%m/%Y} to {row['end_date']:%d/%m/%Y}" in note and "contact your insurer" in note
    log = next(a for a in client.get("/api/admin/audit?action=policy_added", headers=login(MANAGER)).json() if a["entity_id"] == row["id"])
    assert log["actor"] == ADMIN and log["after"]["end_date"] == row["end_date"].isoformat()


def test_a_customer_is_never_saved_without_a_policy(client, login, db):
    person = {"full_name": "Half Saved", "email": "half.saved@example.com", "role": "customer", "password": FIRST}
    assert client.post("/api/admin/users", headers=login(ADMIN), json=person).status_code == 422
    broken = {**person, "policy": policy_form(vehicle_reg_no="not a number")}
    r = client.post("/api/admin/users", headers=login(ADMIN), json=broken)
    assert r.status_code == 422 and "registration certificate" in r.json()["detail"]
    assert not db.execute("SELECT 1 FROM users WHERE email = %s", (person["email"],)).fetchone()
    staff = {**person, "role": "approver", "approval_limit": 1000, "policy": policy_form()}
    assert client.post("/api/admin/users", headers=login(ADMIN), json=staff).status_code == 422


@pytest.mark.parametrize("changes, text", [
    ({"vehicle_make": " "}, "make"), ({"vehicle_year": None}, "year"), ({"vehicle_year": 1900}, "Year"),
    ({"deductible": 700000}, "deductible"), ({"sum_insured": 0}, "sum_insured"), ({"policy_type": "life"}, "policy_type"),
    ({"start_date": None}, "start date"),
])
def test_wrong_details_are_refused(client, login, db, changes, text):
    customer = new_policy(db)["customer_id"]
    r = add_policy(client, login, customer, **changes)
    assert r.status_code == 422 and text in r.text


# --- Only an admin ------------------------------------------------------------------

def test_only_an_admin_adds_customers_and_policies(client, login, db):
    policy = new_policy(db)
    for email in (policy["email"], "approver@example.com", MANAGER):
        me = login(email)
        person = {"full_name": "Nobody", "email": "nobody@example.com", "role": "customer", "password": FIRST, "policy": policy_form()}
        assert client.post("/api/admin/users", headers=me, json=person).status_code == 403
        assert client.get(f"/api/admin/users/{policy['customer_id']}/policies", headers=me).status_code == 403
        assert client.post(f"/api/admin/users/{policy['customer_id']}/policies", headers=me, json=policy_form()).status_code == 403
        assert client.post(f"/api/admin/policies/{policy['id']}/dates", headers=me,
                           json={"start_date": day(0), "reason": "I want it"}).status_code == 403
    for email in (policy["email"], "approver@example.com", ADMIN):  # and only a manager decides a correction
        assert client.get("/api/policy-date-changes", headers=login(email)).status_code == 403
        assert client.post("/api/policy-date-changes/1", headers=login(email), json={"agree": True}).status_code == 403


def test_the_database_refuses_it_too(db):
    """Even if a route forgot to check the role."""
    policy = new_policy(db)
    people = {r["email"]: r for r in db.execute("SELECT id, email, role, tenant_id FROM users").fetchall()}
    for email in (policy["email"], MANAGER):
        me = people[email]
        db.execute("SELECT set_config('app.tenant_id', %s, false), set_config('app.user_id', %s, false), set_config('app.customer_id', %s, false)",
                   (str(me["tenant_id"]), str(me["id"]), str(me["id"]) if me["role"] == "customer" else ""))
        db.execute("SET ROLE claims_app")
        for statement, values in (
            ("INSERT INTO policies (policy_number, customer_id, policy_type, vehicle_reg_no, start_date, end_date, sum_insured, remaining_limit) "
             "VALUES ('MOT-FAKE', %s, 'comprehensive', 'TS01AA0001', now(), now(), 1, 1)", (policy["customer_id"],)),
            ("INSERT INTO policy_endorsements (policy_id, code, effective_from) VALUES (%s, 'ENG-PROTECT', now())", (policy["id"],)),
            ("INSERT INTO users (full_name, email, password_hash, role, tenant_id) VALUES ('X', 'x@example.com', 'x', 'customer', %s)",
             (me["tenant_id"],)),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(statement, values)
        if me["role"] == "customer":
            assert db.execute("UPDATE policies SET remaining_limit = 99999999").rowcount == 0
            assert db.execute("UPDATE policy_endorsements SET effective_from = '2000-01-01'").rowcount == 0
        db.execute("RESET ROLE")


def test_an_admin_cannot_reach_another_insurers_customers(client, login, db):
    db.execute("INSERT INTO users (full_name, email, password_hash, role, tenant_id) SELECT 'Other Admin', 'admin@northstar.example.com', "
               "crypt('Demo@1234', gen_salt('bf', 4)), 'admin', id FROM tenants WHERE code = 'northstar'")
    ours, theirs = new_policy(db), login("admin@northstar.example.com")
    assert client.get(f"/api/admin/users/{ours['customer_id']}/policies", headers=theirs).status_code == 404
    assert client.post(f"/api/admin/users/{ours['customer_id']}/policies", headers=theirs, json=policy_form()).status_code == 404
    assert client.post(f"/api/admin/policies/{ours['id']}/dates", headers=theirs,
                       json={"start_date": day(0), "reason": "Not my policy"}).status_code == 404
    person = {"full_name": "Their Customer", "email": "their.customer@example.com", "role": "customer", "password": FIRST, "policy": policy_form()}
    new = client.post("/api/admin/users", headers=theirs, json=person).json()
    assert db.execute("SELECT DISTINCT t.code FROM tenants t JOIN users u ON u.tenant_id = t.id JOIN policies p ON p.tenant_id = t.id "
                      "AND p.customer_id = u.id WHERE u.id = %s", (new["id"],)).fetchall() == [{"code": "northstar"}]


# --- The first password ---------------------------------------------------------------

def test_new_users_choose_their_own_password(client, login):
    c = add_customer(client, login)
    r = client.post("/api/auth/login", json={"email": c["email"], "password": FIRST})
    assert r.json()["user"]["must_change_password"] is True
    first, token = {"Authorization": f"Bearer {r.json()['token']}"}, r.json()["token"]
    for path in ("/claims", "/policies", "/notifications"):  # nothing opens before that
        assert client.get(f"/api{path}", headers=first).status_code == 403
    with pytest.raises(PermissionError, match="password"):
        tools.claims_my_overview(token)
    assert client.get("/api/auth/me", headers=first).json()["must_change_password"] is True

    def change(current, new):
        return client.post("/api/auth/password", headers=first, json={"current_password": current, "new_password": new})
    assert change("wrong", OWN).status_code == 422 and change(FIRST, FIRST).status_code == 422 and change(FIRST, "short").status_code == 422
    r = change(FIRST, OWN)
    assert r.status_code == 200 and r.json()["user"]["must_change_password"] is False
    mine = {"Authorization": f"Bearer {r.json()['token']}"}
    assert [p["status"] for p in client.get("/api/policies", headers=mine).json()] == ["active"]
    assert client.post("/api/auth/login", json={"email": c["email"], "password": FIRST}).status_code == 401
    assert bearer(client, c["email"], OWN)
    people = client.get("/api/admin/users", headers=login(ADMIN)).json()
    assert next(u for u in people if u["id"] == c["id"])["active_policies"] == 1


def test_logins_from_before_a_password_change_end(client, db):
    user = db.execute("SELECT * FROM users WHERE id = %s", (new_policy(db)["customer_id"],)).fetchone()
    old = {"Authorization": f"Bearer {create_token(User(user['id'], 'customer', user['email'], user['full_name'], tenant_id=user['tenant_id']))}"}
    assert client.get("/api/claims", headers=old).status_code == 200
    db.execute("UPDATE users SET password_changed_at = now() + interval '2 seconds' WHERE id = %s", (user["id"],))
    assert client.get("/api/claims", headers=old).status_code == 401


# --- Dates ------------------------------------------------------------------------------

def test_start_date_is_checked(client, login, db):
    customer = new_policy(db)["customer_id"]
    assert "reason" in add_policy(client, login, customer, start_date=day(-10)).json()["detail"]
    r = add_policy(client, login, customer, start_date=day(-10), reason="Paper policy sold at the branch")
    assert r.status_code == 201
    log = client.get("/api/admin/audit?action=policy_added", headers=login(MANAGER)).json()[0]
    assert log["entity_id"] == r.json()["id"] and log["reason"] == "Paper policy sold at the branch"
    r = add_policy(client, login, customer, start_date=day(-400), reason="Paper policy sold at the branch")
    assert r.status_code == 422 and "ended on" in r.json()["detail"]
    r = add_policy(client, login, customer, start_date=day(365))
    assert r.status_code == 422 and "check the year" in r.json()["detail"]
    r = add_policy(client, login, customer, start_date=day(30))
    assert r.status_code == 201 and listed(client, login, customer)[-1]["status"] in ("active", "upcoming")
    assert {p["status"] for p in listed(client, login, customer)} == {"active", "upcoming"}


def test_one_vehicle_has_one_policy_of_a_type_at_a_time(client, login, db):
    mine, other = new_policy(db), new_policy(db)  # 300 days old: 65 days to go
    written_differently = f"{mine['vehicle_reg_no'][:4]} {mine['vehicle_reg_no'][4:]}".lower()
    for customer in (mine["customer_id"], other["customer_id"]):
        r = add_policy(client, login, customer, vehicle_reg_no=written_differently)
        assert r.status_code == 409 and mine["policy_number"] in r.json()["detail"]
    assert add_policy(client, login, mine["customer_id"], vehicle_reg_no=written_differently, policy_type="third_party").status_code == 201
    last_day = (mine["end_date"] - clock.today()).days
    assert add_policy(client, login, mine["customer_id"], vehicle_reg_no=mine["vehicle_reg_no"], start_date=day(last_day)).status_code == 409
    assert add_policy(client, login, mine["customer_id"], vehicle_reg_no=mine["vehicle_reg_no"], start_date=day(last_day + 1)).status_code == 201


def test_renewal_starts_when_the_old_policy_ends(client, login, db):
    running, ended = new_policy(db), new_policy(db, started_days_ago=400)
    terms = {"policy_type": "comprehensive", "sum_insured": 600000, "deductible": 1500}

    def renew(policy, **confirmed):
        return client.post(f"/api/admin/users/{policy['customer_id']}/policies", headers=login(ADMIN),
                           json={**terms, "renews": policy["id"], **confirmed})
    stale = renew(running, start_date=day(-200))  # the admin confirmed dates that are no longer right
    assert stale.status_code == 409 and "check the dates again" in stale.json()["detail"]
    new = renew(running).json()
    assert new["start_date"] == (running["end_date"] + timedelta(days=1)).isoformat()
    first, second = sorted(listed(client, login, running["customer_id"]), key=lambda p: p["start_date"])
    assert (first["status"], second["status"]) == ("active", "upcoming")
    assert all(first[k] == second[k] for k in ("vehicle_reg_no", "vehicle_make", "vehicle_model", "vehicle_year"))
    assert renew(running).status_code == 409  # not twice
    assert renew(ended).json()["start_date"] == day(0)  # no cover for the days in between
    strangers = client.post(f"/api/admin/users/{ended['customer_id']}/policies", headers=login(ADMIN), json={**terms, "renews": running["id"]})
    assert strangers.status_code == 404


def test_status_changes_by_itself_when_the_end_date_passes(client, login, db):
    policy = new_policy(db)
    me, token = login(policy["email"]), login(policy["email"])["Authorization"].split()[1]
    claim = submit(client, me, claim_form(policy, clock.today() - timedelta(days=3), 5000)).json()["id"]

    def seen() -> set[str]:
        return {client.get("/api/policies", headers=me).json()[0]["status"], listed(client, login, policy["customer_id"])[0]["status"],
                detail(client, login, claim)["policy"]["status"], tools.claims_my_overview(token)["policies"][0]["status"]}

    def ends(offset: int) -> None:  # only the date changes; nobody touches the status column
        db.execute("UPDATE policies SET end_date = %s WHERE id = %s", (day(offset), policy["id"]))
    ends(0)
    assert seen() == {"active"}  # the last day is still covered
    ends(-1)
    assert seen() == {"expired"}
    assert db.execute("SELECT status FROM policies WHERE id = %s", (policy["id"],)).fetchone()["status"] == "active"


# --- Correcting the dates ----------------------------------------------------------------

def test_dates_without_a_claim_are_corrected_at_once(client, login, db):
    c = add_customer(client, login, engine_protection=True)
    policy = c["policy"]["id"]
    assert correct(client, login, policy, day(3), "bad").status_code == 422  # a reason is needed
    assert correct(client, login, policy, day(0)).status_code == 422       # nothing changes
    assert correct(client, login, policy, day(200)).status_code == 422     # wrong year?
    assert correct(client, login, policy, day(-400)).status_code == 422    # over before it was entered
    r = correct(client, login, policy, day(-30))
    assert r.json() == {"status": "applied", "start_date": day(-30), "end_date": policies.end_of_term(date.fromisoformat(day(-30))).isoformat()}
    assert db.execute("SELECT effective_from FROM policy_endorsements WHERE policy_id = %s", (policy,)).fetchone()["effective_from"].isoformat() == day(-30)
    log = client.get("/api/admin/audit?action=policy_dates_corrected", headers=login(MANAGER)).json()[0]
    assert log["before"]["start_date"] == day(0) and log["after"]["start_date"] == day(-30) and log["reason"] == "Typing mistake in the start date"
    assert "corrected" in db.execute("SELECT message FROM notifications WHERE user_id = %s ORDER BY id DESC LIMIT 1", (c["id"],)).fetchone()["message"]


def test_dates_of_a_policy_with_a_claim_need_a_manager(client, login, db):
    policy = new_policy(db, started_days_ago=3)  # the admin typed the wrong month: the accident was 5 days ago
    claim = new_claim(client, login, policy, 9000, days_ago=5)
    assert claim["claim"]["status"] == "Pending review" and claim["policy_check"]["policy_active"] is False

    r = correct(client, login, policy["id"], day(-33))
    assert r.json()["status"] == "waiting"
    assert db.execute("SELECT start_date FROM policies WHERE id = %s", (policy["id"],)).fetchone()["start_date"] == policy["start_date"]
    assert correct(client, login, policy["id"], day(-34)).status_code == 409  # one at a time
    assert listed(client, login, policy["customer_id"])[0]["waiting_change"]["start_date"] == day(-33)

    change = next(c for c in client.get("/api/policy-date-changes", headers=login(MANAGER)).json() if c["policy_number"] == policy["policy_number"])
    assert change["claims"][0]["claim_number"] == claim["claim"]["claim_number"] and change["requested_by"] == "Demo Admin"

    def decide(**body):
        return client.post(f"/api/policy-date-changes/{change['id']}", headers=login(MANAGER), json=body)
    assert decide(agree=False).status_code == 422  # declining needs a reason
    assert decide(agree=True).json() == {"status": "applied", "claims_checked_again": 1}
    assert decide(agree=True).status_code == 409

    after = detail(client, login, claim["claim"]["id"])
    assert after["policy"]["start_date"] == day(-33) and after["policy_check"]["policy_active"] is True
    last = after["decisions"][-1]  # in force now, but a person still decides: the dates changed after the accident
    assert last["outcome"] == "human_review" and last["rule_checks"]["policy_valid"]["passed"] is True
    assert last["rule_checks"]["policy_timing"]["passed"] is False
    assert not db.execute("SELECT 1 FROM payments WHERE claim_id = %s", (claim["claim"]["id"],)).fetchone()


def test_a_manager_can_decline_a_correction(client, login, db):
    policy = new_policy(db)
    new_claim(client, login, policy, 60000)
    correct(client, login, policy["id"], day(-290))
    change = next(c for c in client.get("/api/policy-date-changes", headers=login(MANAGER)).json() if c["policy_number"] == policy["policy_number"])
    r = client.post(f"/api/policy-date-changes/{change['id']}", headers=login(MANAGER), json={"agree": False, "reason": "The certificate shows the old date"})
    assert r.json()["status"] == "declined"
    row = listed(client, login, policy["customer_id"])[0]
    assert row["start_date"] == policy["start_date"].isoformat() and row["waiting_change"] is None
    admin = db.execute("SELECT message FROM notifications n JOIN users u ON u.id = n.user_id WHERE u.email = %s ORDER BY n.id DESC LIMIT 1", (ADMIN,)).fetchone()
    assert "declined" in admin["message"] and "certificate" in admin["message"]


# --- A policy entered after the accident ------------------------------------------------------

def test_cover_bought_after_a_crash_is_never_approved_automatically(client, login, db):
    amount, accident = 9000, clock.today() - timedelta(days=2)
    c = add_customer(client, login, start_date=day(-30), reason="Paper policy sold at the branch")
    first = bearer(client, c["email"], FIRST)
    token = client.post("/api/auth/password", headers=first, json={"current_password": FIRST, "new_password": OWN}).json()["token"]
    policy = db.execute("SELECT p.*, u.full_name, u.email FROM policies p JOIN users u ON u.id = p.customer_id WHERE p.id = %s",
                        (c["policy"]["id"],)).fetchone()
    r = submit(client, {"Authorization": f"Bearer {token}"}, claim_form(policy, accident, amount), documents(policy, accident, amount))
    late = detail(client, login, r.json()["id"])
    assert late["claim"]["status"] == "Pending review"
    assert late["policy_check"]["policy_active"] is True and late["policy_check"]["covered"] is True
    assert "policy_timing" in [k for k, v in late["decisions"][-1]["rule_checks"].items() if v["passed"] is False]

    in_time = new_claim(client, login, new_policy(db), amount, days_ago=2)  # the same claim on a policy entered long before
    assert in_time["decisions"][0]["outcome"] == "auto_approved" and in_time["claim"]["status"] == "Paid"
