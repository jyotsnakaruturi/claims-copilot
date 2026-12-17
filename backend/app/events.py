"""Audit log, customer notifications and claim status changes: every step writes through here."""

from __future__ import annotations

import psycopg
from psycopg.types.json import Jsonb

CLAIM_STATUSES = ("Submitted", "Processing", "Awaiting documents", "Pending review", "Escalated", "Approved",
                  "Rejected", "Payment initiated", "Paid", "Closed")


def audit(conn: psycopg.Connection, actor: str, user_id: int | None, action: str, entity_type: str,
          entity_id: int | None, details: dict | None = None) -> None:
    conn.execute(
        "INSERT INTO audit_logs (actor, user_id, action, entity_type, entity_id, details) VALUES (%s, %s, %s, %s, %s, %s)",
        (actor, user_id, action, entity_type, entity_id, Jsonb(details or {})))


def notify(conn: psycopg.Connection, user_id: int, claim_id: int | None, message: str) -> None:
    conn.execute("INSERT INTO notifications (user_id, claim_id, message) VALUES (%s, %s, %s)",
                 (user_id, claim_id, message))


_KEEP = object()


def set_status(conn: psycopg.Connection, claim_id: int, status: str, assigned_to: int | None | object = _KEEP) -> None:
    if status not in CLAIM_STATUSES:
        raise ValueError(f"Unknown claim status {status}")
    if assigned_to is _KEEP:
        conn.execute("UPDATE claims SET status = %s, updated_at = now() WHERE id = %s", (status, claim_id))
    else:
        conn.execute("UPDATE claims SET status = %s, assigned_to = %s, updated_at = now() WHERE id = %s",
                     (status, assigned_to, claim_id))
