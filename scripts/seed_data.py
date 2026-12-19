"""
Synthetic data generator (seed script) for the Motor Claims Copilot.

Fills the app database with a small amount of realistic, fake data:
  - 10 users: the 4 demo users + 5 customers + 1 extra approver (password Demo@1234)
  - 10 motor policies for 6 customers (some with last year's policy, one lapsed)
  - 12 past claims (10 paid, 2 rejected), each with a repair invoice and estimate PDF,
    extracted fields, decisions and a simulated payment
  - the 8 test scenarios from the design as new "Submitted" claims, with their
    documents in MinIO and a known expected result
  - a second insurer with its own manager, customer, policy and claim, to show that insurers never see each other's data

It costs nothing to run: no LLM or API calls, everything stays on your laptop.

Run from the project folder (PowerShell), with `docker compose up -d` running:
    backend\\.venv\\Scripts\\python.exe scripts\\seed_data.py           # first time
    backend\\.venv\\Scripts\\python.exe scripts\\seed_data.py --reset   # wipe and recreate

Writes:
    PostgreSQL   users, policies, claims, claim_documents, extracted_fields, decisions,
                 payments, notifications, audit_logs
    MinIO        tenants/<insurer>/claims/<claim number>/<document>.pdf
    data/generated/scenarios.json     expected result of each scenario (tests and demo)
    data/generated/documents/...      local copies of every PDF (to open or test OCR on)

--reset deletes ALL claims, policies, claim files in MinIO and every user except the
4 demo users, then creates the data again. policy_chunks (policy RAG) is kept.

Dates are relative to the day you run it, so the policies are always active for a demo.
Everything else (names, amounts, invoice numbers) is the same on every laptop.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from dotenv import load_dotenv
from fpdf import FPDF
from fpdf.enums import XPos, YPos
from minio import Minio
from minio.deleteobjects import DeleteObject
from PIL import Image, ImageDraw, ImageFont
from psycopg.types.json import Jsonb

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from app import migrate  # noqa: E402
from app.agents import document  # noqa: E402
from app.file_checks import check_file  # noqa: E402

GENERATED_DIR = PROJECT_ROOT / "data" / "generated"
IST = timezone(timedelta(hours=5, minutes=30))
SEED = 42
PASSWORD = "Demo@1234"  # local development only
GST_RATE = 0.18
POLICY_TERM_DAYS = 365
SYNTHETIC_NOTE = "Synthetic test document for the Motor Claims Copilot project. Not a real document."

DEMO_EMAILS = ["customer@example.com", "approver@example.com", "manager@example.com", "admin@example.com"]

# Tables emptied by --reset (users are handled separately; policy_chunks is kept)
RESET_TABLES = [
    "audit_logs", "notifications", "payments", "decisions", "claim_summaries", "fraud_scores",
    "duplicate_checks", "policy_checks", "extracted_fields", "claim_documents", "claims", "policies",
]

# The rules of the decision engine (names used in scenarios.json and decisions.rule_checks)
RULES = ["amount", "policy_valid", "coverage", "evidence", "duplicates", "history", "fraud", "availability"]

# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------

# Customers. The demo customer already exists; the seed only fills in their profile.
# Date of birth and address change feed the fraud model (policyholder age, recent move).
CUSTOMERS = [
    {"key": "demo", "name": "Demo Customer", "email": "customer@example.com", "phone": "+91 90000 00001",
     "dob": date(1991, 8, 14), "address_changed_days_ago": None, "city": "Hyderabad"},
    {"key": "priya", "name": "Priya Sharma", "email": "priya.sharma@example.com", "phone": "+91 90000 00002",
     "dob": date(1988, 3, 22), "address_changed_days_ago": None, "city": "Bengaluru"},
    {"key": "ravi", "name": "Ravi Kumar", "email": "ravi.kumar@example.com", "phone": "+91 90000 00003",
     "dob": date(1979, 11, 5), "address_changed_days_ago": None, "city": "Vijayawada"},
    {"key": "anjali", "name": "Anjali Nair", "email": "anjali.nair@example.com", "phone": "+91 90000 00004",
     "dob": date(1993, 6, 30), "address_changed_days_ago": None, "city": "Chennai"},
    {"key": "arjun", "name": "Arjun Rao", "email": "arjun.rao@example.com", "phone": "+91 90000 00005",
     "dob": date(2003, 2, 11), "address_changed_days_ago": 45, "city": "Hyderabad"},
    {"key": "meera", "name": "Meera Iyer", "email": "meera.iyer@example.com", "phone": "+91 90000 00006",
     "dob": date(1985, 9, 18), "address_changed_days_ago": 900, "city": "Pune"},
]

# One extra approver, so claims can be shared between two reviewers
STAFF = [
    {"name": "Karthik Menon", "email": "karthik.menon@example.com", "phone": "+91 90000 00010",
     "role": "approver", "approval_limit": 100000},
]

# Add-on covers bought on a policy (the Policy agent uses them only for losses from that date on)
ENDORSEMENTS = [{"policy": "demo_venue", "code": "ENG-PROTECT", "start_days_ago": 100}]

# A second insurer in the same system. Its people must never see the first insurer's claims, and the other way round.
SECOND_INSURER = {
    "code": "northstar", "name": "Northstar Motor Insurance (demo)",
    "manager": {"name": "Nisha Varma", "email": "manager@northstar.example.com", "phone": "+91 90000 00020", "approval_limit": 500000},
    "customer": {"key": "north", "name": "Vikram Das", "email": "customer@northstar.example.com", "phone": "+91 90000 00021",
                 "dob": date(1984, 4, 9), "address_changed_days_ago": None, "city": "Hyderabad"},
    "policy": {"key": "north_i20", "owner": "north", "type": "comprehensive", "reg": "TS10GH4412", "make": "Hyundai",
               "model": "i20 Asta", "year": 2022, "category": "Sedan", "start_days_ago": 220, "idv": 640000, "deductible": 1000},
    "claim": {"policy": "north_i20", "accident_days_ago": 90, "damage": "tail_lamp", "amount": 9400, "outcome": "auto",
              "fault": "Third Party", "police": False, "witness": True},
}

# Fictional garages, one per city
GARAGES = {
    "Hyderabad": {"name": "Sri Lakshmi Auto Works", "address": "Plot 14, IDA Kukatpally, Hyderabad 500072", "prefix": "SLAW"},
    "Bengaluru": {"name": "Bharat Motor Garage", "address": "No. 52, 4th Cross, Marathahalli, Bengaluru 560037", "prefix": "BMG"},
    "Vijayawada": {"name": "Krishna Motors and Body Shop", "address": "Door No. 40-1-12, MG Road, Vijayawada 520010", "prefix": "KMBS"},
    "Chennai": {"name": "Coastal Car Care", "address": "17 GST Road, Guindy, Chennai 600032", "prefix": "CCC"},
    "Pune": {"name": "Deccan Auto Service Centre", "address": "Survey No. 88, Baner Road, Pune 411045", "prefix": "DASC"},
}

LOCATIONS = {
    "Hyderabad": ["Kukatpally Housing Board junction, Hyderabad", "Madhapur main road, Hyderabad",
                  "Gachibowli flyover, Hyderabad"],
    "Bengaluru": ["Outer Ring Road, Marathahalli, Bengaluru", "Hosur Road, Electronic City, Bengaluru",
                  "100 Feet Road, Indiranagar, Bengaluru"],
    "Vijayawada": ["Benz Circle, Vijayawada", "MG Road, Vijayawada", "Eluru Road, Vijayawada"],
    "Chennai": ["Anna Salai, Chennai", "OMR, Sholinganallur, Chennai", "GST Road, Guindy, Chennai"],
    "Pune": ["Baner Road, Pune", "FC Road, Pune", "Mumbai-Pune Expressway near Talegaon"],
}

# ---------------------------------------------------------------------------
# Policies (one vehicle per policy, one-year term from start_days_ago)
# ---------------------------------------------------------------------------
# year None = brand-new car (this year). Insured values (IDV) 4.6 to 9.8 lakh,
# deductibles 1,000 to 2,500 rupees.
POLICIES = [
    {"key": "demo_swift", "owner": "demo", "type": "comprehensive", "reg": "TS09EX4521", "make": "Maruti Suzuki",
     "model": "Swift VXi", "year": 2022, "category": "Sedan", "start_days_ago": 200, "idv": 520000, "deductible": 1000},
    {"key": "demo_venue", "owner": "demo", "type": "comprehensive", "reg": "TS08FK7310", "make": "Hyundai",
     "model": "Venue SX", "year": 2023, "category": "Utility", "start_days_ago": 150, "idv": 890000, "deductible": 2000},
    # Priya renewed her Verna policy: last year's term (expired) and this year's
    {"key": "priya_verna_prev", "owner": "priya", "type": "comprehensive", "reg": "KA03MN6642", "make": "Hyundai",
     "model": "Verna SX", "year": 2021, "category": "Sedan", "start_days_ago": 485, "idv": 930000, "deductible": 2000},
    {"key": "priya_verna", "owner": "priya", "type": "comprehensive", "reg": "KA03MN6642", "make": "Hyundai",
     "model": "Verna SX", "year": 2021, "category": "Sedan", "start_days_ago": 120, "idv": 840000, "deductible": 2000},
    # Ravi did NOT renew his Honda City policy: it ended 26 days ago (scenario 4)
    {"key": "ravi_city", "owner": "ravi", "type": "comprehensive", "reg": "AP16CD2287", "make": "Honda",
     "model": "City V", "year": 2019, "category": "Sedan", "start_days_ago": 390, "idv": 610000, "deductible": 1000},
    {"key": "ravi_nexon", "owner": "ravi", "type": "comprehensive", "reg": "AP39BT9054", "make": "Tata",
     "model": "Nexon XZ+", "year": 2024, "category": "Utility", "start_days_ago": 60, "idv": 960000, "deductible": 1000},
    {"key": "anjali_baleno", "owner": "anjali", "type": "own_damage", "reg": "TN09BQ3378", "make": "Maruti Suzuki",
     "model": "Baleno Zeta", "year": 2020, "category": "Sedan", "start_days_ago": 280, "idv": 460000, "deductible": 1000},
    # Brand-new car, policy started 5 days ago (scenario 6)
    {"key": "arjun_sonet", "owner": "arjun", "type": "comprehensive", "reg": "TS07HZ1196", "make": "Kia",
     "model": "Sonet HTX", "year": None, "category": "Utility", "start_days_ago": 5, "idv": 980000, "deductible": 2500},
    {"key": "meera_brezza_prev", "owner": "meera", "type": "comprehensive", "reg": "MH12RV5813", "make": "Maruti Suzuki",
     "model": "Brezza ZXi", "year": 2022, "category": "Utility", "start_days_ago": 465, "idv": 860000, "deductible": 2000},
    {"key": "meera_brezza", "owner": "meera", "type": "comprehensive", "reg": "MH12RV5813", "make": "Maruti Suzuki",
     "model": "Brezza ZXi", "year": 2022, "category": "Utility", "start_days_ago": 100, "idv": 780000, "deductible": 2000},
]

# ---------------------------------------------------------------------------
# Repair line items per type of damage (pre-GST rupee prices for a mid-size car).
# Each bill is scaled to the claim amount, as parts prices differ by model.
# ---------------------------------------------------------------------------
DAMAGE = {
    "front_bumper": {
        "description": "Front bumper and right headlamp damaged after hitting a pillar while parking.",
        "items": [("Front bumper", "Part", 6500), ("Headlamp assembly RH", "Part", 5200),
                  ("Bumper clips and brackets", "Part", 450), ("Bumper removal and refitting", "Labour", 900),
                  ("Painting - front bumper", "Labour", 2800)]},
    "front_corner": {
        "description": "Front left corner hit by a car coming out of a side road; bumper, headlamp and fender damaged.",
        "items": [("Front bumper", "Part", 6500), ("Headlamp assembly LH", "Part", 5200),
                  ("Front fender LH", "Part", 4300), ("Denting and painting - fender", "Labour", 3400),
                  ("Bumper refitting", "Labour", 900)]},
    "windshield": {
        "description": "Windshield cracked by a stone thrown up by a truck.",
        "items": [("Windshield glass, laminated", "Part", 8200), ("Windshield moulding", "Part", 650),
                  ("Windshield fitment", "Labour", 1100)]},
    "rear": {
        "description": "Another car hit the rear at a signal; rear bumper, tail lamp and boot lid damaged.",
        "items": [("Rear bumper", "Part", 5800), ("Tail lamp assembly LH", "Part", 3400),
                  ("Boot lid panel", "Part", 14500), ("Denting - boot lid", "Labour", 2500),
                  ("Painting - rear bumper and boot lid", "Labour", 6000)]},
    "tail_lamp": {
        "description": "Right tail lamp broken and rear bumper corner scraped while reversing in a parking lot.",
        "items": [("Tail lamp assembly RH", "Part", 3900), ("Rear bumper corner repair", "Labour", 1500),
                  ("Painting - rear bumper", "Labour", 2600)]},
    "side_impact": {
        "description": "A truck side-swiped the car while changing lanes; both right side doors and the mirror were damaged.",
        "items": [("Front door shell RH", "Part", 16500), ("Rear door shell RH", "Part", 15200),
                  ("ORVM assembly RH", "Part", 4200), ("Door trims and fittings", "Part", 3100),
                  ("Door fitting and alignment", "Labour", 2500), ("Painting - RH side", "Labour", 9000)]},
    "door_scrape": {
        "description": "Left rear door and quarter panel scraped by an autorickshaw in slow traffic.",
        "items": [("Door moulding LH", "Part", 950), ("Denting - LH rear door", "Labour", 1800),
                  ("Painting - LH rear door and quarter panel", "Labour", 5200)]},
    "grille_radiator": {
        "description": "Front grille and radiator damaged in a low-speed collision at a junction.",
        "items": [("Radiator assembly", "Part", 7800), ("Front grille", "Part", 2900), ("Coolant", "Part", 650),
                  ("Radiator fitment", "Labour", 1200), ("Painting - grille surround", "Labour", 1500)]},
    "major_front": {
        "description": "Car skidded into the divider in heavy rain; bonnet, radiator and driver airbag damaged.",
        "items": [("Bonnet", "Part", 18000), ("Front bumper", "Part", 7500),
                  ("Headlamp assembly LH and RH", "Part", 14000), ("Radiator and condenser", "Part", 16500),
                  ("Airbag module, driver", "Part", 38000), ("Front apron repair", "Labour", 9500),
                  ("Wheel alignment", "Labour", 1200), ("Painting - front end", "Labour", 12000)]},
    "tree_front": {
        "description": "Car hit a tree on a village road at night; bonnet, front bumper and both headlamps damaged.",
        "items": [("Bonnet", "Part", 9500), ("Front bumper", "Part", 4800), ("Headlamp assembly LH", "Part", 3900),
                  ("Headlamp assembly RH", "Part", 3900), ("Painting - bonnet and bumper", "Labour", 3600)]},
    "engine_flood": {
        "description": "Engine stopped while driving through a flooded underpass and would not restart.",
        "items": [("Engine overhaul, hydrostatic lock", "Labour", 18000), ("Connecting rod set", "Part", 9800),
                  ("Piston set", "Part", 7600), ("Engine oil, filters and gaskets", "Part", 3400),
                  ("Engine removal and refitting", "Labour", 6000)]},
    "clutch": {
        "description": "Clutch slipping and a burning smell after a long drive; clutch replaced.",
        "items": [("Clutch plate and pressure plate set", "Part", 4200), ("Release bearing", "Part", 900),
                  ("Clutch overhaul labour", "Labour", 1800)]},
}

# ---------------------------------------------------------------------------
# Past claims (history for duplicate checks, the fraud model and dashboards)
# ---------------------------------------------------------------------------
# outcome: auto = auto-approved by the engine; approved = engine sent it to review and
# the reviewer approved; escalated = approver escalated, manager approved; rejected.
PAST_CLAIMS = [
    {"policy": "priya_verna_prev", "accident_days_ago": 470, "damage": "front_bumper", "amount": 12000,
     "outcome": "auto", "fault": "Policy Holder", "police": False, "witness": True},
    {"policy": "meera_brezza_prev", "accident_days_ago": 440, "damage": "rear", "amount": 56000,
     "outcome": "approved", "reviewer": "approver@example.com", "approved_loss": 52500,
     "fault": "Third Party", "police": True, "witness": True},
    {"policy": "priya_verna_prev", "accident_days_ago": 430, "damage": "front_corner", "amount": 23400,
     "outcome": "approved", "reviewer": "karthik.menon@example.com", "approved_loss": 21800,
     "fault": "Third Party", "police": False, "witness": True},
    {"policy": "meera_brezza_prev", "accident_days_ago": 400, "damage": "major_front", "amount": 148000,
     "outcome": "escalated", "reviewer": "approver@example.com", "manager": "manager@example.com",
     "approved_loss": 141000, "fault": "Policy Holder", "police": True, "witness": True},
    {"policy": "ravi_city", "accident_days_ago": 380, "damage": "tail_lamp", "amount": 9200,
     "outcome": "auto", "fault": "Policy Holder", "police": False, "witness": False},
    {"policy": "ravi_city", "accident_days_ago": 330, "damage": "rear", "amount": 31500,
     "outcome": "approved", "reviewer": "karthik.menon@example.com", "approved_loss": 29900,
     "fault": "Third Party", "police": True, "witness": True},
    {"policy": "priya_verna_prev", "accident_days_ago": 300, "damage": "clutch", "amount": 6800,
     "outcome": "rejected", "reviewer": "approver@example.com", "fault": "Policy Holder", "police": False,
     "witness": False, "failed_rule": "coverage",
     "reason": "Clutch wear is mechanical wear and tear, not accidental damage. Excluded under the policy."},
    {"policy": "anjali_baleno", "accident_days_ago": 250, "damage": "front_corner", "amount": 18600,
     "outcome": "auto", "fault": "Third Party", "police": False, "witness": True},
    {"policy": "meera_brezza_prev", "accident_days_ago": 200, "damage": "windshield", "amount": 8300,
     "outcome": "auto", "fault": "Third Party", "police": False, "witness": False},
    {"policy": "ravi_city", "accident_days_ago": 180, "damage": "engine_flood", "amount": 46000,
     "outcome": "rejected", "reviewer": "karthik.menon@example.com", "fault": "Policy Holder", "police": False,
     "witness": True, "failed_rule": "coverage",
     "reason": "Engine damage from driving through water is consequential loss, excluded without the engine protection add-on."},
    {"policy": "meera_brezza", "accident_days_ago": 60, "damage": "tail_lamp", "amount": 9850,
     "outcome": "auto", "fault": "Policy Holder", "police": False, "witness": True},
    # Scenario 5 re-uses this claim's invoice number
    {"policy": "anjali_baleno", "accident_days_ago": 70, "damage": "front_bumper", "amount": 14200,
     "outcome": "auto", "fault": "Policy Holder", "police": False, "witness": True, "invoice_tag": "anjali_bumper"},
]

# ---------------------------------------------------------------------------
# The 8 test scenarios (design document, section Testing)
# ---------------------------------------------------------------------------
# Each one is built to fail exactly the rules in failing_rules; every other rule passes.
SCENARIOS = [
    {"id": 1, "title": "Rs 15,000, all documents, clean history",
     "policy": "demo_swift", "accident_days_ago": 6, "damage": "front_bumper", "amount": 15000,
     "location": "Kukatpally Housing Board junction, Hyderabad", "area": "Urban",
     "fault": "Third Party", "police": False, "witness": True,
     "description": "An autorickshaw cut across at the junction and hit the front; front bumper and right headlamp damaged.",
     "expected": {"decision": "auto_approved", "failing_rules": [], "final_status": "Paid"}},
    {"id": 2, "title": "Rs 85,000, clean",
     "policy": "priya_verna", "accident_days_ago": 9, "damage": "side_impact", "amount": 85000,
     "location": "Outer Ring Road, Marathahalli, Bengaluru", "area": "Urban",
     "fault": "Third Party", "police": True, "witness": True, "scanned_invoice": True,
     "expected": {"decision": "human_review", "failing_rules": ["amount", "evidence"], "status_after_workflow": "Pending review",
                  "notes": "Above the auto-approve limit; within the approver's Rs 1,00,000 limit. "
                           "The invoice is a scanned image with no text layer, so it tests the Tesseract OCR path. "
                           "Tesseract is less than 90% sure of the vehicle number, so a person checks it."}},
    {"id": 3, "title": "Repair invoice missing",
     "policy": "demo_swift", "accident_days_ago": 3, "damage": "windshield", "amount": 11800,
     "location": "Outer Ring Road near Shamshabad, Hyderabad", "area": "Urban",
     "fault": "Third Party", "police": False, "witness": False, "no_invoice": True,
     "expected": {"failing_rules": ["evidence"], "status_after_workflow": "Awaiting documents",
                  "missing_documents": ["repair_invoice"],
                  "notes": "Claimed from the estimate; the customer uploads the invoice later."}},
    {"id": 4, "title": "Accident after policy end date",
     "policy": "ravi_city", "accident_days_ago": 9, "damage": "grille_radiator", "amount": 16500,
     "location": "Benz Circle, Vijayawada", "area": "Urban",
     "fault": "Third Party", "police": False, "witness": True,
     "expected": {"decision": "human_review", "failing_rules": ["policy_valid", "coverage"],
                  "status_after_workflow": "Pending review", "policy_check_verdict": "not_covered",
                  "notes": "The Honda City policy ended 26 days ago and was not renewed; the accident was 17 days after it ended."}},
    {"id": 5, "title": "Same invoice number as an earlier claim",
     "policy": "anjali_baleno", "accident_days_ago": 7, "damage": "front_bumper", "amount": 14200,
     "location": "Anna Salai, Chennai", "area": "Urban",
     "fault": "Third Party", "police": False, "witness": True, "reuse_invoice": "anjali_bumper",
     "description": "A car reversing out of a parking spot hit the front; front bumper and right headlamp damaged.",
     "expected": {"decision": "human_review", "failing_rules": ["duplicates", "fraud"], "status_after_workflow": "Escalated",
                  "notes": "A manager must investigate the match before anything can be paid. Same garage, vehicle, invoice number and amount as a claim paid about two months ago; "
                           "only the invoice date was changed, so the file hash differs and only the invoice number matches."}},
    {"id": 6, "title": "Claim 5 days after policy start, amount just under the limit",
     "policy": "arjun_sonet", "accident_days_ago": 1, "damage": "tree_front", "amount": 19500,
     "location": "Village road near Shankarpally, Ranga Reddy district", "area": "Rural",
     "fault": "Policy Holder", "police": False, "witness": False,
     "expected": {"decision": "human_review", "failing_rules": ["fraud"], "fraud_risk_level": "High",
                  "status_after_workflow": "Escalated",
                  "notes": "Brand-new policy, young policyholder who moved 45 days ago, night accident with no police "
                           "report or witness. The amount is just under Rs 20,000 so fraud is the only rule that stops it. "
                           "Suspicious claims are escalated to a manager."}},
    {"id": 7, "title": "Fraud service switched off",
     "policy": "meera_brezza", "accident_days_ago": 8, "damage": "door_scrape", "amount": 12500,
     "location": "Baner Road, Pune", "area": "Urban",
     "fault": "Third Party", "police": False, "witness": True,
     "expected": {"decision": "human_review", "failing_rules": ["availability"], "status_after_workflow": "Pending review",
                  "test_setup": "Switch the fraud scoring service off (for example, model file missing) before processing.",
                  "notes": "With the fraud service on, this claim would be auto-approved. With it off it must go to "
                           "review: a failed service never leads to approval."}},
    {"id": 8, "title": "Approver approves, payment requested twice",
     "policy": "demo_venue", "accident_days_ago": 15, "damage": "rear", "amount": 42000,
     "location": "Gachibowli flyover, Hyderabad", "area": "Urban",
     "fault": "Third Party", "police": True, "witness": True,
     "expected": {"decision": "human_review", "failing_rules": ["amount"], "status_after_workflow": "Pending review",
                  "then": "the approver it is assigned to approves Rs 42,000, then the payment is requested twice",
                  "payments_recorded": 1, "final_status": "Paid"}},
]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def inr(amount: float) -> str:
    """Indian digit grouping: 148000 -> '1,48,000.00'."""
    sign = "-" if amount < 0 else ""
    rupees, paise = divmod(round(abs(amount) * 100), 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join(groups + [tail])
    return f"{sign}{digits}.{paise:02d}"


def dmy(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def spaced_reg(reg: str) -> str:
    """'TS09EX4521' -> 'TS 09 EX 4521' (how people often write it on forms)."""
    return f"{reg[:2]} {reg[2:4]} {reg[4:-4]} {reg[-4:]}"


def financial_year(d: date) -> str:
    """Indian financial year, April to March: 17/12/2026 -> '2026-27'."""
    start = d.year if d.month >= 4 else d.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def at(d: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(d, time(hour, minute), tzinfo=IST)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_bill(damage: str, total: float) -> dict:
    """Line items scaled so that subtotal + 18% GST (+ round off) equals the total exactly."""
    items = DAMAGE[damage]["items"]
    subtotal = round(total / (1 + GST_RATE))
    base = sum(price for _, _, price in items)
    amounts = [round(price * subtotal / base) for _, _, price in items[:-1]]
    amounts.append(subtotal - sum(amounts))
    gst = round(subtotal * GST_RATE, 2)
    return {
        "line_items": [{"description": d, "type": t, "amount": float(a)} for (d, t, _), a in zip(items, amounts)],
        "subtotal": float(subtotal),
        "gst_rate_percent": 18,
        "gst": gst,
        "round_off": round(total - subtotal - gst, 2),
        "total": float(total),
    }


# ---------------------------------------------------------------------------
# Documents: field values (ground truth), plain text and PDF
# ---------------------------------------------------------------------------

def bill_lines(doc: dict, title: str, number_label: str, number: str, date_label: str, d: date) -> list[str]:
    lines = [
        doc["garage_name"].upper(), doc["garage_address"], "", title, "",
        f"{number_label}: {number}", f"{date_label}: {dmy(d)}",
        f"Customer: {doc['customer_name']}", f"Vehicle No: {doc['vehicle_reg_no']}",
        f"Vehicle: {doc['vehicle']}", f"Insurance Policy No: {doc['policy_number']}", "",
        f"{'No':<4}{'Description':<44}{'Type':<8}{'Amount (Rs.)':>14}", "-" * 70,
    ]
    for i, item in enumerate(doc["line_items"], 1):
        lines.append(f"{i:<4}{item['description'][:43]:<44}{item['type']:<8}{inr(item['amount']):>14}")
    lines += ["-" * 70, f"{'Subtotal':>56}{inr(doc['subtotal']):>14}", f"{'GST @ 18%':>56}{inr(doc['gst']):>14}"]
    if doc["round_off"]:
        lines.append(f"{'Round off':>56}{inr(doc['round_off']):>14}")
    lines += [f"{'TOTAL (Rs.)':>56}{inr(doc['total']):>14}", ""]
    return lines


def invoice_text(inv: dict) -> str:
    lines = bill_lines(inv, "TAX INVOICE", "Invoice No", inv["invoice_number"], "Invoice Date",
                       date.fromisoformat(inv["invoice_date"]))
    return "\n".join(lines + [f"For {inv['garage_name']}", "Authorised signatory", SYNTHETIC_NOTE])


def estimate_text(est: dict) -> str:
    lines = bill_lines(est, "REPAIR ESTIMATE", "Estimate No", est["estimate_number"], "Estimate Date",
                       date.fromisoformat(est["estimate_date"]))
    return "\n".join(lines + ["Estimate valid for 15 days. Final bill may vary after dismantling.",
                              f"For {est['garage_name']}", SYNTHETIC_NOTE])


def report_rows(rep: dict) -> list[tuple[str, str]]:
    fault = "Insured driver (policy holder)" if rep["fault"] == "Policy Holder" else "Other party (third party)"
    police = f"Yes - FIR No. {rep['fir_number']}" if rep["police_report_filed"] else "No"
    return [
        ("Policy number", rep["policy_number"]),
        ("Name of insured", rep["insured_name"]),
        ("Vehicle registration no.", spaced_reg(rep["vehicle_reg_no"])),
        ("Make and model", rep["vehicle"]),
        ("Date of accident", dmy(date.fromisoformat(rep["accident_date"]))),
        ("Time of accident", rep["accident_time"]),
        ("Place of accident", rep["location"]),
        ("Area", rep["area"]),
        ("Driver at the time", f"{rep['insured_name']} (insured)"),
        ("Who was at fault", fault),
        ("Police report filed", police),
        ("Witness present", "Yes" if rep["witness_present"] else "No"),
        ("Description of accident", rep["description"]),
    ]


def report_text(rep: dict) -> str:
    lines = ["MOTOR CLAIM - ACCIDENT REPORT", "Claims Copilot Demo Insurance", ""]
    lines += [f"{label}: {value}" for label, value in report_rows(rep)]
    lines += ["", "I declare that the above details are true.",
              f"Signature: {rep['insured_name']}    Date: {dmy(date.fromisoformat(rep['report_date']))}", SYNTHETIC_NOTE]
    return "\n".join(lines)


class SeedPDF(FPDF):
    def __init__(self, title: str):
        super().__init__(format="A4")
        self.set_margins(15, 15, 15)
        self.set_auto_page_break(True, 20)
        self.set_title(title)
        self.set_author("Claims Copilot seed data")
        self.add_page()

    def footer(self):
        self.set_y(-14)
        self.set_font("Helvetica", "I", 7)
        self.set_text_color(120)
        self.cell(0, 5, SYNTHETIC_NOTE, align="C")

    def line_break(self, h: float = 6):
        self.cell(0, h, "", new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def text_line(self, text: str, size: float = 10, style: str = "", h: float = 6, align: str = "L"):
        self.set_font("Helvetica", style, size)
        self.cell(0, h, text, align=align, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def two_cols(self, left: str, right: str):
        self.set_font("Helvetica", "", 10)
        self.cell(95, 6, left)
        self.cell(0, 6, right, new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def bill_pdf(doc: dict, title: str, number_label: str, number: str, date_label: str, d: date, closing: list[str]) -> bytes:
    pdf = SeedPDF(f"{title} {number}")
    pdf.text_line(doc["garage_name"], 15, "B", 8)
    pdf.text_line(doc["garage_address"], 9, h=5)
    pdf.line_break(4)
    pdf.text_line(title, 12, "B", 8, "C")
    pdf.line_break(2)
    pdf.two_cols(f"{number_label}: {number}", f"{date_label}: {dmy(d)}")
    pdf.two_cols(f"Customer: {doc['customer_name']}", f"Vehicle No: {doc['vehicle_reg_no']}")
    pdf.two_cols(f"Vehicle: {doc['vehicle']}", f"Insurance Policy No: {doc['policy_number']}")
    pdf.line_break(4)

    widths = (12, 103, 25, 40)
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_fill_color(235)
    for w, head, align in zip(widths, ("No", "Description", "Type", "Amount (Rs.)"), "LLLR"):
        pdf.cell(w, 7, head, border=1, align=align, fill=True)
    pdf.ln()
    pdf.set_font("Helvetica", "", 10)
    for i, item in enumerate(doc["line_items"], 1):
        for w, value, align in zip(widths, (str(i), item["description"], item["type"], inr(item["amount"])), "LLLR"):
            pdf.cell(w, 7, value, border=1, align=align)
        pdf.ln()

    totals = [("Subtotal", doc["subtotal"]), ("GST @ 18%", doc["gst"])]
    if doc["round_off"]:
        totals.append(("Round off", doc["round_off"]))
    for label, value in totals:
        pdf.cell(140, 7, label, align="R")
        pdf.cell(40, 7, inr(value), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 11)
    pdf.cell(140, 8, "TOTAL (Rs.)", align="R")
    pdf.cell(40, 8, inr(doc["total"]), border="T", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.line_break(10)
    for text in closing:
        pdf.text_line(text, 10)
    return bytes(pdf.output())


def invoice_pdf(inv: dict) -> bytes:
    return bill_pdf(inv, "TAX INVOICE", "Invoice No", inv["invoice_number"], "Invoice Date",
                    date.fromisoformat(inv["invoice_date"]), [f"For {inv['garage_name']}", "Authorised signatory"])


def estimate_pdf(est: dict) -> bytes:
    return bill_pdf(est, "REPAIR ESTIMATE", "Estimate No", est["estimate_number"], "Estimate Date",
                    date.fromisoformat(est["estimate_date"]),
                    ["Estimate valid for 15 days. Final bill may vary after dismantling.", f"For {est['garage_name']}"])


def report_pdf(rep: dict) -> bytes:
    pdf = SeedPDF("Accident report")
    pdf.text_line("MOTOR CLAIM - ACCIDENT REPORT", 14, "B", 8, "C")
    pdf.text_line("Claims Copilot Demo Insurance", 9, h=5, align="C")
    pdf.line_break(6)
    for label, value in report_rows(rep):
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(58, 7, f"{label}:")
        pdf.set_font("Helvetica", "", 10)
        pdf.multi_cell(0, 7, value, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.line_break(8)
    pdf.text_line("I declare that the above details are true.", 10)
    pdf.line_break(8)
    pdf.two_cols(f"Signature: {rep['insured_name']}", f"Date: {dmy(date.fromisoformat(rep['report_date']))}")
    return bytes(pdf.output())


def mono_font(size: int):
    """A monospaced font so the scanned invoice's columns line up (Windows, then Linux, then built-in)."""
    for name in ("cour.ttf", "consola.ttf", "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def scanned_pdf(text: str) -> bytes:
    """A 'scanned' document: the text is drawn into an image, so the PDF has no text layer (needs OCR)."""
    width, height = 1240, 1754  # A4 at 150 dpi
    img = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(img)
    font = mono_font(22)
    y = 110
    for line in text.split("\n"):
        draw.text((95, y), line, fill=30, font=font)
        y += 34
    img = img.rotate(0.4, resample=Image.Resampling.BICUBIC, fillcolor=245)  # slightly skewed, like a scan
    jpeg = io.BytesIO()
    img.save(jpeg, "JPEG", quality=80)
    pdf = FPDF(format="A4")
    pdf.set_title("Scanned invoice")
    pdf.add_page()
    pdf.image(jpeg, x=0, y=0, w=210, h=297)
    return bytes(pdf.output())


# ---------------------------------------------------------------------------
# Seeder
# ---------------------------------------------------------------------------

class Seeder:
    def __init__(self, conn: psycopg.Connection, minio: Minio, bucket: str, rng: random.Random,
                 output_dir: Path = GENERATED_DIR):
        self.conn, self.minio, self.bucket, self.rng = conn, minio, bucket, rng
        self.output_dir = output_dir
        # Business date, as in backend/app/clock.py (servers run in UTC)
        self.today = datetime.now(ZoneInfo(os.getenv("APP_TIMEZONE") or "Asia/Kolkata")).date()
        self.now = datetime.now(IST).replace(second=0, microsecond=0)
        self.users: dict[str, int] = {}          # email -> id
        self.customers = {c["key"]: c for c in CUSTOMERS}
        self.policies: dict[str, dict] = {}      # key -> policy row data (with id, number, dates)
        self.invoice_counter = {g["prefix"]: rng.randint(120, 380) for g in GARAGES.values()}
        self.invoices_by_tag: dict[str, dict] = {}
        self.claims: list[dict] = []             # every claim created, in order
        self.counts = {"documents": 0, "payments": 0}
        self.scenario_results: list[dict] = []
        self.tenant = "demo"                     # insurer the rows are created for (migration 003 creates it)

    # --- generic -----------------------------------------------------------

    def next_id(self, table: str) -> int:
        return self.conn.execute(f"SELECT nextval(pg_get_serial_sequence('{table}', 'id'))").fetchone()[0]

    def audit(self, actor: str, user_id: int | None, action: str, entity: str, entity_id: int | None,
              when: datetime, details: dict | None = None):
        self.conn.execute(
            "INSERT INTO audit_logs (actor, user_id, action, entity_type, entity_id, details, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (actor, user_id, action, entity, entity_id, Jsonb({**(details or {}), "seed": True}), when))

    def notify(self, user_id: int, claim_id: int, message: str, when: datetime, is_read: bool):
        self.conn.execute(
            "INSERT INTO notifications (user_id, claim_id, message, is_read, created_at) VALUES (%s, %s, %s, %s, %s)",
            (user_id, claim_id, message, is_read, when))

    # --- users -------------------------------------------------------------

    def seed_users(self):
        rows = self.conn.execute("SELECT email, id FROM users WHERE email = ANY(%s)", (DEMO_EMAILS,)).fetchall()
        self.users.update(dict(rows))
        missing = set(DEMO_EMAILS) - set(self.users)
        if missing:
            sys.exit(f"Demo users missing: {sorted(missing)}. Recreate the database: docker compose down -v, then up -d.")

        self.add_customers(CUSTOMERS, POLICIES)
        self.add_staff(STAFF)

    def tenant_id(self) -> int:
        return self.conn.execute("SELECT id FROM tenants WHERE code = %s", (self.tenant,)).fetchone()[0]

    def add_customers(self, customers: list[dict], policies: list[dict]):
        for c in customers:
            changed = self.today - timedelta(days=c["address_changed_days_ago"]) if c["address_changed_days_ago"] else None
            if c["email"] in self.users:  # the demo customer: fill in the profile, keep the password
                self.conn.execute(
                    "UPDATE users SET phone = %s, date_of_birth = %s, address_changed_at = %s WHERE email = %s",
                    (c["phone"], c["dob"], changed, c["email"]))
                continue
            first_start = max(p["start_days_ago"] for p in policies if p["owner"] == c["key"])
            created = at(self.today - timedelta(days=first_start + 3), 11)
            self.users[c["email"]] = self.conn.execute(
                "INSERT INTO users (full_name, email, phone, password_hash, role, date_of_birth, address_changed_at, created_at, tenant_id) "
                "VALUES (%s, %s, %s, crypt(%s, gen_salt('bf')), 'customer', %s, %s, %s, %s) RETURNING id",
                (c["name"], c["email"], c["phone"], PASSWORD, c["dob"], changed, created, self.tenant_id())).fetchone()[0]

    def add_staff(self, staff: list[dict]):
        for s in staff:
            self.users[s["email"]] = self.conn.execute(
                "INSERT INTO users (full_name, email, phone, password_hash, role, approval_limit, created_at, tenant_id) "
                "VALUES (%s, %s, %s, crypt(%s, gen_salt('bf')), %s, %s, %s, %s) RETURNING id",
                (s["name"], s["email"], s["phone"], PASSWORD, s["role"], s["approval_limit"],
                 at(self.today - timedelta(days=600), 10), self.tenant_id())).fetchone()[0]

    # --- policies ----------------------------------------------------------

    def seed_policies(self):
        self.add_policies(POLICIES)
        for e in ENDORSEMENTS:
            self.conn.execute("INSERT INTO policy_endorsements (policy_id, code, effective_from) VALUES (%s, %s, %s)",
                              (self.policies[e["policy"]]["id"], e["code"], self.today - timedelta(days=e["start_days_ago"])))

    def add_policies(self, policies: list[dict]):
        for p in policies:
            start = self.today - timedelta(days=p["start_days_ago"])
            end = start + timedelta(days=POLICY_TERM_DAYS - 1)
            pid = self.next_id("policies")
            number = f"MOT-{start.year}-{pid:06d}"
            year = p["year"] or start.year
            owner = self.customers[p["owner"]]
            self.conn.execute(
                "INSERT INTO policies (id, policy_number, customer_id, policy_type, vehicle_reg_no, vehicle_make, "
                "vehicle_model, vehicle_year, vehicle_category, start_date, end_date, sum_insured, deductible, "
                "remaining_limit, status, created_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (pid, number, self.users[owner["email"]], p["type"], p["reg"], p["make"], p["model"], year,
                 p["category"], start, end, p["idv"], p["deductible"], p["idv"],
                 "active" if end >= self.today else "expired", at(start - timedelta(days=2), 12)))
            self.policies[p["key"]] = {**p, "id": pid, "number": number, "start": start, "end": end,
                                       "year": year, "remaining": float(p["idv"]), "owner_row": owner}

    def save_remaining_limits(self):
        for p in self.policies.values():
            self.conn.execute("UPDATE policies SET remaining_limit = %s WHERE id = %s", (p["remaining"], p["id"]))

    # --- documents ---------------------------------------------------------

    def next_invoice_number(self, garage: dict, d: date) -> str:
        self.invoice_counter[garage["prefix"]] += self.rng.randint(7, 41)
        return f"{garage['prefix']}/{financial_year(d)}/{self.invoice_counter[garage['prefix']]:04d}"

    def doc_header(self, policy: dict) -> dict:
        garage = GARAGES[policy["owner_row"]["city"]]
        return {"garage_name": garage["name"], "garage_address": garage["address"],
                "customer_name": policy["owner_row"]["name"], "vehicle_reg_no": policy["reg"],
                "vehicle": f"{policy['make']} {policy['model']} ({policy['year']})", "policy_number": policy["number"]}

    def build_documents(self, spec: dict, policy: dict, accident: date, estimate_day: date,
                        invoice_day: date | None, report_day: date, accident_time: str) -> list[dict]:
        """Returns [{doc_type, file_name, fields, text, pdf}] for one claim."""
        garage = GARAGES[policy["owner_row"]["city"]]
        header = self.doc_header(policy)
        bill = make_bill(spec["damage"], spec["amount"])
        docs = []

        if invoice_day is not None:
            if spec.get("reuse_invoice"):
                original = self.invoices_by_tag[spec["reuse_invoice"]]
                invoice_number = original["invoice_number"]
            else:
                invoice_number = self.next_invoice_number(garage, invoice_day)
            inv = {"document_type": "repair_invoice", "invoice_number": invoice_number,
                   "invoice_date": invoice_day.isoformat(), **header, **bill}
            if spec.get("invoice_tag"):
                self.invoices_by_tag[spec["invoice_tag"]] = inv
            text = invoice_text(inv)
            scanned = spec.get("scanned_invoice", False)
            docs.append({"doc_type": "repair_invoice",
                         "file_name": "repair_invoice_scan.pdf" if scanned else "repair_invoice.pdf",
                         "fields": inv, "text": text, "pdf": scanned_pdf(text) if scanned else invoice_pdf(inv)})

        # The estimate comes before the repair and is usually a little higher than the final bill
        if invoice_day is None:
            est_total = float(spec["amount"])
        else:
            est_total = float(round(spec["amount"] * self.rng.uniform(1.02, 1.08) / 10) * 10)
        est ={"document_type": "repair_estimate",
               "estimate_number": f"{garage['prefix']}/EST/{self.rng.randint(1000, 9999)}",
               "estimate_date": estimate_day.isoformat(), **header, **make_bill(spec["damage"], est_total)}
        docs.append({"doc_type": "repair_estimate", "file_name": "repair_estimate.pdf", "fields": est,
                     "text": estimate_text(est), "pdf": estimate_pdf(est)})

        rep = {"document_type": "accident_report", "policy_number": policy["number"],
               "insured_name": policy["owner_row"]["name"], "vehicle_reg_no": policy["reg"],
               "vehicle": header["vehicle"], "accident_date": accident.isoformat(), "accident_time": accident_time,
               "location": spec["location"], "area": spec["area"], "description": spec["description"],
               "fault": spec["fault"], "police_report_filed": spec["police"],
               "fir_number": f"{self.rng.randint(100, 899)}/{accident.year}" if spec["police"] else None,
               "witness_present": spec["witness"], "report_date": report_day.isoformat()}
        docs.append({"doc_type": "accident_report", "file_name": "accident_report.pdf", "fields": rep,
                     "text": report_text(rep), "pdf": report_pdf(rep)})
        return docs

    def store_documents(self, claim: dict, docs: list[dict], uploaded_at: datetime, with_fields: bool):
        folder = self.output_dir / "documents" / claim["claim_number"]
        folder.mkdir(parents=True, exist_ok=True)
        for doc in docs:
            key = f"tenants/{self.tenant}/claims/{claim['claim_number']}/{doc['file_name']}"
            self.minio.put_object(self.bucket, key, io.BytesIO(doc["pdf"]), len(doc["pdf"]),
                                  content_type="application/pdf")
            (folder / doc["file_name"]).write_bytes(doc["pdf"])
            doc_id = self.conn.execute(
                "INSERT INTO claim_documents (claim_id, doc_type, file_name, object_key, content_type, sha256, "
                "uploaded_by, uploaded_at, size_bytes, scan_status, scan_detail, page_count) "
                "VALUES (%s, %s, %s, %s, 'application/pdf', %s, %s, %s, %s, 'clean', %s, %s) RETURNING id",
                (claim["id"], doc["doc_type"], doc["file_name"], key, sha256(doc["pdf"]), claim["customer_id"],
                 uploaded_at, len(doc["pdf"]), *self.scan(doc["file_name"], doc["pdf"]))).fetchone()[0]
            doc["object_key"] = key
            self.counts["documents"] += 1
            if with_fields:  # past claims were already processed: let the Document agent read the file
                read = document.extract(doc["doc_type"], doc["pdf"], "application/pdf", doc["file_name"])
                f = {**read["fields"], "read_by": read["method"]}
                self.conn.execute(
                    "INSERT INTO extracted_fields (document_id, claim_id, fields, original_fields, field_meta, low_confidence, "
                    "invoice_number, vehicle_reg_no, amount, confidence, missing_fields, ocr_text, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (doc_id, claim["id"], Jsonb(f), Jsonb(f), Jsonb(read["field_meta"]), Jsonb(read["low_confidence"]),
                     f.get("invoice_number"), f.get("vehicle_reg_no"), f.get("total"), read["confidence"],
                     Jsonb(read["missing_fields"]), read["text"], uploaded_at))

    @staticmethod
    def scan(file_name: str, data: bytes) -> tuple[str, int]:
        checked = check_file(file_name, data)
        return checked.scan_detail, checked.page_count

    # --- claims ------------------------------------------------------------

    def insert_claim(self, spec: dict, policy: dict, accident: date, created: datetime, status: str,
                     assigned_to: int | None, updated: datetime) -> dict:
        cid = self.next_id("claims")
        claim = {"id": cid, "claim_number": f"CLM-{created.year}-{cid:06d}",
                 "customer_id": self.users[policy["owner_row"]["email"]], "policy_key": policy["key"],
                 "created": created, "spec": spec, "accident": accident}
        self.conn.execute(
            "INSERT INTO claims (id, claim_number, customer_id, policy_id, accident_date, accident_location, description, "
            "claimed_amount, accident_area, fault, police_report_filed, witness_present, status, assigned_to, "
            "created_at, updated_at, status_since) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (cid, claim["claim_number"], claim["customer_id"], policy["id"], accident, spec["location"],
             spec["description"], spec["amount"], spec["area"], spec["fault"], spec["police"], spec["witness"],
             status, assigned_to, created, updated, updated))
        self.audit(policy["owner_row"]["email"], claim["customer_id"], "claim_submitted", "claim", cid, created,
                   {"claim_number": claim["claim_number"], "amount": spec["amount"]})
        self.claims.append(claim)
        return claim

    def decision(self, claim_id: int, by: str, email: str | None, outcome: str, when: datetime,
                 reason: str, approved_loss: float | None = None, failed: list[str] | None = None, code: str | None = None):
        # Same shape as the decision engine's rule_checks: {rule: {passed, detail}}
        rule_checks = ({rule: {"passed": rule not in (failed or []), "detail": "Historical claim (seed data)"}
                        for rule in RULES} if by == "decision_engine" else None)
        user_id = self.users[email] if email else None
        self.conn.execute(
            "INSERT INTO decisions (claim_id, decided_by, user_id, outcome, rule_checks, approved_loss, reason, created_at, reason_code) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (claim_id, by, user_id, outcome, Jsonb(rule_checks) if rule_checks else None, approved_loss, reason, when, code))
        self.audit(email or "decision_engine", user_id, "decision_recorded", "claim", claim_id, when,
                   {"outcome": outcome, "reason": reason})

    def pay(self, claim: dict, policy: dict, approved_loss: float, approver_email: str | None, when: datetime) -> float:
        """Payment = min(remaining limit, max(0, approved loss - deductible)), recorded once per claim."""
        deductible = float(policy["deductible"])
        amount = min(policy["remaining"], max(0.0, approved_loss - deductible))
        policy["remaining"] -= amount
        ref = f"SIMTXN-{when:%Y%m%d}-{claim['id']:06d}"
        payment_id = self.conn.execute(
            "INSERT INTO payments (claim_id, idempotency_key, approved_loss, deductible_applied, amount, status, "
            "transaction_ref, approved_by, created_at, completed_at) VALUES (%s, %s, %s, %s, %s, 'completed', %s, %s, %s, %s) RETURNING id",
            (claim["id"], f"pay-claim-{claim['id']}", approved_loss, min(deductible, approved_loss), amount, ref,
             self.users[approver_email] if approver_email else None, when, when)).fetchone()[0]
        self.audit("payment_simulator", None, "payment_completed", "payment", payment_id, when,
                   {"claim_id": claim["id"], "amount": amount, "transaction_ref": ref})
        self.counts["payments"] += 1
        return amount

    def seed_past_claims(self, past_claims: list[dict] = PAST_CLAIMS):
        limit = float(os.getenv("AUTO_APPROVE_LIMIT", "20000"))
        for raw in sorted(past_claims, key=lambda c: -c["accident_days_ago"]):
            policy = self.policies[raw["policy"]]
            city = policy["owner_row"]["city"]
            location = self.rng.choice(LOCATIONS[city])
            spec = {**raw, "description": DAMAGE[raw["damage"]]["description"], "location": location,
                    "area": "Rural" if "Expressway" in location else "Urban"}
            accident = self.today - timedelta(days=raw["accident_days_ago"])
            assert policy["start"] <= accident <= policy["end"], f"past claim outside policy term: {raw}"

            # Timeline: accident -> estimate -> repair invoice -> claim submitted -> decision -> payment
            estimate_day = accident + timedelta(days=1)
            invoice_day = accident + timedelta(days=self.rng.randint(3, 7))
            submitted = at(invoice_day + timedelta(days=self.rng.randint(0, 2)), self.rng.randint(9, 19),
                           self.rng.choice([5, 20, 35, 50]))
            decided = submitted + timedelta(minutes=4)
            reviewed = submitted + timedelta(days=self.rng.randint(2, 5), hours=self.rng.randint(1, 5))
            accident_time = f"{self.rng.randint(7, 21):02d}:{self.rng.choice(['05', '20', '35', '50'])}"
            outcome = raw["outcome"]
            customer_id = self.users[policy["owner_row"]["email"]]

            final_time = decided + timedelta(minutes=1) if outcome == "auto" else reviewed + timedelta(hours=2)
            reviewer = raw.get("manager") or raw.get("reviewer")
            claim = self.insert_claim(spec, policy, accident, submitted,
                                      "Rejected" if outcome == "rejected" else "Paid",
                                      self.users[reviewer] if reviewer else None, final_time)
            docs = self.build_documents(spec, policy, accident, estimate_day, invoice_day, submitted.date(), accident_time)
            self.store_documents(claim, docs, submitted, with_fields=True)

            over_limit = raw["amount"] > limit
            if outcome == "auto":
                self.decision(claim["id"], "decision_engine", None, "auto_approved", decided,
                              "All rules passed and the amount is within the auto-approve limit.", raw["amount"])
                paid = self.pay(claim, policy, raw["amount"], None, final_time)
            else:
                failed = (["amount"] if over_limit else []) + ([raw["failed_rule"]] if raw.get("failed_rule") else [])
                self.decision(claim["id"], "decision_engine", None, "human_review", decided,
                              "Sent to review: " + ", ".join(failed) + " rule failed.", failed=failed)
                if outcome == "rejected":
                    self.decision(claim["id"], "approver", raw["reviewer"], "rejected", reviewed, raw["reason"],
                                  code="not_covered")
                elif outcome == "approved":
                    self.decision(claim["id"], "approver", raw["reviewer"], "approved", reviewed,
                                  "Approved after depreciation on parts as per the policy.", raw["approved_loss"])
                    paid = self.pay(claim, policy, raw["approved_loss"], raw["reviewer"], final_time)
                else:  # escalated to the manager (above the approver's limit)
                    self.decision(claim["id"], "approver", raw["reviewer"], "escalated", reviewed - timedelta(days=1),
                                  "Amount is above my approval limit; escalated to the manager.")
                    self.decision(claim["id"], "manager", raw["manager"], "approved", reviewed,
                                  "Major accident confirmed by the surveyor; approved after depreciation.",
                                  raw["approved_loss"])
                    paid = self.pay(claim, policy, raw["approved_loss"], raw["manager"], final_time)

            if outcome == "rejected":
                message = f"Your claim {claim['claim_number']} was rejected. Reason: {raw['reason']}"
            else:
                message = (f"Your claim {claim['claim_number']} has been paid: Rs. {inr(paid)} "
                           f"(reference SIMTXN-{final_time:%Y%m%d}-{claim['id']:06d}).")
            self.notify(customer_id, claim["id"], message, final_time, is_read=True)

    def seed_scenarios(self):
        for i, raw in enumerate(SCENARIOS):
            policy = self.policies[raw["policy"]]
            spec = dict(raw)
            spec.setdefault("description", DAMAGE[raw["damage"]]["description"])
            accident = self.today - timedelta(days=raw["accident_days_ago"])
            created = self.now - timedelta(minutes=10 * (len(SCENARIOS) - i))
            estimate_day = min(accident + timedelta(days=1), self.today)
            invoice_day = None if raw.get("no_invoice") else min(accident + timedelta(days=self.rng.randint(2, 4)), self.today)
            accident_time = "22:40" if raw["id"] == 6 else f"{self.rng.randint(8, 20):02d}:{self.rng.choice(['10', '25', '40', '55'])}"

            claim = self.insert_claim(spec, policy, accident, created, "Submitted", None, created)
            docs = self.build_documents(spec, policy, accident, estimate_day, invoice_day, created.date(), accident_time)
            self.store_documents(claim, docs, created, with_fields=False)
            self.notify(claim["customer_id"], claim["id"],
                        f"We have received your claim {claim['claim_number']} for Rs. {inr(raw['amount'])}. "
                        "We will update you here.", created, is_read=False)

            expected = dict(raw["expected"])
            deductible = float(policy["deductible"])
            if raw["id"] in (1, 8):  # the scenarios that end in a payment
                expected["payment_amount"] = min(policy["remaining"], max(0.0, raw["amount"] - deductible))
            if raw.get("reuse_invoice"):
                original = next(c for c in self.claims if c["spec"].get("invoice_tag") == raw["reuse_invoice"])
                expected["duplicate_of_claim"] = original["claim_number"]
                expected["matching_invoice_number"] = self.invoices_by_tag[raw["reuse_invoice"]]["invoice_number"]

            self.scenario_results.append({
                "scenario": raw["id"], "title": raw["title"], "claim_id": claim["id"],
                "claim_number": claim["claim_number"], "customer_email": policy["owner_row"]["email"],
                "policy_number": policy["number"], "policy_period": [policy["start"].isoformat(), policy["end"].isoformat()],
                "vehicle_reg_no": policy["reg"], "accident_date": accident.isoformat(),
                "claimed_amount": float(raw["amount"]), "deductible": deductible,
                "documents": [d["file_name"] for d in docs],
                "expected": expected,
                # What the Document agent should extract from each file (ground truth for OCR tests)
                "document_fields": {d["file_name"]: d["fields"] for d in docs},
            })
        self.write_late_invoices()

    def write_late_invoices(self):
        """Scenario 3: the invoice the customer uploads later. Saved locally only (not in MinIO),
        so a tester (or the end-to-end test) can upload it from the claim page."""
        for raw, result in zip(SCENARIOS, self.scenario_results):
            if not raw.get("no_invoice"):
                continue
            policy = self.policies[raw["policy"]]
            accident = date.fromisoformat(result["accident_date"])
            day = min(accident + timedelta(days=2), self.today)
            garage = GARAGES[policy["owner_row"]["city"]]
            inv = {"document_type": "repair_invoice", "invoice_number": self.next_invoice_number(garage, day),
                   "invoice_date": day.isoformat(), **self.doc_header(policy), **make_bill(raw["damage"], raw["amount"])}
            folder = self.output_dir / "documents" / result["claim_number"] / "to_upload"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "repair_invoice.pdf").write_bytes(invoice_pdf(inv))
            payment = min(policy["remaining"], max(0.0, raw["amount"] - float(policy["deductible"])))
            result["expected"]["upload_later"] = {
                "doc_type": "repair_invoice",
                "file": f"documents/{result['claim_number']}/to_upload/repair_invoice.pdf",
                "fields": inv}
            result["expected"]["after_upload"] = {"decision": "auto_approved", "failing_rules": [],
                                                  "final_status": "Paid", "payment_amount": payment}

    # --- second insurer ----------------------------------------------------

    def seed_second_insurer(self):
        other = SECOND_INSURER
        self.conn.execute("INSERT INTO tenants (code, name) VALUES (%s, %s) ON CONFLICT (code) DO NOTHING", (other["code"], other["name"]))
        self.tenant = other["code"]
        self.customers[other["customer"]["key"]] = other["customer"]
        self.add_staff([{**other["manager"], "role": "manager"}])
        self.add_customers([other["customer"]], [other["policy"]])
        self.add_policies([other["policy"]])
        self.seed_past_claims([other["claim"]])
        self.tenant = "demo"

    # --- the whole run -----------------------------------------------------

    def run(self):
        self.seed_users()
        self.seed_policies()
        self.seed_past_claims()
        self.seed_scenarios()
        self.seed_second_insurer()
        self.save_remaining_limits()
        self.audit("seed_script", None, "seed_data_loaded", "system", None, self.now,
                   {"users": len(self.users), "policies": len(self.policies), "claims": len(self.claims)})


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def reset(conn: psycopg.Connection, minio: Minio, bucket: str):
    conn.execute(f"TRUNCATE {', '.join(RESET_TABLES)} RESTART IDENTITY CASCADE")
    conn.execute("DELETE FROM users WHERE NOT (email = ANY(%s))", (DEMO_EMAILS,))
    conn.execute("SELECT setval(pg_get_serial_sequence('users', 'id'), (SELECT max(id) FROM users))")
    to_delete = (DeleteObject(o.object_name) for prefix in ("claims/", "tenants/")
                 for o in minio.list_objects(bucket, prefix=prefix, recursive=True))
    for error in minio.remove_objects(bucket, to_delete):
        print(f"Could not delete {error.name}: {error.message}")


