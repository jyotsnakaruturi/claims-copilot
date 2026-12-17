"""
Business dates in one time zone (APP_TIMEZONE, default Asia/Kolkata).

Servers usually run in UTC: without this, from midnight to 05:30 IST an invoice dated "today" would look
dated in the future, and claim numbers, payment references and fraud features would use yesterday's date.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from .config import settings


def tz() -> ZoneInfo:
    return ZoneInfo(settings.app_timezone)


def now() -> datetime:
    return datetime.now(tz())


def today() -> date:
    return now().date()


def local_date(value: datetime) -> date:
    """The business date of a database timestamp (timestamptz values arrive in UTC on a UTC server)."""
    return value.astimezone(tz()).date() if value.tzinfo else value.date()
