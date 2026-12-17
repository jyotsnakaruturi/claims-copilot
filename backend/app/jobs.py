"""Starts the claim workflow: on the Celery worker (WORKFLOW_MODE=celery) or in the API process (inline)."""

from __future__ import annotations

import logging

from fastapi import BackgroundTasks

from .config import settings

log = logging.getLogger(__name__)


def run_inline(claim_id: int, force: bool = False) -> None:
    from .workflow import run_claim_workflow
    try:
        run_claim_workflow(claim_id, force)
    except Exception:
        log.exception("Workflow failed for claim %s", claim_id)


def enqueue_claim(claim_id: int, background: BackgroundTasks | None = None, force: bool = False) -> str:
    if settings.workflow_mode == "celery":
        try:
            from .worker import process_claim
            process_claim.delay(claim_id, force)
            return "queued"
        except Exception as e:  # Redis down: do not lose the claim, run it here instead
            log.warning("Could not queue claim %s (%s); running inline", claim_id, e)
    if background is not None:
        background.add_task(run_inline, claim_id, force)
        return "background"
    run_inline(claim_id, force)
    return "inline"


def warm_up():
    """Load the workflow, embedding and fraud models once, in the background, so the first claim is not slow."""
    try:
        from . import workflow  # noqa: F401  (LangGraph and the MCP server take a few seconds to import)
        from .embeddings import embed
        from .fraud.model import load_bundle
        embed(["warm up"])
        load_bundle()
        log.info("Models loaded")
    except Exception as e:
        log.warning("Model warm-up failed (will retry on first use): %s", e)
