from __future__ import annotations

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


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict] = []


@router.post("/policy/ask")
async def ask_policy(body: QuestionIn, creds: HTTPAuthorizationCredentials = Depends(bearer),
                     user: User = Depends(require_roles("customer", *REVIEWERS))):
    return await run_in_threadpool(support.answer_policy_question, creds.credentials, body.question, body.policy_type)


@router.post("/chat")
async def customer_chat(body: ChatIn, creds: HTTPAuthorizationCredentials = Depends(bearer),
                        user: User = Depends(require_roles("customer"))):
    if not creds:
        raise HTTPException(401, "Not logged in")
    # The token (not the message) decides whose data the assistant can read
    return await run_in_threadpool(support.customer_chat, creds.credentials, body.message, body.history)
