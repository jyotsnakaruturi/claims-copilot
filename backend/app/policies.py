"""
Policies as an admin enters them, and everything that follows from their dates.

- The admin types only the start date; a policy always runs one year.
- A renewal starts the day after the old policy ends (or today, if that day has passed: no cover after the fact).
- One vehicle cannot have two policies of the same type for the same days.
- A correction of the dates needs a reason and, once the policy has a claim, also a manager.
- The status (active, expired, upcoming) is worked out from the dates every time, so it is never out of date.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

import psycopg

from . import clock
from .auth import User
from .events import audit, notify, notify_managers

TYPES = ("comprehensive", "own_damage", "third_party")
CATEGORIES = ("Sedan", "Sport", "Utility")
ENGINE_PROTECTION = "ENG-PROTECT"
MAX_DAYS_AHEAD = 90              # a later start date is almost certainly a typing mistake, such as the wrong year
OLDEST_VEHICLE = 1980
REG_NO = re.compile(r"[A-Z]{2}\d{1,2}[A-Z]{1,3}\d{3,4}|\d{2}BH\d{4}[A-Z]{1,2}")
DATES_LOCK = 727_004             # one change of policy dates at a time per insurer, so two cannot overlap
CHECKED_AGAIN = ("Pending review", "Escalated")


class PolicyError(ValueError):
    """The entry cannot be accepted; the text is for the person who typed it."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.status = status


# --- What follows from the dates ----------------------------------------------

def end_of_term(start: date) -> date:
    """The last day of cover: one year, so 19/12/2026 runs to 18/12/2027."""
    try:
        return start.replace(year=start.year + 1) - timedelta(days=1)
    except ValueError:  # 29 February
        return date(start.year + 1, 2, 28)


def status_on(policy: dict, day: date | None = None) -> str:
    day = day or clock.today()
    if policy["status"] == "cancelled":
        return "cancelled"
    if day > policy["end_date"]:
        return "expired"
    return "active" if day >= policy["start_date"] else "upcoming"


def with_status(rows: list[dict]) -> list[dict]:
    """Policies with today's status: the active ones first, then upcoming, expired and cancelled; newest first."""
    order = ("active", "upcoming", "expired", "cancelled")
    rows = [{**r, "status": status_on(r)} for r in rows]
    return sorted(rows, key=lambda r: (order.index(r["status"]), -r["start_date"].toordinal()))


def entered_after(policy: dict, accident: date) -> date | None:
    """The day the policy (or its present dates) was entered, if that was not before the accident; otherwise None.
    The accident has no time, so the same day counts too. Such a claim is never approved automatically."""
    entered = clock.local_date(policy.get("dates_changed_at") or policy["created_at"])
    return entered if entered >= accident else None


# --- Checks ---------------------------------------------------------------------

def clean_reg_no(value: str) -> str:
    reg_no = re.sub(r"[^A-Z0-9]", "", value.upper())
    if not REG_NO.fullmatch(reg_no):
        raise PolicyError("Vehicle number: enter it as on the registration certificate, for example TS09EX4521")
    return reg_no


def check_start(start: date, reason: str | None) -> None:
    today = clock.today()
    if start > today + timedelta(days=MAX_DAYS_AHEAD):
        raise PolicyError(f"The start date {start:%d/%m/%Y} is more than {MAX_DAYS_AHEAD} days from now. Please check the year.")
    if end_of_term(start) < today:
        raise PolicyError(f"A policy from {start:%d/%m/%Y} ended on {end_of_term(start):%d/%m/%Y}. Please check the date.")
    if start < today and len((reason or "").strip()) < 5:
        raise PolicyError("The start date is in the past. Please give the reason.")


def check_overlap(conn: psycopg.Connection, reg_no: str, policy_type: str, start: date, end: date, tenant_id: int,
                  except_id: int | None = None) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (DATES_LOCK, tenant_id))
    other = conn.execute(
        "SELECT policy_number, start_date, end_date FROM policies WHERE tenant_id = %s AND policy_type = %s AND status <> 'cancelled' "
        "AND upper(regexp_replace(vehicle_reg_no, '[^A-Za-z0-9]', '', 'g')) = %s AND start_date <= %s AND end_date >= %s "
        "AND id IS DISTINCT FROM %s ORDER BY start_date LIMIT 1",
        (tenant_id, policy_type, clean_reg_no(reg_no), end, start, except_id)).fetchone()
    if other:
        raise PolicyError(f"{reg_no} already has a {policy_type.replace('_', ' ')} policy for these dates: {other['policy_number']}, "
                          f"{other['start_date']:%d/%m/%Y} to {other['end_date']:%d/%m/%Y}", 409)


