"""Unit tests: decision rules, payment amount, document reading. No services needed."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app import payments, policies
from app.agents import document
from app.decision_engine import DecisionInput, decide

POLICIES = Path(__file__).resolve().parents[2] / "data" / "policies"

# --- decision engine ---------------------------------------------------------

GOOD_POLICY = {"policy_active": True, "verdict": "covered"}
GOOD_EVIDENCE = {"passed": True, "missing_documents": [], "unreadable": [], "problems": []}
CLEAR = {"is_clear": True, "matches": [], "claims_last_12_months": 0}
LOW_FRAUD = {"score": 10, "risk_level": "Low", "missing_inputs": []}


def make_input(**overrides) -> DecisionInput:
    values = dict(claimed_amount=15000, auto_approve_limit=20000, fraud_threshold=30, history_max_claims_per_year=3,
                  policy_check=GOOD_POLICY, evidence=GOOD_EVIDENCE, duplicates=CLEAR, fraud=LOW_FRAUD)
    values.update(overrides)
    return DecisionInput(**values)


def test_all_rules_pass_auto_approves():
    d = decide(make_input())
    assert d.outcome == "auto_approved"
    assert d.failed_rules == []
    assert all(r["passed"] is True for r in d.rule_checks.values())


@pytest.mark.parametrize("overrides, failed", [
    ({"claimed_amount": 20000.01}, ["amount"]),
    ({"policy_check": {"policy_active": False, "verdict": "not_covered"}}, ["policy_valid", "coverage"]),
    ({"policy_check": {"policy_active": True, "verdict": "unclear"}}, ["coverage"]),
    ({"evidence": {**GOOD_EVIDENCE, "passed": False, "missing_documents": ["repair_invoice"]}}, ["evidence"]),
    ({"duplicates": {**CLEAR, "is_clear": False, "matches": [{"detail": "same invoice"}]}}, ["duplicates"]),
    ({"duplicates": {**CLEAR, "claims_last_12_months": 3}}, ["history"]),
    ({"fraud": {"score": 30, "risk_level": "Medium"}}, ["fraud"]),          # 30 or above goes to review
    ({"fraud": {**LOW_FRAUD, "missing_inputs": ["repair invoice"]}}, ["availability"]),  # incomplete check: review
    ({"duplicates": {**CLEAR, "flagged_claims": [{"claim_number": "CLM-1", "flags": ["confirmed duplicate"]}]}}, ["history"]),
    ({"reopened": True}, ["reopened"]),
    ({"policy_check": {**GOOD_POLICY, "entered_after_accident": "2026-12-19"}}, ["policy_timing"]),  # cover bought after a crash
])
def test_any_failing_rule_sends_to_human_review(overrides, failed):
    d = decide(make_input(**overrides))
    assert d.outcome == "human_review"
    assert sorted(d.failed_rules) == sorted(failed)


def test_amount_exactly_at_limit_is_allowed():
    assert decide(make_input(claimed_amount=20000)).outcome == "auto_approved"


def test_unavailable_service_fails_only_availability():
    d = decide(make_input(fraud=None, errors={"fraud": "service down"}))
    assert d.outcome == "human_review"
    assert d.failed_rules == ["availability"]
    assert d.rule_checks["fraud"]["passed"] is None  # not checked, not "failed"


def test_engine_never_rejects():
    d = decide(make_input(claimed_amount=10**7, policy_check=None, evidence=None, duplicates=None, fraud=None))
    assert d.outcome == "human_review"


# --- policy dates ------------------------------------------------------------

@pytest.mark.parametrize("start, end", [("2026-12-19", "2027-12-18"), ("2026-01-01", "2026-12-31"), ("2027-03-01", "2028-02-29"),
                                        ("2028-02-29", "2029-02-28")])
def test_a_policy_runs_one_year(start, end):
    assert policies.end_of_term(date.fromisoformat(start)) == date.fromisoformat(end)


@pytest.mark.parametrize("day, status", [("2026-05-31", "upcoming"), ("2026-06-01", "active"), ("2027-05-31", "active"),
                                         ("2027-06-01", "expired")])
def test_policy_status_follows_from_the_dates(day, status):
    for stored in ("active", "expired"):  # what the table says does not matter ...
        policy = {"status": stored, "start_date": date(2026, 6, 1), "end_date": date(2027, 5, 31)}
        assert policies.status_on(policy, date.fromisoformat(day)) == status
    assert policies.status_on({**policy, "status": "cancelled"}, date.fromisoformat(day)) == "cancelled"  # ... except this


def test_policy_entered_on_or_after_the_accident():
    entered = datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc)  # already 19 December in India
    policy = {"created_at": entered, "dates_changed_at": None}
    assert policies.entered_after(policy, date(2026, 12, 20)) is None
    assert policies.entered_after(policy, date(2026, 12, 19)) == date(2026, 12, 19)
    policy = {"created_at": datetime(2026, 6, 1, tzinfo=timezone.utc), "dates_changed_at": entered}  # corrected later
    assert policies.entered_after(policy, date(2026, 12, 10)) == date(2026, 12, 19)


# --- payment amount ----------------------------------------------------------

@pytest.mark.parametrize("approved, deductible, remaining, expected", [
    (15000, 1000, 500000, 14000),
    (42000, 2000, 890000, 40000),
    (800, 1000, 500000, 0),          # below the deductible: nothing to pay
    (90000, 1000, 50000, 50000),     # capped at the remaining limit
])
def test_payment_amount(approved, deductible, remaining, expected):
    assert payments.calculate(approved, deductible, remaining) == expected


# --- document reading --------------------------------------------------------

INVOICE_TEXT = """TAX INVOICE
Sri Lakshmi Auto Works
Invoice No: SLAW/2026-27/0245
Invoice Date: 04/12/2026
Customer: Demo Customer
Vehicle Reg. No: TS 08 FK 7310
Policy No: MOT-2026-000002
1 Rear bumper Part 12,450.00
2 Painting - rear Labour 4,980.00
Subtotal 35,593.00
GST @ 18% 6,406.74
Round off 0.26
Total 42,000.00
"""


def test_invoice_fields_are_read():
    f = document.parse_fields("repair_invoice", INVOICE_TEXT)
    assert f["invoice_number"] == "SLAW/2026-27/0245"
    assert f["invoice_date"] == "2026-12-04"
    assert f["vehicle_reg_no"] == "TS08FK7310"
    assert f["policy_number"] == "MOT-2026-000002"
    assert f["total"] == 42000.0
    assert f["line_items"][0] == {"description": "Rear bumper", "type": "Part", "amount": 12450.0}


@pytest.mark.parametrize("text, reg", [
    ("KA 03 MN 6642", "KA03MN6642"),
    ("ka-03-mn-6642", "KA03MN6642"),
    ("KAO3MN6642", "KA03MN6642"),      # OCR read the zero as the letter O
    ("TS 08 FK 73I0", "TS08FK7310"),   # and a one as I
    ("DL3CAB1234", "DL3CAB1234"),
    ("MH12OL4567", "MH12OL4567"),      # O and L in the series letters stay letters
])
def test_registration_numbers(text, reg):
    assert document.normalize_reg(text) == reg


def test_scanned_invoice_registration_with_ocr_confusion():
    scanned = INVOICE_TEXT.replace("TS 08 FK 7310", "TS O8 FK 73I0")
    assert scanned != INVOICE_TEXT
    assert document.parse_fields("repair_invoice", scanned)["vehicle_reg_no"] == "TS08FK7310"


def test_scanned_invoice_number_split_by_ocr():
    scanned = INVOICE_TEXT.replace("SLAW/2026-27/0245", "SLAW/2026- 27/0245")
    assert scanned != INVOICE_TEXT
    assert document.parse_fields("repair_invoice", scanned)["invoice_number"] == "SLAW/2026-27/0245"


def test_many_pdfs_at_the_same_time():
    """The PDF library is not thread-safe: without the shared lock, simultaneous uploads can crash the whole process."""
    data = (POLICIES / "package_policy.pdf").read_bytes()
    with ThreadPoolExecutor(8) as pool:
        texts = list(pool.map(lambda _: document.read_text(data, "application/pdf")[0], range(40)))
        images = list(pool.map(lambda _: document.render_page(data, "application/pdf", 1), range(8)))
    assert len(set(texts)) == 1 and "Compulsory deductible" in texts[0]
    assert len(set(images)) == 1


@pytest.mark.parametrize("text, value", [("1,23,456.50", 123456.5), ("Rs. 9,850", 9850.0), ("₹ 500", 500.0)])
def test_indian_amounts(text, value):
    assert document.to_amount(text) == value


def test_seed_pdf_round_trip():
    """A PDF made by the seed script is read back with the same values."""
    seed_data = pytest.importorskip("seed_data")
    bill = seed_data.make_bill("rear", 42000)
    inv = {"document_type": "repair_invoice", "invoice_number": "SLAW/2026-27/0245", "invoice_date": "2026-12-04",
           "garage_name": "Sri Lakshmi Auto Works", "garage_address": "Hyderabad", "customer_name": "Demo Customer",
           "vehicle_reg_no": "TS08FK7310", "vehicle": "Hyundai Venue SX (2023)", "policy_number": "MOT-2026-000002", **bill}
    result = document.extract("repair_invoice", seed_data.invoice_pdf(inv), "application/pdf", "invoice.pdf")
    assert result["missing_fields"] == []
    for key in ("invoice_number", "invoice_date", "vehicle_reg_no", "policy_number", "total"):
        assert result["fields"][key] == inv[key], key


ACCIDENT = date(2026, 12, 2)
CLAIM = {"accident_date": ACCIDENT, "claimed_amount": 42000}
POLICY = {"vehicle_reg_no": "TS08FK7310", "policy_number": "MOT-2026-000002"}


def docs(invoice_overrides=None, with_report=True):
    inv = {"invoice_number": "X/1", "invoice_date": "2026-12-04", "vehicle_reg_no": "TS08FK7310",
           "policy_number": "MOT-2026-000002", "total": 42000.0, **(invoice_overrides or {})}
    out = [{"doc_type": "repair_invoice", "fields": inv, "missing_fields": []}]
    if with_report:
        out.append({"doc_type": "accident_report", "missing_fields": [],
                    "fields": {"accident_date": "2026-12-02", "vehicle_reg_no": "TS08FK7310", "policy_number": "MOT-2026-000002"}})
    return out


def test_evidence_passes_when_consistent():
    assert document.check_evidence(CLAIM, POLICY, docs(), today=date(2026, 12, 17))["passed"]


@pytest.mark.parametrize("documents, problem_word", [
    (docs(with_report=False), None),
    (docs({"total": 45000.0}), "total"),
    (docs({"vehicle_reg_no": "KA01AB1234"}), "vehicle"),
    (docs({"invoice_date": "2026-11-30"}), "before"),
])
def test_evidence_problems(documents, problem_word):
    result = document.check_evidence(CLAIM, POLICY, documents, today=date(2026, 12, 17))
    assert not result["passed"]
    if problem_word is None:
        assert result["missing_documents"] == ["accident_report"]
    else:
        assert any(problem_word in p.lower() for p in result["problems"]), result["problems"]
