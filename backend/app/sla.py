"""Service levels: until when a claim should move on. Used by the claim lists, the dashboard and the CSV export."""

from __future__ import annotations

from .config import settings


def due_at_sql() -> str:
    """SQL for claims aliased `c`: the moment the current step is overdue, or NULL when nobody has to act."""
    return (f"CASE c.status WHEN 'Pending review' THEN c.status_since + interval '{int(settings.review_sla_hours)} hours' "
            f"WHEN 'Escalated' THEN c.status_since + interval '{int(settings.escalated_sla_hours)} hours' "
            "WHEN 'Awaiting documents' THEN (SELECT (r.due_date + 1)::timestamp AT TIME ZONE "
            f"'{settings.app_timezone}' FROM document_requests r WHERE r.claim_id = c.id AND r.status = 'open') END")
