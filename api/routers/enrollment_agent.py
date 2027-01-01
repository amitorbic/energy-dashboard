"""The enrollment agent's addresses, under /enrollment-engine/agent. Attached to
the enrollment engine's router, so they have the same access rules."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_agent as agent
from controllers import enrollment_agent_rules as rules
from controllers import enrollment_audit as audit
from controllers import enrollment_calls as calls
from controllers import enrollment_outside as outside
from middleware.auth import require_auth
from utils.database import get_db

router = APIRouter(prefix="/agent")
MAX_CALL_AUDIO = 10 * 1024 * 1024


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


# ── A REP with its own enrollment and billing system ──────────────────────────

class OutsideMap(BaseModel):
    columns: dict[str, str] = Field(max_length=50)
    statuses: dict[str, Optional[str]] = Field(max_length=200)
    rate_unit: Optional[Literal["DOLLARS", "CENTS"]] = None


async def _file(file: UploadFile) -> bytes:
    from routers.enrollment_engine import _sheet
    return await _sheet(file)


@router.get("/outside")
async def get_outside(db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await outside.page(db, payload)


@router.post("/outside/check")
async def check_outside(file: UploadFile = File(...), mapping: Optional[str] = Form(None),
                        db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    """How the file is read and what loading would do. Saves nothing."""
    try:
        chosen = OutsideMap.model_validate_json(mapping).model_dump() if mapping else None
    except ValueError:
        raise HTTPException(status_code=422, detail="The chosen columns cannot be read")
    return await _do(db, outside.check(db, file.filename, await _file(file), chosen))


@router.post("/outside/approve")
async def approve_outside(body: OutsideMap, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, outside.approve(db, body.model_dump(), payload))


@router.post("/outside/load")
async def load_outside(file: UploadFile = File(...), expected: int = Form(...),
                       db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _do(db, outside.load(db, file.filename, await _file(file), expected, payload))


@router.get("/outside/todo")
async def outside_todo(db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    """What needs doing in their system, as a sheet with their column names."""
    try:
        data = await outside.sheet(db, await audit.open_rows(db), await calls.open_requests(db))
    except outside.EnrollmentError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="enrollment_to_do.xlsx"'})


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


# ── Calls (browser test calls, DEMO customers only) ───────────────────────────

class CallStart(BaseModel):
    customer_id: str = Field(min_length=1, max_length=50)
    caller: Literal["STAFF", "CUSTOMER"] = "CUSTOMER"
    purpose: str = Field("general", max_length=20)
    agent: str = Field("siya", max_length=20)


class Decision(BaseModel):
    done: bool
    note: Optional[str] = Field(None, max_length=500)


async def _call(db: AsyncSession, action):
    """Save it whole or not at all; the AI or voice service failing is a 502."""
    try:
        return await _do(db, action)
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/calls")
async def get_calls(db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await calls.page(db)


@router.post("/calls")
async def start_call(body: CallStart, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    who = agent.core.actor(payload)[1]
    return await _call(db, calls.start(db, body.customer_id, body.caller, body.purpose, body.agent, who))


@router.post("/calls/{call_id}/hear")
async def hear_call(call_id: int, audio: UploadFile = File(...), db: AsyncSession = Depends(get_db),
                    payload: dict = Depends(require_auth)):
    sound = await audio.read(MAX_CALL_AUDIO + 1)
    if len(sound) > MAX_CALL_AUDIO:
        raise HTTPException(status_code=413, detail="The recording is too long.")
    return await _call(db, calls.hear(db, call_id, sound, audio.filename or "turn.wav"))


@router.post("/calls/{call_id}/turn")
async def call_turn(call_id: int, words: str = Form(...), db: AsyncSession = Depends(get_db),
                    payload: dict = Depends(require_auth)):
    return await _call(db, calls.turn(db, call_id, words))


@router.get("/calls/{call_id}/speech")
async def call_speech(call_id: int, filler: Optional[int] = Query(None, ge=0, le=2), practice: bool = False,
                      db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    """The agent's last words as sound (16-bit mono, 24 kHz), streamed."""
    try:
        sound = await calls.speech(db, call_id, filler, practice)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return StreamingResponse(sound, media_type="application/octet-stream", headers={"Cache-Control": "no-store"})


@router.post("/calls/{call_id}/end")
async def end_call(call_id: int, db: AsyncSession = Depends(get_db), payload: dict = Depends(require_auth)):
    return await _call(db, calls.end(db, call_id))


@router.post("/calls/requests/{request_id}/decide")
async def decide_request(request_id: int, body: Decision, db: AsyncSession = Depends(get_db),
                         payload: dict = Depends(require_auth)):
    """Records the decision only; the person makes the change on its own screen."""
    return await _do(db, calls.decide(db, request_id, body.done, body.note, agent.core.actor(payload)[1]))
