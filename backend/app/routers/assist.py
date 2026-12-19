from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field

from ..agents import support
from ..auth import REVIEWERS, User, bearer, require_roles

router = APIRouter(tags=["assistant"])


class QuestionIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)
    policy_type: str = Field(default="comprehensive", pattern="^(comprehensive|own_damage|third_party)$")
    on_date: date | None = None   # the loss date: the wording valid on that day is searched (default: today)
    claim_id: int | None = None   # or a claim: its policy type, loss date and endorsements are used


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict] = []


@router.post("/policy/ask")
async def ask_policy(body: QuestionIn, creds: HTTPAuthorizationCredentials = Depends(bearer),
                     user: User = Depends(require_roles("customer", *REVIEWERS))):
    try:
        return await run_in_threadpool(support.answer_policy_question, creds.credentials, body.question, body.policy_type,
                                       body.on_date and body.on_date.isoformat(), body.claim_id)
    except (ValueError, PermissionError) as e:
        raise HTTPException(404, "Claim not found") from e


@router.post("/chat")
async def customer_chat(body: ChatIn, creds: HTTPAuthorizationCredentials = Depends(bearer),
                        user: User = Depends(require_roles("customer"))):
    if not creds:
        raise HTTPException(401, "Not logged in")
    # The token (not the message) decides whose data the assistant can read
    return await run_in_threadpool(support.customer_chat, creds.credentials, body.message, body.history)
