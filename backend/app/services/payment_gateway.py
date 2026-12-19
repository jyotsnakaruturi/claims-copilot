"""
Simulated payment provider (no real money, no bank details).

It keeps its own ledger of receipts, separate from the claims database, exactly like a real provider:
- POST /payments with an idempotency key: the first call pays, every repeat returns the same receipt;
- GET /payments/{key}: the receipt for a key, or 404. The claims app asks this after a timeout, before retrying.

GATEWAY_SIMULATE=timeout_after_payment makes every NEW payment answer too late (it is recorded, but the caller
times out), to demonstrate recovery.
"""

from __future__ import annotations

import os
import sqlite3
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .. import clock
from ..config import PROJECT_ROOT, settings
from . import require_service_key


class KeyReused(ValueError):
    """The same key was sent with a different amount."""


class Ledger:
    """One row per key. The primary key makes a second payment for the same key impossible."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.getenv("PAYMENT_LEDGER_PATH") or PROJECT_ROOT / "data" / "generated" / "payment_ledger.sqlite")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._open() as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts (key TEXT PRIMARY KEY, amount_paise INTEGER NOT NULL, "
                       "claim_number TEXT NOT NULL, reference TEXT UNIQUE NOT NULL, paid_at TEXT NOT NULL)")

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        return db

    def receipt(self, key: str) -> dict | None:
        db = self._open()
        try:
            row = db.execute("SELECT * FROM receipts WHERE key = ?", (key,)).fetchone()
        finally:
            db.close()
        return None if row is None else {"key": row["key"], "amount": row["amount_paise"] / 100, "reference": row["reference"],
                                         "claim_number": row["claim_number"], "paid_at": row["paid_at"], "status": "paid"}

    def pay(self, key: str, amount: float, claim_number: str) -> tuple[dict, bool]:
        """Returns (receipt, created). created is False when this key was already paid."""
        now = clock.now()
        db = self._open()
        try:
            created = db.execute(
                "INSERT OR IGNORE INTO receipts VALUES (?, ?, ?, ?, ?)",
                (key, round(amount * 100), claim_number, f"SIMTXN-{now:%Y%m%d}-{uuid.uuid4().hex[:10].upper()}",
                 now.isoformat(timespec="seconds"))).rowcount == 1
        finally:
            db.close()
        receipt = self.receipt(key)
        if round(receipt["amount"] * 100) != round(amount * 100):
            raise KeyReused(f"Key {key} was already used for Rs {receipt['amount']:,.2f}")
        return receipt, created


app = FastAPI(title="Payment gateway (simulated)", version="1.0")
_ledger: Ledger | None = None


def ledger() -> Ledger:
    global _ledger
    if _ledger is None:
        _ledger = Ledger()
    return _ledger


class PaymentIn(BaseModel):
    key: str = Field(min_length=8, max_length=100)
    amount: float = Field(ge=0, le=100_000_000)
    claim_number: str = Field(max_length=40)


@app.get("/health")
def health():
    ledger()
    return {"status": "ok", "simulate": os.getenv("GATEWAY_SIMULATE", "")}


@app.post("/payments", dependencies=[Depends(require_service_key)])
def create_payment(body: PaymentIn):
    try:
        receipt, created = ledger().pay(body.key, body.amount, body.claim_number)
    except KeyReused as e:
        raise HTTPException(409, str(e)) from e
    if created and os.getenv("GATEWAY_SIMULATE") == "timeout_after_payment":
        time.sleep(settings.payment_timeout_seconds + 2)
    return {**receipt, "created": created}


@app.get("/payments/{key}", dependencies=[Depends(require_service_key)])
def get_payment(key: str):
    receipt = ledger().receipt(key)
    if receipt is None:
        raise HTTPException(404, "No payment with this key")
    return receipt