class SeedError(RuntimeError):
    pass


def run_seed(reset_first: bool = False, output_dir: Path = GENERATED_DIR, score_past_claims: bool = True) -> dict:
    """Creates the data (used by main() and by the automated tests). Returns the scenarios.json content."""
    load_dotenv(PROJECT_ROOT / ".env")
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise SeedError("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    bucket = os.getenv("MINIO_BUCKET", "claim-documents")
    minio = Minio(os.getenv("MINIO_ENDPOINT", ""),
                  access_key=os.getenv("MINIO_ROOT_USER"), secret_key=os.getenv("MINIO_ROOT_PASSWORD"),
                  secure=os.getenv("MINIO_SECURE", "false").lower() == "true")
    try:
        if not minio.bucket_exists(bucket):
            minio.make_bucket(bucket)
    except Exception as e:
        raise SeedError(f"Cannot reach MinIO at {os.getenv('MINIO_ENDPOINT')}: {e}\n"
                        "Is Docker running? docker compose up -d") from e
    try:
        conn = psycopg.connect(database_url, connect_timeout=5)
    except Exception as e:
        raise SeedError(f"Cannot reach PostgreSQL: {e}\nIs Docker running? docker compose up -d") from e

    migrate.run()
    with conn:
        already = conn.execute("SELECT (SELECT count(*) FROM policies) + (SELECT count(*) FROM claims)").fetchone()[0]
        if already and not reset_first:
            raise SeedError("The database already has policies or claims. Run again with --reset to wipe and recreate them.")
        if reset_first:
            reset(conn, minio, bucket)
        seeder = Seeder(conn, minio, bucket, random.Random(SEED), output_dir)
        seeder.run()
    conn.close()  # the `with` block committed everything in one transaction

    scored = 0
    if score_past_claims:  # oldest first, with the real model: a later claim's score depends on the earlier ones
        try:
            from app.maintenance import score_missing
            scored = score_missing()
        except Exception as e:  # model file not trained yet: the API scores them once it exists
            print(f"Past claims not scored yet ({type(e).__name__}: {e})")
    out = {
        "generated_at": seeder.now.isoformat(),
        "reference_date": seeder.today.isoformat(),
        "auto_approve_limit": float(os.getenv("AUTO_APPROVE_LIMIT", "20000")),
        "past_claims_scored": scored,
        "password_for_all_users": PASSWORD,
        "rules": RULES,
        "counts": {"users": len(seeder.users), "policies": len(seeder.policies), "past_claims": len(PAST_CLAIMS),
                   "scenarios": len(SCENARIOS), **seeder.counts},
        "scenarios": seeder.scenario_results,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "scenarios.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def main():
    parser = argparse.ArgumentParser(description="Create synthetic users, policies, claims and the 8 test scenarios.")
    parser.add_argument("--reset", action="store_true",
                        help="delete all claims, policies, claim files and non-demo users first, then recreate")
    args = parser.parse_args()
    try:
        out = run_seed(args.reset)
    except SeedError as e:
        sys.exit(str(e))
    if args.reset:
        print("Reset: removed claims, policies, claim files and non-demo users.")

    c = out["counts"]
    print(f"\nGenerated: users {c['users']} | policies {c['policies']} | claims {c['past_claims']} past + "
          f"{c['scenarios']} test scenarios | documents {c['documents']} | payments {c['payments']}")
    print(f"Expected results: {GENERATED_DIR / 'scenarios.json'}")
    print(f"PDF copies:       {GENERATED_DIR / 'documents'}\n")
    print(f"{'#':<3}{'Claim':<17}{'Customer':<27}{'Amount':>11}  Expected")
    for r in out["scenarios"]:
        exp = r["expected"]
        outcome = exp.get("decision") or exp.get("status_after_workflow")
        rules = ", ".join(exp["failing_rules"]) or "none"
        print(f"{r['scenario']:<3}{r['claim_number']:<17}{r['customer_email']:<27}{inr(r['claimed_amount']):>11}  "
              f"{outcome} (fails: {rules})")
    print(f"\nFraud scores calculated for {out['past_claims_scored']} past claims.")
    print("\nNext: process the 8 scenarios through the app (they are 'Submitted' claims).")
    print("Log in with any user above, password Demo@1234. Browse the files at http://localhost:9001")


if __name__ == "__main__":
    main()
