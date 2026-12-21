# =============================================================================
# routers/collections.py
# =============================================================================

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Optional, List
from datetime import date
import pandas as pd
import io
import tempfile
import os
import json
from sqlalchemy import text

from utils.database import get_db
from models.collections import (
    CollectionsAccount,
    CollectionsTimeline,
    CollectionsApprovalQueue,
    CollectionsETF,
    ActorType,
    ApprovalStatus,
)
from schemas.collections import (
    CollectionsAccountCreate,
    CollectionsAccountUpdate,
    CollectionsAccountResponse,
    CollectionsAccountListRow,
    CollectionsListResponse,
    TimelineEntryResponse,
    AddNoteRequest,
    StageChangeRequest,
    ApprovalQueueResponse,
    ApprovalListResponse,
    ApprovalReviewRequest,
    RequestApprovalRequest,
    ARRExposureRow,
    AgingBucketRow,
    CollectionsDashboardSummary,
    DNPNoticeRequest,
    DNPExecuteRequest,
    DnpRequestSummary,
    DemandLetterRequest,
    ETFDetailResponse,
    ETFNegotiationUpdate,
    ARImportPreviewResponse,
    ARImportCommitResponse,
)
from controllers.collections import (
    get_account,
    get_account_by_esiid,
    list_accounts,
    create_account,
    update_account,
    change_stage,
    send_dnp_notice,
    execute_dnp,
    get_latest_dnp_request,
    get_pending_approvals,
    review_approval,
    is_promise_approval,
    get_timeline,
    add_note,
    get_arr_exposure,
    get_aging_buckets,
    get_dashboard_summary,
    update_etf_status,
    process_ar_import,
    CollectionsNotFound,
    CollectionsConflict,
    CollectionsRuleViolation,
)
from middleware.auth import require_auth

TEMP_UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "orbic_uploads")
os.makedirs(TEMP_UPLOAD_DIR, exist_ok=True)
router = APIRouter(prefix="/api/collections", tags=["collections"])


def _actor(user: dict) -> str:
    """Who is acting, for the timeline / approval audit trail."""
    return str(user.get("username") or user.get("email") or user.get("user_id") or "unknown")


def _http(e: ValueError) -> HTTPException:
    """Map controller errors to proper HTTP codes instead of a bare 500."""
    if isinstance(e, CollectionsNotFound):
        return HTTPException(status_code=404, detail=str(e))
    if isinstance(e, CollectionsConflict):
        return HTTPException(status_code=409, detail=str(e))
    return HTTPException(status_code=400, detail=str(e))


# =============================================================================
# DASHBOARD
# =============================================================================


@router.get("/dashboard", response_model=CollectionsDashboardSummary)
async def dashboard(db: AsyncSession = Depends(get_db)):
    data = await get_dashboard_summary(db)
    return CollectionsDashboardSummary(**data)


# =============================================================================
# ACCOUNTS — LIST
# =============================================================================