# --- Adding ----------------------------------------------------------------------

def add(conn: psycopg.Connection, customer_id: int, data: dict, user: User) -> dict:
    """Adds one policy for a customer of the admin's own insurer. data: the fields of routers.policies.PolicyIn."""
    customer = conn.execute("SELECT id, tenant_id FROM users WHERE id = %s AND role = 'customer' AND tenant_id = %s",
                            (customer_id, user.tenant_id)).fetchone()
    if not customer:
        raise PolicyError("Customer not found", 404)
    today, reason, old = clock.today(), (data.get("reason") or "").strip() or None, None
    if data.get("renews"):
        old = conn.execute("SELECT * FROM policies WHERE id = %s AND customer_id = %s AND status <> 'cancelled'",
                           (data["renews"], customer_id)).fetchone()
        if not old:
            raise PolicyError("The policy to renew was not found", 404)
        data = {**data, **{k: old[k] for k in ("vehicle_reg_no", "vehicle_make", "vehicle_model", "vehicle_year", "vehicle_category")}}
        start = max(old["end_date"] + timedelta(days=1), today)
        if data.get("start_date") not in (None, start):  # the old policy changed after the admin looked at it
            raise PolicyError(f"The renewal now starts on {start:%d/%m/%Y}. Please check the dates again.", 409)
    else:
        start = data.get("start_date")
        if start is None:
            raise PolicyError("Enter the start date")
        check_start(start, reason)
    end, reg_no = end_of_term(start), clean_reg_no(data["vehicle_reg_no"])
    if data["vehicle_year"] and not OLDEST_VEHICLE <= data["vehicle_year"] <= today.year + 1:
        raise PolicyError(f"Year of the vehicle: enter a year from {OLDEST_VEHICLE} to {today.year + 1}")
    if data["deductible"] >= data["sum_insured"]:
        raise PolicyError("The deductible must be lower than the insured value")
    check_overlap(conn, reg_no, data["policy_type"], start, end, customer["tenant_id"])

    policy_id = conn.execute("SELECT nextval(pg_get_serial_sequence('policies', 'id')) AS id").fetchone()["id"]
    policy = conn.execute(
        "INSERT INTO policies (id, policy_number, customer_id, policy_type, vehicle_reg_no, vehicle_make, vehicle_model, "
        "vehicle_year, vehicle_category, start_date, end_date, sum_insured, deductible, remaining_limit, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (policy_id, f"MOT-{start.year}-{policy_id:06d}", customer_id, data["policy_type"], reg_no, data["vehicle_make"],
         data["vehicle_model"], data["vehicle_year"], data["vehicle_category"], start, end, data["sum_insured"],
         data["deductible"], data["sum_insured"], user.id)).fetchone()
    if data.get("engine_protection"):
        conn.execute("INSERT INTO policy_endorsements (policy_id, code, effective_from) VALUES (%s, %s, %s)",
                     (policy_id, ENGINE_PROTECTION, start))
    audit(conn, user.email, user.id, "policy_added", "policy", policy_id,
          {"policy_number": policy["policy_number"], "customer_id": customer_id, "renews": old and old["policy_number"]},
          after={**{k: policy[k] for k in ("policy_number", "policy_type", "vehicle_reg_no", "start_date", "end_date",
                                           "sum_insured", "deductible")}, "engine_protection": bool(data.get("engine_protection"))},
          reason=reason)
    notify(conn, customer_id, None, f"Policy {policy['policy_number']} for {reg_no} was added to your account. It is valid from "
                                    f"{start:%d/%m/%Y} to {end:%d/%m/%Y}. If anything is wrong, please contact your insurer.")
    return policy


# --- Correcting the dates ------------------------------------------------------------

