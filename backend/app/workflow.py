r"""
LangGraph workflow: runs the agents in order for one claim.

    start -> document --(documents missing)--> request_documents -> END
                      \--> policy ---\
                      \--> duplicates -> fraud -> summary -> decide --(auto-approved)--> pay -> END
                                                                     \--(human review)--> END

Policy and duplicate checks run in parallel once the documents are read.
Every step calls the MCP tools; a failed step is recorded and the claim continues, so the
decision engine sees the gap and sends the claim to a person (it never approves on missing data).
The graph "pauses for human review" by ending with the claim in Pending review / Escalated;
the reviewer's action in the API (approve, reject, request documents) continues from there.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import operator
import time
from datetime import date
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

from .agents import document as document_agent
from .agents import summary as summary_agent
from .auth import system_token
from .config import settings
from .decision_engine import DecisionInput, decide
from .mcp_server import ToolClient

log = logging.getLogger(__name__)


def merge(a: dict, b: dict) -> dict:
    return {**(a or {}), **(b or {})}


class ClaimState(TypedDict, total=False):
    claim_id: int
    force: bool
    skip: str
    claim: dict
    policy: dict
    customer_name: str
    documents: list[dict]
    evidence: dict | None
    policy_check: dict | None
    duplicates: dict | None
    fraud: dict | None
    summary: dict | None
    decision: dict
    payment: dict | None
    steps: Annotated[list[str], operator.add]
    errors: Annotated[dict, merge]


def _tools(config) -> ToolClient:
    return config["configurable"]["tools"]


async def start(state: ClaimState, config) -> dict:
    info = await _tools(config).call("claims_start", claim_id=state["claim_id"], force=state.get("force", False))
    if info["skip"]:
        return {"skip": info["reason"], "steps": ["start (skipped)"]}
    return {"claim": info["claim"], "policy": info["policy"], "customer_name": info["customer_name"],
            "documents": info["documents"], "steps": ["start"]}


async def read_documents(state: ClaimState, config) -> dict:
    results = []
    for doc in state["documents"]:
        try:
            results.append(await _tools(config).call("document_extract", document_id=doc["id"]))
        except Exception as e:
            results.append({"document_id": doc["id"], "doc_type": doc["doc_type"], "fields": {}, "error": str(e)})
    claim = {**state["claim"], "accident_date": date.fromisoformat(state["claim"]["accident_date"])}
    evidence = document_agent.check_evidence(claim, state["policy"], results)
    return {"documents": results, "evidence": evidence, "steps": ["document"]}


def after_start(state: ClaimState) -> str:
    return "end" if state.get("skip") else "document"


def after_documents(state: ClaimState):
    if state["evidence"]["missing_documents"]:
        return "request_documents"
    return ["policy", "duplicates"]  # run in parallel


async def request_documents(state: ClaimState, config) -> dict:
    result = await _tools(config).call("claims_request_documents", claim_id=state["claim_id"],
                                       missing_documents=state["evidence"]["missing_documents"])
    return {"decision": {"outcome": "more_info_requested", **result}, "steps": ["request_documents"]}


async def check_policy(state: ClaimState, config) -> dict:
    try:
        return {"policy_check": await _tools(config).call("policy_verify", claim_id=state["claim_id"]),
                "steps": ["policy"]}
    except Exception as e:
        return {"policy_check": None, "errors": {"policy": str(e)}, "steps": ["policy (failed)"]}


async def check_duplicates(state: ClaimState, config) -> dict:
    try:
        return {"duplicates": await _tools(config).call("claims_check_duplicates", claim_id=state["claim_id"]),
                "steps": ["duplicates"]}
    except Exception as e:
        return {"duplicates": None, "errors": {"duplicates": str(e)}, "steps": ["duplicates (failed)"]}


async def score_fraud(state: ClaimState, config) -> dict:
    try:
        return {"fraud": await _tools(config).call("fraud_score", claim_id=state["claim_id"]), "steps": ["fraud"]}
    except Exception as e:
        return {"fraud": None, "errors": {"fraud": str(e)}, "steps": ["fraud (unavailable)"]}


async def write_summary(state: ClaimState, config) -> dict:
    facts = summary_agent.build_facts(state["claim"], state["policy"], state["customer_name"], state["documents"],
                                      state.get("evidence"), state.get("policy_check"), state.get("duplicates"),
                                      state.get("fraud"))
    try:
        result = await asyncio.to_thread(summary_agent.write_summary, facts)
        await _tools(config).call("claims_save_summary", claim_id=state["claim_id"], **result)
        return {"summary": result, "steps": ["summary"]}
    except Exception as e:  # a missing summary does not block the decision (the summary never decides)
        return {"summary": None, "steps": [f"summary (failed: {str(e)[:120]})"]}


async def make_decision(state: ClaimState, config) -> dict:
    d = decide(DecisionInput(
        claimed_amount=float(state["claim"]["claimed_amount"]),
        auto_approve_limit=settings.auto_approve_limit,
        fraud_threshold=settings.fraud_risk_threshold,
        history_max_claims_per_year=settings.history_max_claims_per_year,
        policy_check=state.get("policy_check"), evidence=state.get("evidence"),
        duplicates=state.get("duplicates"), fraud=state.get("fraud"), errors=state.get("errors") or {}))
    recorded = await _tools(config).call("claims_record_decision", claim_id=state["claim_id"], outcome=d.outcome,
                                         rule_checks=d.rule_checks, reason=d.reason)
    return {"decision": {"outcome": d.outcome, "failed_rules": d.failed_rules, "reason": d.reason, **recorded},
            "steps": ["decide"]}


def after_decision(state: ClaimState) -> str:
    return "pay" if state["decision"]["outcome"] == "auto_approved" else "end"


async def pay(state: ClaimState, config) -> dict:
    try:
        return {"payment": await _tools(config).call("payment_pay", claim_id=state["claim_id"]), "steps": ["pay"]}
    except Exception as e:  # the claim stays Approved; a reviewer can retry the payment
        return {"payment": None, "errors": {"payment": str(e)}, "steps": ["pay (failed)"]}


def _timed(fn):
    """Adds the step's duration to its name in `steps`, e.g. "summary 1.8s" (shows slow steps in the log)."""
    @functools.wraps(fn)
    async def node(state, config):
        started = time.perf_counter()
        update = await fn(state, config)
        if update.get("steps"):
            update["steps"] = [f"{update['steps'][0]} {time.perf_counter() - started:.1f}s", *update["steps"][1:]]
        return update
    return node


