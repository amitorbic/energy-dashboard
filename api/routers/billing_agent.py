"""The billing agent's addresses, under /billing-engine/agent. Attached to the
billing engine's router, so they have the same access rules."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import billing_agent as agent
from controllers import billing_agent_rules as rules
from controllers import billing_calls as calls
from middleware.auth import require_auth
from utils.database import get_db

router = APIRouter(prefix="/agent")
MAX_CALL_AUDIO = 10 * 1024 * 1024


def _who(user: dict) -> str:
    return str(user.get("username") or user.get("email") or user.get("user_id") or "unknown")


async def _do(db: AsyncSession, action):
    """Run a change and commit it; a refused one is rolled back with its reason."""
    try:
        out = await action
        await db.commit()
        return out
    except PermissionError as e:
        await db.rollback()
        raise HTTPException(status_code=403, detail=str(e))
    except (LookupError, calls.NotFound) as e:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(e))
    except (rules.RuleError, calls.CallError) as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    except calls.CallProviderError as e:
        await db.rollback()
        raise HTTPException(status_code=502, detail=str(e))


# ── Daily work ───────────────────────────────────────────────────────────────

@router.get("/today")
async def get_today(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """What waits at each billing step. Reads only."""
    return await agent.today(db)


# ── Rulebook ─────────────────────────────────────────────────────────────────

class RuleText(BaseModel):
    rule_text: str = Field(..., max_length=rules.MAX_LEN + 200)


class RetireBody(BaseModel):
    why: Optional[str] = Field(None, max_length=500)


@router.get("/rules")
async def get_rules(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await rules.list_rules(db, user)


@router.post("/rules")
async def post_rule(body: RuleText, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.add(db, body.rule_text, user))


@router.put("/rules/{rule_id}")
async def put_rule(rule_id: int, body: RuleText, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.edit(db, rule_id, body.rule_text))


@router.post("/rules/{rule_id}/read")
async def read_rule(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.read_rule(db, rule_id))


@router.post("/rules/{rule_id}/approve")
async def approve_rule(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, rules.approve(db, rule_id, user))


@router.post("/rules/{rule_id}/retire")
async def retire_rule(rule_id: int, body: RetireBody, db: AsyncSession = Depends(get_db),
                      user: dict = Depends(require_auth)):
    return await _do(db, rules.retire(db, rule_id, user, body.why))


# ── Billing calls (browser test calls, DEMO customers only) ─────────────────

class CallStart(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=50)
    agent: str = "siya"


class Decision(BaseModel):
    approve: bool
    note: Optional[str] = Field(None, max_length=500)


@router.get("/calls")
async def get_calls(limit: int = Query(100, ge=1, le=500), db: AsyncSession = Depends(get_db),
                    user: dict = Depends(require_auth)):
    return await calls.list_calls(db, limit)


@router.get("/calls/demo-customers")
async def get_demo_customers(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await calls.demo_customers(db)


@router.post("/calls")
async def start_call(body: CallStart, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, calls.start(db, body.customer_id, _who(user), speaker=body.agent))


@router.post("/calls/{call_id}/hear")
async def hear(call_id: int, audio: UploadFile = File(...), db: AsyncSession = Depends(get_db),
               user: dict = Depends(require_auth)):
    sound = await audio.read(MAX_CALL_AUDIO + 1)
    if len(sound) > MAX_CALL_AUDIO:
        raise HTTPException(status_code=413, detail="The recording is too long.")
    return await _do(db, calls.hear(db, call_id, sound, audio.filename or "turn.webm"))


@router.post("/calls/{call_id}/turn")
async def turn(call_id: int, words: str = Form(...), db: AsyncSession = Depends(get_db),
               user: dict = Depends(require_auth)):
    return await _do(db, calls.turn(db, call_id, words))


@router.get("/calls/{call_id}/speech")
async def speech(call_id: int, filler: Optional[int] = Query(None, ge=0, le=2), practice: bool = False,
                 db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """The agent's last words as sound (16-bit mono, 24 kHz), streamed."""
    sound = await _do(db, calls.speech(db, call_id, filler, practice))
    return StreamingResponse(sound, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.post("/calls/{call_id}/end")
async def end_call(call_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, calls.end(db, call_id))


@router.post("/calls/{call_id}/handled")
async def handled(call_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await _do(db, calls.mark_handled(db, call_id, _who(user)))


@router.post("/requests/{request_id}/decide")
async def decide(request_id: int, body: Decision, db: AsyncSession = Depends(get_db),
                 user: dict = Depends(require_auth)):
    """Records the decision only; the person makes the change on its own screen."""
    return await _do(db, calls.decide_request(db, request_id, body.approve, _who(user), body.note))