def correct_dates(conn: psycopg.Connection, policy_id: int, start: date, reason: str, user: User) -> dict:
    """Applied at once, or kept for a manager when the policy already has a claim."""
    policy = conn.execute("SELECT * FROM policies WHERE id = %s FOR UPDATE", (policy_id,)).fetchone()
    if not policy:
        raise PolicyError("Policy not found", 404)
    if policy["status"] == "cancelled":
        raise PolicyError("This policy is cancelled", 409)
    end, today = end_of_term(start), clock.today()
    if (start, end) == (policy["start_date"], policy["end_date"]):
        raise PolicyError("These are already the dates of this policy")
    if end < clock.local_date(policy["created_at"]):
        raise PolicyError(f"With this start date the policy would have ended on {end:%d/%m/%Y}, before it was entered. Please check the date.")
    if start > today + timedelta(days=MAX_DAYS_AHEAD) and start > policy["start_date"]:
        raise PolicyError(f"The start date {start:%d/%m/%Y} is more than {MAX_DAYS_AHEAD} days from now. Please check the year.")
    if conn.execute("SELECT 1 FROM policy_date_changes WHERE policy_id = %s AND status = 'waiting'", (policy_id,)).fetchone():
        raise PolicyError("A correction of these dates is already waiting for a manager", 409)
    check_overlap(conn, policy["vehicle_reg_no"], policy["policy_type"], start, end, policy["tenant_id"], policy_id)

    claims = conn.execute("SELECT count(*) AS n FROM claims WHERE policy_id = %s", (policy_id,)).fetchone()["n"]
    status = "waiting" if claims else "applied"
    conn.execute("INSERT INTO policy_date_changes (policy_id, old_start, old_end, new_start, new_end, reason, status, requested_by) "
                 "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                 (policy_id, policy["start_date"], policy["end_date"], start, end, reason, status, user.id))
    if claims:
        audit(conn, user.email, user.id, "policy_dates_requested", "policy", policy_id, {"policy_number": policy["policy_number"]},
              before=_dates(policy["start_date"], policy["end_date"]), after=_dates(start, end), reason=reason)
        notify_managers(conn, policy["tenant_id"], None, f"Policy {policy['policy_number']}: a correction of its dates waits for you in "
                                                         f"the review queue, because the policy already has a claim. Reason: {reason}")
    else:
        _apply(conn, policy, start, end, reason, user)
    return {"status": status, "start_date": start, "end_date": end}


def decide_dates(conn: psycopg.Connection, change_id: int, agree: bool, reason: str | None, user: User) -> list[int]:
    """The manager's answer. Returns the open claims that must be checked again with the new dates."""
    change = conn.execute("SELECT * FROM policy_date_changes WHERE id = %s FOR UPDATE", (change_id,)).fetchone()
    if not change:
        raise PolicyError("This correction was not found", 404)
    if change["status"] != "waiting":
        raise PolicyError("This correction was already decided", 409)
    if change["requested_by"] == user.id:
        raise PolicyError("Another person must decide your own correction", 403)
    policy = conn.execute("SELECT * FROM policies WHERE id = %s FOR UPDATE", (change["policy_id"],)).fetchone()
    start, end = change["new_start"], change["new_end"]
    if agree:
        check_overlap(conn, policy["vehicle_reg_no"], policy["policy_type"], start, end, policy["tenant_id"], policy["id"])
    conn.execute("UPDATE policy_date_changes SET status = %s, decided_by = %s, decision_reason = %s, decided_at = now() WHERE id = %s",
                 ("applied" if agree else "declined", user.id, reason, change_id))
    if not agree:
        audit(conn, user.email, user.id, "policy_dates_declined", "policy", policy["id"], {"policy_number": policy["policy_number"]},
              before=_dates(policy["start_date"], policy["end_date"]), reason=reason)
        notify(conn, change["requested_by"], None, f"Policy {policy['policy_number']}: a manager declined the correction of the dates. {reason}")
        return []
    _apply(conn, policy, start, end, " / ".join(filter(None, (change["reason"], reason))), user)
    notify(conn, change["requested_by"], None, f"Policy {policy['policy_number']}: a manager agreed to the correction of the dates.")
    return [c["id"] for c in conn.execute("SELECT id FROM claims WHERE policy_id = %s AND status = ANY(%s) ORDER BY id",
                                          (policy["id"], list(CHECKED_AGAIN))).fetchall()]


def _dates(start: date, end: date) -> dict:
    return {"start_date": start, "end_date": end}


def _apply(conn: psycopg.Connection, policy: dict, start: date, end: date, reason: str, user: User) -> None:
    conn.execute("UPDATE policies SET start_date = %s, end_date = %s, dates_changed_at = now() WHERE id = %s", (start, end, policy["id"]))
    conn.execute("UPDATE policy_endorsements SET effective_from = %s WHERE policy_id = %s AND effective_from = %s",
                 (start, policy["id"], policy["start_date"]))  # add-ons bought with the policy begin with it
    audit(conn, user.email, user.id, "policy_dates_corrected", "policy", policy["id"], {"policy_number": policy["policy_number"]},
          before=_dates(policy["start_date"], policy["end_date"]), after=_dates(start, end), reason=reason)
    notify(conn, policy["customer_id"], None, f"The dates of policy {policy['policy_number']} were corrected. It is valid from "
                                              f"{start:%d/%m/%Y} to {end:%d/%m/%Y}. If anything is wrong, please contact your insurer.")
