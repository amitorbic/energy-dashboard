"""The payment audit and the payment agent, under /api/payments. Mounted before
the payments router, whose /{payment_id} would take these addresses."""
from datetime import date
from typing import Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import payment_agent as agent, payment_agent_rules as rules, payment_audit as audit
from middleware.auth import require_admin, require_auth
from routers.payment import _actor, _real_reason
from schemas.payment import ReasonBody
from utils.database import get_db

router = APIRouter(prefix="/api/payments", tags=["payment-agent"])


async def _do(db: AsyncSession, work, commit: bool = False):
    """A refused change is told to the person as it is; nothing is saved."""
    try:
        out = await work
        if commit:
            await db.commit()
        return out
    except PermissionError as e:
        await db.rollback()
        raise HTTPException(status_code=403, detail=str(e))
    except LookupError as e:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(e))
    except (ValueError, rules.RuleError) as e:           # ValueError: PaymentRefused and LedgerError
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))


# ── Audit ────────────────────────────────────────────────────────────────────

class MarkBody(ReasonBody):
    ref: str = Field(..., max_length=120)
    fingerprint: str = Field(..., min_length=64, max_length=64)


@router.get("/audit")
async def get_audit(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Every check with its counts. Reads only."""
    return await audit.checks(db)


@router.get("/audit/findings")
async def get_findings(check: str, show: Literal["open", "looked_at"] = "open", limit: int = Query(200, ge=1, le=500),
                       offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, audit.findings(db, check, show, limit, offset))


@router.get("/audit/summary")
async def get_summary(start: date, end: date, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """What was posted in the period by kind, and who did what."""
    out = await _do(db, audit.summary(db, start, end))
    return {**out, "people": await audit.people(db, start, end)}


@router.post("/audit/marks")
async def post_mark(body: MarkBody, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    await _do(db, audit.mark(db, body.ref, body.fingerprint, _real_reason(body), _actor(user)))
    return {"ok": True}


@router.delete("/audit/marks")
async def delete_mark(ref: str, db: AsyncSession = Depends(get_db), admin: dict = Depends(require_admin)):
    await audit.unmark(db, ref)
    return {"ok": True}


# ── Agent ────────────────────────────────────────────────────────────────────

class ReturnedBody(BaseModel):
    lines: str = Field(..., max_length=200_000)


class ConfirmReturned(BaseModel):
    payment_id: int


class ConfirmFee(ReasonBody):
    amount: Union[str, float]  # as typed; checked in controllers.adjustments


class RuleText(BaseModel):
    rule_text: str = Field(..., max_length=rules.MAX_LEN + 200)


class RetireBody(BaseModel):
    why: Optional[str] = Field(None, max_length=500)


@router.get("/agent/today")
async def get_today(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await agent.today(db)


@router.get("/agent/suggestions")
async def get_suggestions(show: Literal["pending", "decided"] = "pending", limit: int = Query(200, ge=1, le=500),
                          offset: int = Query(0, ge=0), db: AsyncSession = Depends(get_db),
                          user: dict = Depends(require_auth)):
    return await agent.list_suggestions(db, show, limit, offset)


@router.post("/agent/returned")
async def post_returned(body: ReturnedBody, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """The bank's returned payments, one per line."""
    return await _do(db, agent.add_returned(db, body.lines, _actor(user)))


@router.post("/agent/suggestions/{sid}/returned")
async def confirm_returned(sid: int, body: ConfirmReturned, db: AsyncSession = Depends(get_db),
                           user: dict = Depends(require_auth)):
    return {"payment_id": await _do(db, agent.confirm_returned(db, sid, body.payment_id, _actor(user)))}


@router.post("/agent/suggestions/{sid}/fee")
async def confirm_fee(sid: int, body: ConfirmFee, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return {"entry_id": await _do(db, agent.confirm_fee(db, sid, body.amount, _real_reason(body), _actor(user)))}


@router.post("/agent/suggestions/{sid}/decline")
async def decline(sid: int, body: ReasonBody, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    await _do(db, agent.decline(db, sid, _real_reason(body), _actor(user)))
    return {"ok": True}


@router.get("/agent/rules")
async def get_rules(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await rules.list_rules(db, user)


@router.post("/agent/rules")
async def post_rule(body: RuleText, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.add(db, body.rule_text, user), commit=True)


@router.put("/agent/rules/{rule_id}")
async def put_rule(rule_id: int, body: RuleText, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.edit(db, rule_id, body.rule_text), commit=True)


@router.post("/agent/rules/{rule_id}/read")
async def read_rule(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.read_rule(db, rule_id), commit=True)


@router.post("/agent/rules/{rule_id}/approve")
async def approve_rule(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.approve(db, rule_id, user), commit=True)


@router.post("/agent/rules/{rule_id}/retire")
async def retire_rule(rule_id: int, body: RetireBody, db: AsyncSession = Depends(get_db),
                      user: dict = Depends(require_auth)):
    return await _do(db, rules.retire(db, rule_id, user, body.why), commit=True)