def build_graph():
    g = StateGraph(ClaimState)
    g.add_node("start", _timed(start))
    g.add_node("document", _timed(read_documents))
    g.add_node("request_documents", _timed(request_documents))
    g.add_node("policy", _timed(check_policy))
    g.add_node("duplicates", _timed(check_duplicates))
    g.add_node("fraud", _timed(score_fraud))
    g.add_node("summary", _timed(write_summary))
    g.add_node("decide", _timed(make_decision))
    g.add_node("pay", _timed(pay))
    g.add_edge(START, "start")
    g.add_conditional_edges("start", after_start, {"end": END, "document": "document"})
    g.add_conditional_edges("document", after_documents, ["request_documents", "policy", "duplicates"])
    g.add_edge("request_documents", END)
    g.add_edge(["policy", "duplicates"], "fraud")  # waits for both
    g.add_edge("fraud", "summary")
    g.add_edge("summary", "decide")
    g.add_conditional_edges("decide", after_decision, {"pay": "pay", "end": END})
    g.add_edge("pay", END)
    return g.compile()


GRAPH = build_graph()


async def run_async(claim_id: int, force: bool = False) -> dict:
    async with ToolClient(system_token()) as tools:
        return await GRAPH.ainvoke({"claim_id": claim_id, "force": force, "steps": [], "errors": {}},
                                   {"configurable": {"tools": tools}})


def run_claim_workflow(claim_id: int, force: bool = False) -> dict:
    """Synchronous entry point (Celery task, FastAPI background task, tests)."""
    try:
        state = asyncio.run(run_async(claim_id, force))
    except Exception:
        log.exception("Workflow crashed for claim %s", claim_id)
        _mark_failed(claim_id)
        raise
    log.info("Claim %s workflow: %s", claim_id, " > ".join(state.get("steps", [])))
    return {"claim_id": claim_id, "steps": state.get("steps", []), "decision": state.get("decision"),
            "errors": state.get("errors", {}), "skipped": state.get("skip")}


def _mark_failed(claim_id: int) -> None:
    """A crash must never leave a claim stuck in Processing: hand it to a person."""
    from .db import connect
    from .events import audit, set_status
    with connect() as conn:
        row = conn.execute("SELECT status FROM claims WHERE id = %s", (claim_id,)).fetchone()
        if row and row["status"] == "Processing":
            set_status(conn, claim_id, "Pending review")
            audit(conn, "workflow", None, "workflow_failed", "claim", claim_id, {"note": "sent to review"})
