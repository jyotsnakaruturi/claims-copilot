"""
Customers and their policies.

Only an admin adds a customer, a policy or a correction of policy dates. A manager only answers one question: may the
dates of a policy that already has a claim be corrected? So nobody can both create a policy and approve a claim on it.
The same rule is in the database (migration 004).
"""

from __future__ import annotations

from datetime import date
from typing import Literal

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import policies
from ..auth import User, require_roles
from ..db import get_db
from ..events import clean
from ..jobs import create_job, start_job

router = APIRouter(tags=["policies"])


class PolicyIn(BaseModel):
    """The end date, the policy number, the remaining limit and the status are worked out, never typed."""
    policy_type: Literal[policies.TYPES]
    vehicle_reg_no: str = Field(default="", max_length=20)
    vehicle_make: str = Field(default="", max_length=60)
    vehicle_model: str = Field(default="", max_length=60)
    vehicle_year: int | None = None
    vehicle_category: Literal[policies.CATEGORIES] | None = None
    start_date: date | None = None
    sum_insured: float = Field(gt=0, le=100_000_000)
    deductible: float = Field(ge=0, le=100_000_000)
    engine_protection: bool = False
    reason: str | None = Field(default=None, max_length=1000)  # needed when the start date is in the past
    renews: int | None = None  # id of the old policy: vehicle and start date come from it


class DatesIn(BaseModel):
    start_date: date
    reason: str = Field(min_length=5, max_length=1000)


class DatesDecisionIn(BaseModel):
    agree: bool
    reason: str | None = Field(default=None, max_length=1000)


def add_policy(conn: psycopg.Connection, customer_id: int, body: PolicyIn, user: User) -> dict:
    if not body.renews:
        missing = [label for value, label in ((body.vehicle_make.strip(), "make"), (body.vehicle_model.strip(), "model"),
                                              (body.vehicle_year, "year"), (body.vehicle_category, "category")) if not value]
        if missing:
            raise HTTPException(422, f"Vehicle: please enter the {', '.join(missing)}")
    try:
        policy = policies.add(conn, customer_id, {**body.model_dump(), "vehicle_make": body.vehicle_make.strip(),
                                                  "vehicle_model": body.vehicle_model.strip()}, user)
    except policies.PolicyError as e:
        raise HTTPException(e.status, str(e)) from e
    return clean({k: policy[k] for k in ("id", "policy_number", "start_date", "end_date")})


@router.get("/policies")
def my_policies(user: User = Depends(require_roles("customer")), conn: psycopg.Connection = Depends(get_db)):
    rows = conn.execute("SELECT id, policy_number, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, "
                        "vehicle_year, vehicle_category, start_date, end_date, status, sum_insured, deductible, remaining_limit "
                        "FROM policies WHERE customer_id = %s", (user.id,)).fetchall()
    return clean(policies.with_status(rows))


@router.get("/admin/users/{user_id}/policies")
def customer_policies(user_id: int, user: User = Depends(require_roles("admin")), conn: psycopg.Connection = Depends(get_db)):
    if not conn.execute("SELECT 1 FROM users WHERE id = %s AND role = 'customer'", (user_id,)).fetchone():
        raise HTTPException(404, "Customer not found")
    rows = conn.execute(
        "SELECT p.id, p.policy_number, p.policy_type, p.vehicle_reg_no, p.vehicle_make, p.vehicle_model, p.vehicle_year, "
        "p.vehicle_category, p.start_date, p.end_date, p.status, p.sum_insured, p.deductible, p.remaining_limit, p.created_at, "
        "(SELECT count(*) FROM claims c WHERE c.policy_id = p.id) AS claims, "
        "EXISTS (SELECT 1 FROM policy_endorsements e WHERE e.policy_id = p.id AND e.code = %s) AS engine_protection, "
        "(SELECT jsonb_build_object('start_date', d.new_start, 'end_date', d.new_end, 'reason', d.reason) FROM policy_date_changes d "
        " WHERE d.policy_id = p.id AND d.status = 'waiting') AS waiting_change "
        "FROM policies p WHERE p.customer_id = %s", (policies.ENGINE_PROTECTION, user_id)).fetchall()
    return clean(policies.with_status(rows))


@router.post("/admin/users/{user_id}/policies", status_code=201)
def add_customer_policy(user_id: int, body: PolicyIn, user: User = Depends(require_roles("admin")),
                        conn: psycopg.Connection = Depends(get_db)):
    return add_policy(conn, user_id, body, user)


@router.post("/admin/policies/{policy_id}/dates")
def correct_policy_dates(policy_id: int, body: DatesIn, user: User = Depends(require_roles("admin")),
                         conn: psycopg.Connection = Depends(get_db)):
    try:
        return clean(policies.correct_dates(conn, policy_id, body.start_date, body.reason.strip(), user))
    except policies.PolicyError as e:
        raise HTTPException(e.status, str(e)) from e


@router.get("/policy-date-changes")
def waiting_date_changes(user: User = Depends(require_roles("manager")), conn: psycopg.Connection = Depends(get_db)):
    return clean(conn.execute(
        "SELECT d.id, d.old_start, d.old_end, d.new_start, d.new_end, d.reason, d.created_at, p.policy_number, p.vehicle_reg_no, "
        "c.full_name AS customer_name, a.full_name AS requested_by, "
        "(SELECT coalesce(jsonb_agg(jsonb_build_object('id', cl.id, 'claim_number', cl.claim_number, 'status', cl.status, "
        " 'accident_date', cl.accident_date) ORDER BY cl.id), '[]') FROM claims cl WHERE cl.policy_id = p.id) AS claims "
        "FROM policy_date_changes d JOIN policies p ON p.id = d.policy_id JOIN users c ON c.id = p.customer_id "
        "JOIN users a ON a.id = d.requested_by WHERE d.status = 'waiting' ORDER BY d.id").fetchall())


@router.post("/policy-date-changes/{change_id}")
def decide_date_change(change_id: int, body: DatesDecisionIn, background: BackgroundTasks,
                       user: User = Depends(require_roles("manager")), conn: psycopg.Connection = Depends(get_db)):
    """If the manager agrees, open claims on this policy are checked again. Paid and rejected claims stay as they are."""
    reason = (body.reason or "").strip() or None
    if not body.agree and len(reason or "") < 5:
        raise HTTPException(422, "Please give the reason for declining")
    try:
        claims = policies.decide_dates(conn, change_id, body.agree, reason, user)
    except policies.PolicyError as e:
        raise HTTPException(e.status, str(e)) from e
    jobs = [(create_job(claim_id, force=True, conn=conn), claim_id) for claim_id in claims]
    conn.commit()
    for job_id, claim_id in jobs:
        start_job(job_id, claim_id, background)
    return {"status": "applied" if body.agree else "declined", "claims_checked_again": len(claims)}
