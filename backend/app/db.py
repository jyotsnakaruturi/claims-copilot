"""
PostgreSQL access: one short-lived connection per request or job (enough for this app's load).

connect()      full access: login, the workflow's own steps, scripts and maintenance
scope()        narrows a connection to one person: from then on PostgreSQL only shows rows of that person's
               insurer (tenant) and, for a customer, only their own claims (row-level security, migration 003)
connect_as()   connect() + scope()
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from .config import settings


@contextmanager
def connect() -> Iterator[psycopg.Connection]:
    """Opens a connection; commits if the block succeeds, rolls back if it raises."""
    conn = psycopg.connect(settings.database_url, row_factory=dict_row, connect_timeout=5)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def scope(conn: psycopg.Connection, user) -> None:
    """From here on this connection can only see what `user` may see. The workflow's system user is not limited."""
    if user.is_system:
        return
    conn.execute("SELECT set_config('app.tenant_id', %s, false), set_config('app.user_id', %s, false), "
                 "set_config('app.customer_id', %s, false)",
                 (str(user.tenant_id), str(user.id), str(user.id) if user.role == "customer" else ""))
    conn.execute("SET ROLE claims_app")
    conn.commit()  # a later rollback would otherwise undo SET ROLE and silently widen access


@contextmanager
def connect_as(user) -> Iterator[psycopg.Connection]:
    with connect() as conn:
        scope(conn, user)
        yield conn


def get_db() -> Iterator[psycopg.Connection]:
    """FastAPI dependency. auth.current_user calls scope() on the same connection before the route runs."""
    with connect() as conn:
        yield conn
