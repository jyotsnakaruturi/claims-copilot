"""PostgreSQL access: one short-lived connection per request or job (enough for this app's load)."""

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


def get_db() -> Iterator[psycopg.Connection]:
    """FastAPI dependency."""
    with connect() as conn:
        yield conn
