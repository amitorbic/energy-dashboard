"""The enrollment agent's addresses, under /enrollment-engine/agent. Attached to
the enrollment engine's router, so they have the same access rules."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_agent as agent
from controllers import enrollment_agent_rules as rules
from middleware.auth import require_auth
from utils.database import get_db

router = APIRouter(prefix="/agent")


async def _pending(db: AsyncSession, user: dict) -> dict:
    from routers.enrollment_engine import get_pending      # that file attaches this router
    return await get_pending(None, None, None, db, user)


async def _do(db: AsyncSession, action) -> dict:
    from routers.enrollment_engine import _change
    try:
        return await _change(db, action)
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@router.get("/queue")
async def get_queue(db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await agent.queue(db, await _pending(db, payload))


@router.get("/rejects/{response_id}")
async def get_reject(response_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, agent.explain_reject(db, response_id, await _pending(db, payload)))


class Question(BaseModel):
    question: str = Field(max_length=2000)


@router.post("/ask")
async def ask(body: Question, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, agent.ask(db, body.question, await _pending(db, payload)))


# ── Email drafts ──────────────────────────────────────────────────────────────

class NewEmail(BaseModel):
    template: Literal["rejected", "started", "leaving"]
    esi_id: str = Field(min_length=1, max_length=50)


class EmailText(BaseModel):
    to_address: Optional[str] = Field(None, max_length=255)
    subject: str = Field(max_length=255)
    body: str = Field(max_length=10000)


@router.get("/emails")
async def get_emails(status: Literal["DRAFT", "APPROVED", "DISCARDED"] = Query("DRAFT"),
                     db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await agent.list_emails(db, status)


@router.post("/emails")
async def new_email(body: NewEmail, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, agent.draft_email(db, body.template, body.esi_id, payload))


@router.put("/emails/{email_id}")
async def change_email(email_id: int, body: EmailText, db: AsyncSession = Depends(get_db),
                       payload: dict = Depends(require_auth)):
    return await _do(db, agent.edit_email(db, email_id, body.to_address, body.subject, body.body))


@router.post("/emails/{email_id}/approve")
async def approve_email(email_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    """Records the yes. Nothing is emailed."""
    return await _do(db, agent.decide_email(db, email_id, "APPROVED", payload))


@router.post("/emails/{email_id}/discard")
async def discard_email(email_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, agent.decide_email(db, email_id, "DISCARDED", payload))


# ── Rulebook ──────────────────────────────────────────────────────────────────

class RuleText(BaseModel):
    text: str = Field(max_length=2000)


class RetireRule(BaseModel):
    why: Optional[str] = Field(None, max_length=500)


@router.get("/rules")
async def get_rules(db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await rules.list_rules(db, payload)


@router.post("/rules")
async def add_rule(body: RuleText, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, rules.add(db, body.text, payload))


@router.put("/rules/{rule_id}")
async def edit_rule(rule_id: int, body: RuleText, db: AsyncSession = Depends(get_db),
                    payload: dict = Depends(require_auth)):
    return await _do(db, rules.edit(db, rule_id, body.text))


@router.post("/rules/{rule_id}/read")
async def read_rule(rule_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, rules.read_rule(db, rule_id))


@router.post("/rules/{rule_id}/approve")
async def approve_rule(rule_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, rules.approve(db, rule_id, payload))


@router.post("/rules/{rule_id}/retire")
async def retire_rule(rule_id: int, body: RetireRule, db: AsyncSession = Depends(get_db),
                      payload: dict = Depends(require_auth)):
    return await _do(db, rules.retire(db, rule_id, payload, body.why))