@router.get("/accounts", response_model=CollectionsListResponse)
async def list_collections_accounts(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    track: Optional[str] = Query(None),
    stage: Optional[str] = Query(None),
    tier: Optional[str] = Query(None),
    assigned_to: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    etf_flag: Optional[bool] = Query(None),
    is_legal: Optional[bool] = Query(None),
    is_flagged: Optional[bool] = Query(None),
    days_min: Optional[int] = Query(None),
    days_max: Optional[int] = Query(None),
    broker_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    total, rows = await list_accounts(
        db=db,
        page=page,
        page_size=page_size,
        track=track,
        stage=stage,
        tier=tier,
        assigned_to=assigned_to,
        search=search,
        etf_flag=etf_flag,
        is_legal=is_legal,
        is_flagged=is_flagged,
        days_min=days_min,
        days_max=days_max,
        broker_id=broker_id,
    )
    return CollectionsListResponse(
        total=total,
        page=page,
        page_size=page_size,
        results=[CollectionsAccountListRow.model_validate(r) for r in rows],
    )


# =============================================================================
# ACCOUNTS — SINGLE
# =============================================================================


@router.get("/accounts/{account_id}", response_model=CollectionsAccountResponse)
async def get_collections_account(
    account_id: int,
    db: AsyncSession = Depends(get_db),
):
    account = await get_account(db, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    result = CollectionsAccountResponse.model_validate(account)
    latest = await get_latest_dnp_request(db, account_id)
    if latest:
        result.latest_dnp_request = DnpRequestSummary(**latest)
    return result


@router.get("/accounts/esiid/{esiid}", response_model=CollectionsAccountResponse)
async def get_account_by_esiid_route(
    esiid: str,
    db: AsyncSession = Depends(get_db),
):
    account = await get_account_by_esiid(db, esiid)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return account


# =============================================================================
# ACCOUNTS — CREATE / UPDATE
# =============================================================================


@router.post("/accounts", response_model=CollectionsAccountResponse, status_code=201)
async def create_collections_account(
    payload: CollectionsAccountCreate,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    try:
        return await create_account(db, payload.model_dump(), _actor(user))
    except ValueError as e:
        raise _http(e)


@router.patch("/accounts/{account_id}", response_model=CollectionsAccountResponse)
async def update_collections_account(
    account_id: int,
    payload: CollectionsAccountUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    data = {k: v for k, v in payload.model_dump().items() if v is not None}
    try:
        return await update_account(db, account_id, data, _actor(user))
    except ValueError as e:
        raise _http(e)


# =============================================================================
# STAGE CHANGE
# =============================================================================


@router.post("/accounts/{account_id}/stage", response_model=CollectionsAccountResponse)
async def change_account_stage(
    account_id: int,
    payload: StageChangeRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    try:
        return await change_stage(
            db=db,
            account_id=account_id,
            new_stage=payload.new_stage,
            reason=payload.reason,
            changed_by=_actor(user),
        )
    except ValueError as e:
        raise _http(e)


# =============================================================================
# TIMELINE
# =============================================================================


@router.get(
    "/accounts/{account_id}/timeline", response_model=List[TimelineEntryResponse]
)
async def get_account_timeline(
    account_id: int,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    entries = await get_timeline(db, account_id, limit)
    return entries


@router.post("/accounts/{account_id}/notes", response_model=TimelineEntryResponse)
async def add_account_note(
    account_id: int,
    payload: AddNoteRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    try:
        return await add_note(db, account_id, payload.note, _actor(user))
    except ValueError as e:
        raise _http(e)


# =============================================================================
# DNP WORKFLOW
# =============================================================================


@router.post("/accounts/{account_id}/dnp-notice", response_model=ApprovalQueueResponse)
async def request_dnp_notice(
    account_id: int,
    payload: DNPNoticeRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Queue DNP notice for human approval. The PUC 10-day clock starts on approval."""
    try:
        approval = await send_dnp_notice(db, account_id, payload.reason, _actor(user))
    except ValueError as e:
        raise _http(e)
    account = await get_account(db, account_id)
    result = ApprovalQueueResponse.model_validate(approval)
    result.customer_name = account.customer_name
    result.esiid = account.esiid
    result.track = account.track
    result.stage = account.stage
    result.total_due = account.total_due
    result.days_overdue = account.days_overdue
    result.delinquency_tier = account.delinquency_tier
    return result


@router.post(
    "/accounts/{account_id}/dnp-execute", response_model=CollectionsAccountResponse
)
async def execute_dnp_action(
    account_id: int,
    payload: DNPExecuteRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Execute DNP. HUMAN ONLY. Approved notice + PUC eligibility date enforced."""
    if not payload.confirmed:
        raise HTTPException(status_code=400, detail="Must confirm=true to execute DNP")
    try:
        return await execute_dnp(db, account_id, _actor(user), payload.notes)
    except ValueError as e:
        raise _http(e)


# =============================================================================
# ETF
# =============================================================================


@router.get("/accounts/{account_id}/etf", response_model=ETFDetailResponse)
async def get_etf_detail(
    account_id: int,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(CollectionsETF).where(CollectionsETF.account_id == account_id)
    )
    etf = result.scalar_one_or_none()
    if not etf:
        raise HTTPException(status_code=404, detail="No ETF record for this account")
    return etf


@router.patch("/accounts/{account_id}/etf", response_model=CollectionsAccountResponse)
async def update_etf(
    account_id: int,
    new_status: str = Query(..., description="WAIVED | COLLECTED | NEGOTIATING"),
    notes: Optional[str] = Query(None),
    amount: Optional[float] = Query(None),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    try:
        return await update_etf_status(
            db, account_id, new_status, _actor(user), notes, amount
        )
    except ValueError as e:
        raise _http(e)


# =============================================================================
# APPROVAL QUEUE
# =============================================================================


@router.get("/approvals", response_model=ApprovalListResponse)
async def list_approvals(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    risk_level: Optional[str] = Query(None),
    action_type: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    total, rows = await get_pending_approvals(
        db, page, page_size, risk_level, action_type
    )
    enriched = []
    for r in rows:
        account = await get_account(db, r.account_id)
        item = ApprovalQueueResponse.model_validate(r)
        if account:
            item.customer_name = account.customer_name
            item.esiid = account.esiid
            item.track = account.track
            item.stage = account.stage
            item.total_due = account.total_due
            item.days_overdue = account.days_overdue
            item.delinquency_tier = account.delinquency_tier
            item.broker_name = account.broker_name
        enriched.append(item)

    return {"total": total, "page": page, "page_size": page_size, "results": enriched}


@router.patch("/approvals/{approval_id}", response_model=ApprovalQueueResponse)
async def review_approval_action(
    approval_id: int,
    payload: ApprovalReviewRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    try:
        approval = await review_approval(
            db=db,
            approval_id=approval_id,
            decision=payload.decision,
            reviewed_by=_actor(user),
            reviewer_notes=payload.reviewer_notes,
            is_manager=letters.is_manager(user.get("role")),
        )
    except ValueError as e:
        raise _http(e)
    if is_promise_approval(approval):
        await agent.redecide(db, approval.account_id)
        await db.refresh(approval)
    # An approved DNP review issues the disconnection notice (local outbox only)
    # and moves the account's playbook on to the notice wait.
    if str(getattr(approval.status, "value", approval.status)) == "APPROVED" and \
            str(getattr(approval.action_type, "value", approval.action_type)) == "SEND_DNP_NOTICE":
        from controllers import collections_letters as _letters
        from controllers import collections_agent as _agent
        await _letters.issue_dnp_notice(db, approval.account_id, approval.id, _actor(user))
        await _agent.redecide(db, approval.account_id)
        await db.refresh(approval)
    return approval


# =============================================================================
# ARR / REPORTING
# =============================================================================


@router.get("/reports/arr-exposure", response_model=List[ARRExposureRow])
async def arr_exposure(db: AsyncSession = Depends(get_db)):
    rows = await get_arr_exposure(db)
    return [ARRExposureRow(**r) for r in rows]


@router.get("/reports/exposure")
async def exposure_report(db: AsyncSession = Depends(get_db)):
    """Balance and yearly revenue at risk, by tier, broker and segment."""
    from controllers.collections import get_exposure_report

    return await get_exposure_report(db)


@router.get("/reports/aging", response_model=List[AgingBucketRow])
async def aging_report(db: AsyncSession = Depends(get_db)):
    rows = await get_aging_buckets(db)
    return [AgingBucketRow(**r) for r in rows]


@router.get("/reports/aging-history")
async def aging_history_report(
    weeks: int = Query(0, ge=0, le=1000, description="Last N weeks; 0 = all"),
    db: AsyncSession = Depends(get_db),
):
    """Aging from the weekly AR snapshots: latest week split + weekly trend."""
    from controllers.collections import get_aging_report

    return await get_aging_report(db, weeks)


@router.get("/reports/etf-open")
async def etf_open_report(db: AsyncSession = Depends(get_db)):
    from controllers.collections import get_etf_open

    return await get_etf_open(db)


# =============================================================================
# AGENT — STEP 1: PLAYBOOK DECISIONS AND THE WORK QUEUE (sends nothing)
# =============================================================================

from pydantic import BaseModel, Field as _Field
from controllers import collections_agent as agent
from utils import collections_playbook as playbook


class CompleteStepRequest(BaseModel):
    step_key: str = _Field(..., max_length=40)
    outcome: str = _Field("DONE", max_length=20)   # DONE | NO_ANSWER | SKIPPED
    note: Optional[str] = _Field(None, max_length=2000)
    contact_email: Optional[str] = _Field(None, max_length=255)
    contact_phone: Optional[str] = _Field(None, max_length=50)


class PromiseRequest(BaseModel):
    promise_date: date
    route: Optional[str] = _Field(None, max_length=10)   # PLAN | APPROVAL, when after the DNP date
    pay_now: Optional[float] = None
    note: Optional[str] = _Field(None, max_length=2000)


@router.get("/agent/queue")
async def agent_queue(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Every open account's next step, grouped into today / upcoming / waiting."""
    return await agent.get_queue(db)


@router.post("/agent/run")
async def agent_run(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Re-decide every open account. Reads billing/payments; sends nothing."""
    return await agent.run_playbook(db)


@router.post("/agent/daily")
async def agent_daily(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Run the day: decide, draft what is due, release the Automatic letters to the local outbox."""
    from controllers import collections_daily as daily
    try:
        return await daily.run_daily(db, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.get("/agent/runs")
async def agent_runs(limit: int = Query(10, ge=1, le=100), db: AsyncSession = Depends(get_db),
                     user: dict = Depends(require_auth)):
    """The latest daily runs, newest first."""
    from controllers import collections_daily as daily
    return await daily.list_runs(db, limit)


@router.get("/agent/playbook")
async def agent_playbook(user: dict = Depends(require_auth)):
    """The rules in plain words: steps, red flags, state compliance profiles."""
    return playbook.describe()


@router.post("/agent/accounts/{account_id}/complete")
async def agent_complete(
    account_id: int,
    payload: CompleteStepRequest,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Record that a person did (or skipped) the account's current step."""
    try:
        return await agent.complete_step(
            db, account_id, payload.step_key, payload.outcome, _actor(user),
            note=payload.note,
            contact_email=payload.contact_email, contact_phone=payload.contact_phone,
        )
    except ValueError as e:
        raise _http(e)


@router.post("/agent/accounts/{account_id}/promise")
async def agent_promise(
    account_id: int, payload: PromiseRequest,
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    """The customer promised to pay. Too late for the DNP date = plan or approval."""
    try:
        return await agent.record_promise(
            db, account_id, payload.promise_date, _actor(user),
            route=payload.route, pay_now=payload.pay_now, note=payload.note)
    except ValueError as e:
        raise _http(e)


@router.post("/agent/accounts/{account_id}/redecide")
async def agent_redecide(
    account_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)
):
    """Re-run the playbook for one account, e.g. after a DNP review request."""
    return await agent.redecide(db, account_id)


# =============================================================================
# AGENT — STEP 2: LETTERS AND THE LOCAL OUTBOX (nothing is emailed)
# =============================================================================

from controllers import collections_calls as calls
from controllers import collections_letters as letters
from controllers import collections_replies as replies
from controllers import collections_bench as bench
from utils import collections_bench as bench_situations


class DraftRequest(BaseModel):
    template_key: Optional[str] = _Field(None, max_length=40)   # None = the current step's letter


class DraftEditRequest(BaseModel):
    subject: str = _Field(..., max_length=300)
    body: str = _Field(..., max_length=60000)


class DiscardRequest(BaseModel):
    reason: Optional[str] = _Field(None, max_length=1000)


class LetterModeRequest(BaseModel):
    mode: str = _Field(..., max_length=10)   # REVIEW | AUTO


MAX_CALL_AUDIO = 10 * 1024 * 1024     # 30 seconds of speech is well under 1 MB


class ReplyRequest(BaseModel):
    body: str = _Field(..., min_length=1, max_length=40000)
    from_email: Optional[str] = _Field(None, max_length=255)   # who sent it: only the email on record can stop letters


class CallStart(BaseModel):
    record_result: bool = True
    agent: str = "siya"     # who speaks: siya (Indian English) or iris (American)


@router.get("/agent/calls")
async def agent_calls(limit: int = Query(100, ge=1, le=500), db: AsyncSession = Depends(get_db),
                      user: dict = Depends(require_auth)):
    """Calls the agent made, the ones a person has to follow up first."""
    return await calls.list_calls(db, limit)


@router.post("/agent/accounts/{account_id}/call")
async def agent_call_start(account_id: int, body: CallStart, db: AsyncSession = Depends(get_db),
                           user: dict = Depends(require_auth)):
    """Start a test call in the browser. DEMO accounts only; no phone is dialed."""
    try:
        return await calls.start(db, account_id, _actor(user), body.record_result, speaker=body.agent)
    except ValueError as e:
        raise _http(e)


@router.post("/agent/calls/{call_id}/hear")
async def agent_call_hear(call_id: int, audio: UploadFile = File(...), db: AsyncSession = Depends(get_db),
                          user: dict = Depends(require_auth)):
    """What the customer said so far, as text. Nothing is answered or saved yet."""
    try:
        sound = await audio.read(MAX_CALL_AUDIO + 1)
        if len(sound) > MAX_CALL_AUDIO:
            raise HTTPException(status_code=413, detail="The recording is too long.")
        return await calls.hear(db, call_id, sound, audio.filename or "turn.webm")
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/calls/{call_id}/turn")
async def agent_call_turn(call_id: int, words: str = Form(...), db: AsyncSession = Depends(get_db),
                          user: dict = Depends(require_auth)):
    """What the customer said; returns the agent's answer."""
    try:
        return await calls.turn(db, call_id, words)
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except ValueError as e:
        raise _http(e)


@router.get("/agent/calls/{call_id}/speech")
async def agent_call_speech(call_id: int, filler: Optional[int] = Query(None, ge=0, le=2), practice: bool = False,
                            db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """The agent's last words as sound (16-bit mono, 24 kHz), streamed while the voice is being made.
    With `filler`, one of the short words said while the answer is worked out. `practice` uses OpenAI's voice
    instead of Cartesia's."""
    try:
        return StreamingResponse(await calls.speech(db, call_id, filler, practice), media_type="application/octet-stream",
                                 headers={"Cache-Control": "no-store"})
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/calls/{call_id}/end")
async def agent_call_end(call_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Hang up and record the result."""
    try:
        return await calls.end(db, call_id)
    except ValueError as e:
        raise _http(e)


@router.post("/agent/calls/{call_id}/handled")
async def agent_call_handled(call_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """A person dealt with what the call handed over."""
    try:
        return await calls.mark_handled(db, call_id, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.get("/agent/replies")
async def agent_replies(limit: int = Query(100, ge=1, le=500), db: AsyncSession = Depends(get_db),
                        user: dict = Depends(require_auth)):
    """Customer emails the agent read, the ones a person has to follow up first."""
    return await replies.list_replies(db, limit)


@router.post("/agent/accounts/{account_id}/reply")
async def agent_reply_read(account_id: int, body: ReplyRequest, db: AsyncSession = Depends(get_db),
                           user: dict = Depends(require_auth)):
    """Read a pasted customer email and act on it. DEMO accounts only; the answer is drafted, never emailed."""
    try:
        return await replies.read(db, account_id, body.body, _actor(user), from_email=body.from_email)
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/replies/{reply_id}/handled")
async def agent_reply_handled(reply_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """A person dealt with what the email handed over."""
    try:
        return await replies.mark_handled(db, reply_id, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.get("/agent/letters")
async def agent_letters(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Every template: wording, merge fields, where it came from, and its send mode."""
    out = await letters.list_templates(db)
    out["is_manager"] = letters.is_admin(user.get("role"))      # who may change the send mode
    return out


@router.put("/agent/letters/{template_key}/mode")
async def agent_letter_mode(
    template_key: str, payload: LetterModeRequest,
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    try:
        return await letters.set_mode(db, template_key, payload.mode, _actor(user), user.get("role"))
    except ValueError as e:
        raise _http(e)


# ---- the agent's rulebook ---------------------------------------------------

from controllers import collections_rules as rulebook
from utils import ai_provider


class RuleTextRequest(BaseModel):
    text: str = _Field(..., min_length=1, max_length=2000)


class RuleRetireRequest(BaseModel):
    why: Optional[str] = _Field(None, max_length=500)


class AISettingRequest(BaseModel):
    provider: str = _Field(..., max_length=10)
    local_model: Optional[str] = _Field(None, max_length=80)


def _manager_only(user: dict, what: str):
    if not letters.is_manager(user.get("role")):
        raise HTTPException(status_code=403, detail=f"Only a manager can {what}.")


@router.get("/agent/bench")
async def agent_bench(user: dict = Depends(require_auth)):
    """The practice situations: made-up customers the agent is tried on."""
    return {"situations": bench_situations.listing()}


@router.post("/agent/bench/{key}/run")
async def agent_bench_run(key: str, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Try the agent on one situation, on a demo account. Nothing is saved or sent."""
    try:
        return await bench.run(db, key)
    except calls.CallProviderError as e:
        raise HTTPException(status_code=502, detail=str(e))
    except ValueError as e:
        raise _http(e)


@router.get("/agent/rules")
async def agent_rules(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """The rulebook, the settings the rules have changed, and which AI reads them."""
    out = await rulebook.list_rules(db)
    out["is_manager"] = letters.is_manager(user.get("role"))
    out["is_admin"] = letters.is_admin(user.get("role"))
    return out


@router.post("/agent/rules")
async def agent_rule_add(body: RuleTextRequest, db: AsyncSession = Depends(get_db),
                         user: dict = Depends(require_auth)):
    try:
        return await rulebook.add(db, body.text, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.put("/agent/rules/{rule_id}")
async def agent_rule_edit(rule_id: int, body: RuleTextRequest, db: AsyncSession = Depends(get_db),
                          user: dict = Depends(require_auth)):
    try:
        return await rulebook.edit(db, rule_id, body.text, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/rules/{rule_id}/read")
async def agent_rule_read(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """The agent reads the rule and says how it will follow it (and what it would change on test accounts)."""
    try:
        return await rulebook.read_rule(db, rule_id, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/rules/{rule_id}/approve")
async def agent_rule_approve(rule_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    _manager_only(user, "approve a rule")
    try:
        return await rulebook.approve(db, rule_id, _actor(user))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/rules/{rule_id}/retire")
async def agent_rule_retire(rule_id: int, body: RuleRetireRequest, db: AsyncSession = Depends(get_db),
                            user: dict = Depends(require_auth)):
    _manager_only(user, "retire a rule")
    try:
        return await rulebook.retire(db, rule_id, _actor(user), body.why)
    except ValueError as e:
        raise _http(e)


@router.get("/agent/ai")
async def agent_ai(db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Which AI reads emails and rules, and the models installed in the local AI."""
    return ai_provider.shown(await ai_provider.current(db), await ai_provider.local_models())


@router.put("/agent/ai")
async def agent_ai_set(body: AISettingRequest, db: AsyncSession = Depends(get_db),
                       user: dict = Depends(require_auth)):
    if not letters.is_admin(user.get("role")):
        raise HTTPException(status_code=403, detail="Only an admin can change which AI the agent uses.")
    try:
        local = await ai_provider.local_models()
        provider, model = ai_provider.unshown(body.provider, body.local_model, local["models"])
        return ai_provider.shown(await ai_provider.save(db, provider, model, _actor(user)), local)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/agent/accounts/{account_id}/preview")
async def agent_preview(
    account_id: int, template_key: Optional[str] = Query(None, max_length=40),
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    """Render a letter or call script for the account without saving it."""
    try:
        return await letters.preview(db, account_id, template_key)
    except ValueError as e:
        raise _http(e)


@router.post("/agent/accounts/{account_id}/draft")
async def agent_draft(
    account_id: int, payload: DraftRequest,
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    """Draft the current step's letter (or a chosen one) into the local outbox."""
    try:
        return await letters.draft(db, account_id, _actor(user), payload.template_key)
    except ValueError as e:
        raise _http(e)


@router.get("/agent/outbox")
async def agent_outbox(
    status: Optional[str] = Query(None, max_length=20),
    account_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    out = await letters.list_outbox(db, status=status, account_id=account_id)
    out["is_manager"] = letters.is_manager(user.get("role"))
    return out


@router.get("/agent/outbox/{outbox_id}")
async def agent_outbox_item(
    outbox_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    try:
        return await letters.get_item(db, outbox_id)
    except ValueError as e:
        raise _http(e)


@router.patch("/agent/outbox/{outbox_id}")
async def agent_outbox_edit(
    outbox_id: int, payload: DraftEditRequest,
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    try:
        return await letters.update_draft(db, outbox_id, payload.subject, payload.body)
    except ValueError as e:
        raise _http(e)


@router.post("/agent/outbox/{outbox_id}/release")
async def agent_outbox_release(
    outbox_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    """Release a reviewed draft to the local outbox (not emailed) and record it."""
    try:
        return await letters.release(db, outbox_id, _actor(user), user.get("role"))
    except ValueError as e:
        raise _http(e)


@router.post("/agent/outbox/{outbox_id}/discard")
async def agent_outbox_discard(
    outbox_id: int, payload: DiscardRequest,
    db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth),
):
    try:
        return await letters.discard(db, outbox_id, _actor(user), payload.reason)
    except ValueError as e:
        raise _http(e)


# =============================================================================
# AR SHEET IMPORT (weekly)
# =============================================================================


@router.post("/import/ar-sheet", response_model=ARImportCommitResponse)
async def import_ar_sheet(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    if not file.filename.endswith((".xlsx", ".xls", ".csv")):
        raise HTTPException(status_code=400, detail="File must be .xlsx, .xls, or .csv")

    content = await file.read()
    try:
        if file.filename.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(content))
        else:
            df = pd.read_excel(io.BytesIO(content))
        rows = df.to_dict(orient="records")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not parse file: {e}")

    stats = await process_ar_import(db, rows, _actor(user))

    return ARImportCommitResponse(
        import_id=0,
        status="COMPLETED" if not stats["errors"] else "COMPLETED_WITH_ERRORS",
        created=stats["created"],
        updated=stats["updated"],
        skipped=stats["skipped"],
        errors=stats["errors"],
    )
