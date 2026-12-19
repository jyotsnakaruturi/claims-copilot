"""
Applies db/migrations/*.sql once each, in name order. Runs when the API or the worker starts, and from
scripts/migrate.py. A database lock makes sure two processes starting together do not apply a file twice.
"""

from __future__ import annotations

import logging

from .config import PROJECT_ROOT
from .db import connect

log = logging.getLogger(__name__)
MIGRATIONS = PROJECT_ROOT / "db" / "migrations"
LOCK_ID = 727_001


def pending(conn) -> list:
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, "
                 "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations").fetchall()}
    return [f for f in sorted(MIGRATIONS.glob("*.sql")) if f.name not in done]


def run() -> list[str]:
    """Returns the names applied now. All or nothing: a failing file leaves the database as it was."""
    with connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
        applied = []
        for path in pending(conn):
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
    if applied:
        log.info("Database migrations applied: %s", ", ".join(applied))
    return applied
