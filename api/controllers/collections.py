# =============================================================================
# controllers/collections.py
# Business logic for collections module
# =============================================================================

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update, func, and_, desc, text
from datetime import date, datetime, timedelta
from typing import Optional, List
import logging

from models.collections import (
    CollectionsAccount,
    CollectionsTimeline,
    CollectionsETF,
    CollectionsPaymentPlan,
    CollectionsApprovalQueue,
    CollectionsEscalationRule,
    CollectionsAgentTool,
    CollectionStage,
    CollectionTrack,
    DelinquencyTier,
    ETFStatus,
    ApprovalStatus,
    ApprovalActionType,
    ActorType,
    EventType,
    Priority,
    PlanStatus,
)

logger = logging.getLogger(__name__)


# =============================================================================
# ERRORS — the router maps these to HTTP status codes (404 / 409 / 400)
# =============================================================================


class CollectionsNotFound(ValueError):
    """Account / approval does not exist -> 404."""


class CollectionsConflict(ValueError):
    """Request clashes with current state (already reviewed, duplicate) -> 409."""


class CollectionsRuleViolation(ValueError):
    """A business / PUC rule forbids the action -> 400."""


# PUCT Subst. R. 25.480 — disconnect notice must precede disconnect by 10 days.
DNP_NOTICE_DAYS = 10


# =============================================================================
# ACCOUNT CRUD
# =============================================================================


async def get_account(
    db: AsyncSession, account_id: int
) -> Optional[CollectionsAccount]:
    result = await db.execute(
        select(CollectionsAccount).where(CollectionsAccount.id == account_id)
    )
    return result.scalar_one_or_none()


async def get_account_by_esiid(
    db: AsyncSession, esiid: str
) -> Optional[CollectionsAccount]:
    result = await db.execute(
        select(CollectionsAccount).where(CollectionsAccount.esiid == esiid)
    )
    return result.scalar_one_or_none()


async def list_accounts(
    db: AsyncSession,
    page: int = 1,
    page_size: int = 50,
    track: Optional[str] = None,
    stage: Optional[str] = None,
    tier: Optional[str] = None,
    assigned_to: Optional[str] = None,
    search: Optional[str] = None,
    etf_flag: Optional[bool] = None,
    is_legal: Optional[bool] = None,
    is_flagged: Optional[bool] = None,
    days_min: Optional[int] = None,
    days_max: Optional[int] = None,
    broker_id: Optional[int] = None,
) -> tuple[int, list]:
    filters = [CollectionsAccount.is_paid == False]

    if track:
        filters.append(CollectionsAccount.track == track)
    if stage:
        filters.append(CollectionsAccount.stage == stage)
    if tier:
        filters.append(CollectionsAccount.delinquency_tier == tier)
    if assigned_to:
        filters.append(CollectionsAccount.assigned_to == assigned_to)
    if etf_flag is not None:
        filters.append(CollectionsAccount.etf_flag == etf_flag)
    if is_legal is not None:
        filters.append(CollectionsAccount.is_legal == is_legal)
    if is_flagged is not None:
        filters.append(CollectionsAccount.is_flagged == is_flagged)
    if broker_id:
        filters.append(CollectionsAccount.broker_id == broker_id)
    if days_min is not None:
        filters.append(CollectionsAccount.days_overdue >= days_min)
    if days_max is not None:
        filters.append(CollectionsAccount.days_overdue <= days_max)
    if search:
        filters.append(
            CollectionsAccount.customer_name.ilike(f"%{search}%")
            | CollectionsAccount.esiid.ilike(f"%{search}%")
            | CollectionsAccount.account_number.ilike(f"%{search}%")
        )

    where = and_(*filters)
    total = (
        await db.execute(select(func.count(CollectionsAccount.id)).where(where))
    ).scalar() or 0

    rows = (
        (
            await db.execute(
                select(CollectionsAccount)
                .where(where)
                .order_by(
                    desc(CollectionsAccount.delinquency_score),
                    desc(CollectionsAccount.days_overdue),
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    return total, rows


async def create_account(
    db: AsyncSession, data: dict, created_by: str
) -> CollectionsAccount:
    account = CollectionsAccount(**data)
    # The create payload carries due_date but not days_overdue / total_due, so
    # derive both before scoring (previously both read as 0 -> always LOW).
    account.total_due = (data.get("usage_balance") or 0) + (data.get("etf_amount") or 0)
    due = data.get("due_date")
    account.days_overdue = max(0, (date.today() - due).days) if due else 0
    account.delinquency_score = _calc_score(
        account.days_overdue, account.total_due, data.get("track", "INACTIVE")
    )
    account.delinquency_tier = _score_to_tier(account.delinquency_score)
    db.add(account)
    await db.flush()

    await _write_timeline(
        db=db,
        account_id=account.id,
        actor_type=ActorType.SYSTEM,
        actor_name=created_by,
        event_type=EventType.NOTE_ADDED,
        subject="Account added to collections",
        body=(
            f"Track: {_val(account.track)} · Stage: {_val(account.stage)} · "
            f"Total due: ${float(account.total_due or 0):,.2f}"
        ),
    )

    await db.commit()
    await db.refresh(account)
    return account


async def update_account(
    db: AsyncSession, account_id: int, data: dict, updated_by: str
) -> CollectionsAccount:
    account = await _require_account(db, account_id)

    # Stage moves must go through change_stage (timeline + DNP guard), not a
    # silent PATCH.
    if data.get("stage") is not None:
        raise CollectionsRuleViolation(
            "Stage cannot be changed via account update — use the stage-change action."
        )

    for key, value in data.items():
        if value is not None and hasattr(account, key):
            setattr(account, key, value)

    account.updated_at = datetime.utcnow()

    if "usage_balance" in data or "etf_amount" in data or "days_overdue" in data:
        account.total_due = account.usage_balance + (
            account.etf_amount
            if account.etf_status not in ("WAIVED", "COLLECTED")
            else 0
        )
        account.delinquency_score = _calc_score(
            account.days_overdue, account.total_due, account.track
        )
        account.delinquency_tier = _score_to_tier(account.delinquency_score)

    await db.commit()
    await db.refresh(account)
    return account


# =============================================================================
# STAGE TRANSITIONS
# =============================================================================


async def change_stage(
    db: AsyncSession,
    account_id: int,
    new_stage: str,
    reason: str,
    changed_by: str,
    actor_type: ActorType = ActorType.HUMAN,
) -> CollectionsAccount:
    account = await _require_account(db, account_id)

    # Disconnect is only reachable through execute_dnp, which enforces the
    # approved-notice + 10-day PUC rule. A plain stage change must not bypass it.
    if new_stage == CollectionStage.DNP_ACTIVE and account.stage != CollectionStage.DNP_ACTIVE:
        raise CollectionsRuleViolation(
            "DNP_ACTIVE can only be set by executing an approved DNP "
            "(PUC 10-day notice rule)."
        )
    # DNP_NOTICE means a notice was actually approved and issued.
    if new_stage == CollectionStage.DNP_NOTICE and not account.dnp_notice_sent_at:
        raise CollectionsRuleViolation(
            "DNP_NOTICE is set automatically when a DNP notice is approved — "
            "queue a DNP notice instead."
        )

    old_stage = account.stage
    account.stage = new_stage
    account.stage_entered_at = datetime.utcnow()
    account.stage_updated_by = changed_by
    account.updated_at = datetime.utcnow()

    # Update flags based on stage
    if new_stage == CollectionStage.IN_LEGAL:
        account.is_legal = True
    if new_stage == CollectionStage.MVO:
        account.is_mvo = True
        account.is_dnp_active = False
    if new_stage == CollectionStage.RESOLVED:
        account.is_paid = True
        account.resolved_at = datetime.utcnow()

    await _write_timeline(
        db=db,
        account_id=account_id,
        actor_type=actor_type,
        actor_name=changed_by,
        event_type=EventType.STAGE_CHANGED,
        subject=f"Stage changed: {_val(old_stage)} → {_val(new_stage)}",
        body=reason,
        metadata={"from_stage": _val(old_stage), "to_stage": _val(new_stage)},
    )

    await db.commit()
    await db.refresh(account)
    return account


# =============================================================================
# DNP WORKFLOW
# =============================================================================


async def send_dnp_notice(
    db: AsyncSession,
    account_id: int,
    reason: str,
    requested_by: str,
) -> CollectionsApprovalQueue:
    """
    Queue a DNP notice for human approval.

    Nothing on the account changes here: the 10-day PUC clock starts only when
    the request is APPROVED (see _apply_approved_dnp_notice). Queuing alone is
    not a notice to the customer.
    """
    account = await _require_account(db, account_id)

    if _val(account.track) != CollectionTrack.ACTIVE.value:
        raise CollectionsRuleViolation(
            "DNP applies only to ACTIVE-track accounts (customer still on our service)."
        )
    if account.is_paid:
        raise CollectionsRuleViolation("Account is paid — no DNP notice needed.")
    if account.is_dnp_active:
        raise CollectionsRuleViolation("Account is already disconnected (DNP active).")
    if account.dnp_notice_sent_at:
        raise CollectionsConflict(
            f"A DNP notice was already issued on {account.dnp_notice_sent_at:%Y-%m-%d} "
            f"(disconnect eligible after {account.dnp_eligible_after})."
        )

    existing = (
        await db.execute(
            select(CollectionsApprovalQueue.id).where(
                CollectionsApprovalQueue.account_id == account_id,
                CollectionsApprovalQueue.action_type == ApprovalActionType.SEND_DNP_NOTICE,
                CollectionsApprovalQueue.status == ApprovalStatus.PENDING,
                CollectionsApprovalQueue.expires_at > datetime.utcnow(),
            )
        )
    ).first()
    if existing:
        raise CollectionsConflict(
            "A DNP notice request for this account is already waiting in the approval queue."
        )

    case_data = {
        "customer_name": account.customer_name,
        "esiid": account.esiid,
        "account_number": account.account_number,
        "total_due": account.total_due,
        "days_overdue": account.days_overdue,
        "track": _val(account.track),
        "stage": _val(account.stage),
        "reason": reason,
        "puc_rule": f"PUCT Subst. R. 25.480 — {DNP_NOTICE_DAYS}-day advance notice required",
    }

    approval = CollectionsApprovalQueue(
        account_id=account_id,
        action_type=ApprovalActionType.SEND_DNP_NOTICE,
        case_summary=(
            f"{account.customer_name} (ESIID: {account.esiid}) is {account.days_overdue} days overdue "
            f"with ${account.total_due:,.2f} outstanding. Requesting DNP notice. "
            f"Per PUC rules, disconnect cannot occur until {DNP_NOTICE_DAYS} days after the notice is issued."
        ),
        case_data=case_data,
        recommended_action=(
            f"Approve to issue the DNP notice. Earliest disconnect will be "
            f"{DNP_NOTICE_DAYS} days after approval."
        ),
        risk_level=DelinquencyTier.HIGH,
        puc_compliant=True,
        puc_notes=f"{DNP_NOTICE_DAYS}-day clock starts on approval.",
        expires_at=datetime.utcnow() + timedelta(hours=24),
        created_by=requested_by,
    )
    db.add(approval)
    await db.flush()

    await _write_timeline(
        db=db,
        account_id=account_id,
        actor_type=ActorType.HUMAN,
        actor_name=requested_by,
        event_type=EventType.APPROVAL_REQUESTED,
        subject="DNP notice queued for approval",
        body=reason,
        metadata={"action": "SEND_DNP_NOTICE", "approval_id": approval.id},
        approval_queue_id=approval.id,
    )

    await db.commit()
    await db.refresh(approval)
    return approval


async def _apply_approved_dnp_notice(
    db: AsyncSession,
    account: CollectionsAccount,
    approval: CollectionsApprovalQueue,
    approved_by: str,
) -> None:
    """An approved SEND_DNP_NOTICE issues the notice and starts the PUC clock."""
    now = datetime.utcnow()
    eligible_after = date.today() + timedelta(days=DNP_NOTICE_DAYS)
    old_stage = _val(account.stage)

    account.dnp_notice_sent_at = now
    account.dnp_eligible_after = eligible_after
    account.stage = CollectionStage.DNP_NOTICE
    account.stage_entered_at = now
    account.stage_updated_by = approved_by
    account.updated_at = now

    await _write_timeline(
        db=db,
        account_id=account.id,
        actor_type=ActorType.HUMAN,
        actor_name=approved_by,
        event_type=EventType.DNP_NOTICE_SENT,
        subject=f"DNP notice issued — disconnect eligible after {eligible_after}",
        body=(
            f"Stage {old_stage} → DNP_NOTICE. {DNP_NOTICE_DAYS}-day PUC notice period "
            f"runs until {eligible_after}."
        ),
        metadata={
            "approval_id": approval.id,
            "from_stage": old_stage,
            "to_stage": "DNP_NOTICE",
            "eligible_after": str(eligible_after),
        },
        approval_queue_id=approval.id,
    )


async def get_latest_dnp_request(
    db: AsyncSession, account_id: int
) -> Optional[dict]:
    """Most recent SEND_DNP_NOTICE request for an account, shaped for
    DnpRequestSummary (None if there has never been one)."""
    req = (
        await db.execute(
            select(CollectionsApprovalQueue)
            .where(
                CollectionsApprovalQueue.account_id == account_id,
                CollectionsApprovalQueue.action_type == ApprovalActionType.SEND_DNP_NOTICE,
            )
            .order_by(CollectionsApprovalQueue.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if req is None:
        return None
    status = _val(req.status)
    if status == ApprovalStatus.PENDING.value and req.expires_at <= datetime.utcnow():
        status = ApprovalStatus.EXPIRED.value
    return {
        "id": req.id,
        "status": status,
        "reason": (req.case_data or {}).get("reason"),
        "requested_by": req.created_by,
        "requested_at": req.created_at,
        "expires_at": req.expires_at,
        "reviewed_by": req.reviewed_by,
        "reviewed_at": req.reviewed_at,
        "reviewer_notes": req.reviewer_notes,
    }


async def execute_dnp(
    db: AsyncSession,
    account_id: int,
    executed_by: str,
    notes: Optional[str] = None,
) -> CollectionsAccount:
    """
    Execute DNP — HUMAN ONLY. Requires an approved, issued DNP notice and the
    full PUC notice period to have elapsed.

    This records the disconnect on the account; it does not send anything to
    the TDSP. Staff place the disconnect order with the TDSP themselves and
    note how (order / reference number) in `notes`, which is required.
    """
    if not (notes or "").strip():
        raise CollectionsRuleViolation(
            "Enter a note on how the disconnect was carried out "
            "(e.g. TDSP order or reference number)."
        )
    notes = notes.strip()
    account = await _require_account(db, account_id)

    if account.is_dnp_active:
        raise CollectionsConflict("DNP is already active on this account.")
    if account.is_paid:
        raise CollectionsRuleViolation("Account is paid — DNP not allowed.")
    if _val(account.track) != CollectionTrack.ACTIVE.value:
        raise CollectionsRuleViolation("DNP applies only to ACTIVE-track accounts.")
    # Hard PUC check: no notice on record means no disconnect, full stop.
    if not account.dnp_notice_sent_at or not account.dnp_eligible_after:
        raise CollectionsRuleViolation(
            "PUC violation: no approved DNP notice on record. Queue and approve a "
            "DNP notice first."
        )
    if date.today() < account.dnp_eligible_after:
        raise CollectionsRuleViolation(
            f"PUC violation: DNP cannot be executed until {account.dnp_eligible_after}. "
            f"Today is {date.today()}."
        )

    old_stage = _val(account.stage)
    account.is_dnp_active = True
    account.dnp_executed_at = datetime.utcnow()
    account.dnp_executed_by = executed_by
    account.stage = CollectionStage.DNP_ACTIVE
    account.stage_entered_at = datetime.utcnow()
    account.stage_updated_by = executed_by
    account.updated_at = datetime.utcnow()

    await _write_timeline(
        db=db,
        account_id=account_id,
        actor_type=ActorType.HUMAN,
        actor_name=executed_by,
        event_type=EventType.DNP_EXECUTED,
        subject="DNP executed — power temporarily disconnected",
        body=notes,
        metadata={
            "executed_by": executed_by,
            "date": str(date.today()),
            "from_stage": old_stage,
            "notice_sent_at": account.dnp_notice_sent_at.isoformat(),
        },
    )

    await db.commit()
    await db.refresh(account)
    return account


# =============================================================================
# APPROVAL QUEUE
# =============================================================================


async def get_pending_approvals(
    db: AsyncSession,
    page: int = 1,
    page_size: int = 20,
    risk_level: Optional[str] = None,
    action_type: Optional[str] = None,
) -> tuple[int, list]:
    filters = [
        CollectionsApprovalQueue.status == ApprovalStatus.PENDING,
        CollectionsApprovalQueue.expires_at > datetime.utcnow(),
    ]
    if risk_level:
        filters.append(CollectionsApprovalQueue.risk_level == risk_level)
    if action_type:
        filters.append(CollectionsApprovalQueue.action_type == action_type)

    where = and_(*filters)
    total = (
        await db.execute(select(func.count(CollectionsApprovalQueue.id)).where(where))
    ).scalar() or 0

    rows = (
        (
            await db.execute(
                select(CollectionsApprovalQueue)
                .where(where)
                .order_by(
                    desc(CollectionsApprovalQueue.risk_level),
                    CollectionsApprovalQueue.created_at,
                )
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    return total, rows


async def review_approval(
    db: AsyncSession,
    approval_id: int,
    decision: str,
    reviewed_by: str,
    reviewer_notes: Optional[str] = None,
) -> CollectionsApprovalQueue:
    decision = _val(decision)
    if decision not in (ApprovalStatus.APPROVED.value, ApprovalStatus.DENIED.value):
        raise CollectionsRuleViolation("Decision must be APPROVED or DENIED.")

    result = await db.execute(
        select(CollectionsApprovalQueue).where(
            CollectionsApprovalQueue.id == approval_id
        )
    )
    approval = result.scalar_one_or_none()
    if not approval:
        raise CollectionsNotFound(f"Approval {approval_id} not found")
    if _val(approval.status) != ApprovalStatus.PENDING.value:
        raise CollectionsConflict(f"Approval already {_val(approval.status)}")
    if approval.expires_at and approval.expires_at <= datetime.utcnow():
        approval.status = ApprovalStatus.EXPIRED
        await db.commit()
        raise CollectionsConflict(
            "This approval request has expired — queue a new one if still needed."
        )

    action = _val(approval.action_type)
    account = await _require_account(db, approval.account_id)

    # Re-validate against the account's *current* state before acting on an
    # approval that may have sat in the queue (e.g. customer paid meanwhile).
    if decision == ApprovalStatus.APPROVED.value and action == ApprovalActionType.SEND_DNP_NOTICE.value:
        if account.is_paid:
            raise CollectionsRuleViolation(
                "Account has been paid since this was queued — deny it instead."
            )
        if account.dnp_notice_sent_at:
            raise CollectionsConflict("A DNP notice has already been issued for this account.")

    approval.status = decision
    approval.reviewed_by = reviewed_by
    approval.reviewed_at = datetime.utcnow()
    approval.reviewer_notes = reviewer_notes

    event = (
        EventType.APPROVAL_GRANTED
        if decision == ApprovalStatus.APPROVED.value
        else EventType.APPROVAL_DENIED
    )

    await _write_timeline(
        db=db,
        account_id=approval.account_id,
        actor_type=ActorType.HUMAN,
        actor_name=reviewed_by,
        event_type=event,
        subject=f"Approval {decision.lower()}: {action}",
        body=reviewer_notes or "",
        metadata={"approval_id": approval_id, "action_type": action},
        approval_queue_id=approval_id,
    )

    if decision == ApprovalStatus.APPROVED.value and action == ApprovalActionType.SEND_DNP_NOTICE.value:
        await _apply_approved_dnp_notice(db, account, approval, reviewed_by)

    await db.commit()
    await db.refresh(approval)
    return approval


# =============================================================================
# TIMELINE
# =============================================================================


async def get_timeline(
    db: AsyncSession,
    account_id: int,
    limit: int = 50,
) -> list:
    result = await db.execute(
        select(CollectionsTimeline)
        .where(CollectionsTimeline.account_id == account_id)
        .order_by(desc(CollectionsTimeline.created_at))
        .limit(limit)
    )
    return result.scalars().all()


async def add_note(
    db: AsyncSession,
    account_id: int,
    note: str,
    added_by: str,
    actor_type: ActorType = ActorType.HUMAN,
) -> CollectionsTimeline:
    await _require_account(db, account_id)
    entry = await _write_timeline(
        db=db,
        account_id=account_id,
        actor_type=actor_type,
        actor_name=added_by,
        event_type=EventType.NOTE_ADDED,
        subject="Note added",
        body=note,
    )
    await db.commit()
    # created_at is a server default: reload it, or serialising the response
    # does lazy IO outside the async context and the route 500s.
    await db.refresh(entry)
    return entry


# =============================================================================
# ARR / REPORTING
# =============================================================================


async def get_arr_exposure(db: AsyncSession) -> list:
    result = await db.execute(
        text("SELECT * FROM v_arr_exposure ORDER BY total_at_risk DESC")
    )
    return [dict(row._mapping) for row in result]


async def get_aging_buckets(db: AsyncSession) -> list:
    result = await db.execute(text("SELECT * FROM v_aging_buckets"))
    return [dict(row._mapping) for row in result]


async def get_etf_open(db: AsyncSession) -> list:
    result = await db.execute(text("SELECT * FROM v_etf_open LIMIT 100"))
    return [dict(row._mapping) for row in result]


async def get_dashboard_summary(db: AsyncSession) -> dict:
    total_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.is_paid == False
        )
    )
    total = total_q.scalar() or 0

    at_risk_q = await db.execute(
        select(func.sum(CollectionsAccount.total_due)).where(
            CollectionsAccount.is_paid == False
        )
    )
    at_risk = at_risk_q.scalar() or 0.0

    active_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.track == "ACTIVE", CollectionsAccount.is_paid == False
        )
    )
    inactive_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.track == "INACTIVE", CollectionsAccount.is_paid == False
        )
    )
    pending_q = await db.execute(
        select(func.count(CollectionsApprovalQueue.id)).where(
            CollectionsApprovalQueue.status == "PENDING",
            CollectionsApprovalQueue.expires_at > datetime.utcnow(),
        )
    )
    etf_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.etf_flag == True, CollectionsAccount.is_paid == False
        )
    )
    critical_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.delinquency_tier == "CRITICAL",
            CollectionsAccount.is_paid == False,
        )
    )

    # Resolved this month
    first_of_month = date.today().replace(day=1)
    resolved_q = await db.execute(
        select(func.count(CollectionsAccount.id)).where(
            CollectionsAccount.resolved_at >= first_of_month
        )
    )

    aging = await get_aging_buckets(db)

    # By stage counts
    stage_q = await db.execute(
        select(
            CollectionsAccount.stage,
            func.count(CollectionsAccount.id),
            func.sum(CollectionsAccount.total_due),
        )
        .where(CollectionsAccount.is_paid == False)
        .group_by(CollectionsAccount.stage)
    )
    by_stage = [
        {"stage": r[0], "count": r[1], "total_due": float(r[2] or 0)} for r in stage_q
    ]

    return {
        "total_accounts": total,
        "total_at_risk": float(at_risk),
        "active_track_count": active_q.scalar() or 0,
        "inactive_track_count": inactive_q.scalar() or 0,
        "pending_approvals": pending_q.scalar() or 0,
        "etf_open_count": etf_q.scalar() or 0,
        "critical_accounts": critical_q.scalar() or 0,
        "resolved_this_month": resolved_q.scalar() or 0,
        "aging": aging,
        "by_stage": by_stage,
    }


# =============================================================================
# ETF
# =============================================================================


async def update_etf_status(
    db: AsyncSession,
    account_id: int,
    new_status: str,
    updated_by: str,
    notes: Optional[str] = None,
    amount: Optional[float] = None,
) -> CollectionsAccount:
    new_status = (new_status or "").upper()
    if new_status not in ("WAIVED", "COLLECTED", "NEGOTIATING"):
        raise CollectionsRuleViolation("ETF status must be WAIVED, COLLECTED or NEGOTIATING.")
    account = await _require_account(db, account_id)

    account.etf_status = new_status
    if new_status == "WAIVED":
        account.etf_flag = False
        event = EventType.ETF_WAIVED
    elif new_status == "COLLECTED":
        account.etf_flag = False
        if amount:
            account.amount_paid += amount
        event = EventType.ETF_COLLECTED
    else:
        event = EventType.ETF_NEGOTIATION_STARTED

    account.total_due = account.usage_balance + (
        account.etf_amount if new_status not in ("WAIVED", "COLLECTED") else 0
    )
    account.updated_at = datetime.utcnow()

    await _write_timeline(
        db=db,
        account_id=account_id,
        actor_type=ActorType.HUMAN,
        actor_name=updated_by,
        event_type=event,
        subject=f"ETF status updated to {new_status}",
        body=notes or "",
        metadata={"new_status": new_status, "amount": amount},
    )

    await db.commit()
    await db.refresh(account)
    return account


# =============================================================================
# AR IMPORT (weekly sheet)
# =============================================================================


async def process_ar_import(
    db: AsyncSession,
    rows: list,
    uploaded_by: str,
) -> dict:
    """
    Process weekly AR summary sheet.
    Creates new accounts or updates existing ones by ESIID.
    Does not overwrite stage or timeline — only updates balances + days_overdue.
    """
    stats = {"created": 0, "updated": 0, "skipped": 0, "errors": []}

    for i, row in enumerate(rows):
        try:
            esiid = str(row.get("esiid", "")).strip()
            if not esiid:
                stats["skipped"] += 1
                continue

            existing = await get_account_by_esiid(db, esiid)

            if existing:
                # Update balances only — preserve stage and timeline
                existing.usage_balance = float(
                    row.get("usage_balance", existing.usage_balance)
                )
                existing.days_overdue = int(
                    row.get("days_overdue", existing.days_overdue)
                )
                existing.total_due = existing.usage_balance + (
                    existing.etf_amount
                    if existing.etf_status not in ("WAIVED", "COLLECTED")
                    else 0
                )
                existing.delinquency_score = _calc_score(
                    existing.days_overdue, existing.total_due, existing.track
                )
                existing.delinquency_tier = _score_to_tier(existing.delinquency_score)
                existing.updated_at = datetime.utcnow()
                stats["updated"] += 1

            else:
                # Determine track from stage. A blank or unknown stage falls
                # back to the inactive default rather than failing the whole
                # commit at flush time; MVO is part of the ACTIVE track.
                stage = str(row.get("stage") or "").strip().upper().replace(" ", "_")
                if stage not in CollectionStage.__members__:
                    stage = "EMAIL_OUTREACH"
                track = (
                    "ACTIVE"
                    if stage in ("REMINDER", "DNP_NOTICE", "DNP_ACTIVE", "MVO")
                    else "INACTIVE"
                )
                days_overdue = int(row.get("days_overdue", 0) or 0)

                new_account = CollectionsAccount(
                    customer_name=str(row.get("customer_name", "")),
                    account_number=str(row.get("account_number", esiid)),
                    esiid=esiid,
                    premise_address=str(row.get("premise_address", "")),
                    track=track,
                    stage=stage,
                    usage_balance=float(row.get("usage_balance", 0)),
                    etf_amount=float(row.get("etf_amount", 0)),
                    days_overdue=days_overdue,
                    # The sheet gives days past due, not a due date: back it out
                    # so the two agree (was always today, i.e. 0 days overdue).
                    due_date=date.today() - timedelta(days=max(days_overdue, 0)),
                    broker_name=row.get("broker_name") or None,
                )
                new_account.total_due = (
                    new_account.usage_balance + new_account.etf_amount
                )
                new_account.delinquency_score = _calc_score(
                    new_account.days_overdue, new_account.total_due, track
                )
                new_account.delinquency_tier = _score_to_tier(
                    new_account.delinquency_score
                )
                db.add(new_account)
                await db.flush()
                await _write_timeline(
                    db=db,
                    account_id=new_account.id,
                    actor_type=ActorType.SYSTEM,
                    actor_name=uploaded_by,
                    event_type=EventType.NOTE_ADDED,
                    subject="Account added to collections (AR import)",
                    body=(
                        f"Track: {track} · Stage: {stage} · "
                        f"Total due: ${float(new_account.total_due or 0):,.2f}"
                    ),
                )
                stats["created"] += 1

        except Exception as e:
            stats["errors"].append(
                {"row": i + 2, "esiid": row.get("esiid", ""), "error": str(e)}
            )
            logger.warning(f"AR import row {i+2} error: {e}")

    await db.commit()
    return stats


# =============================================================================
# HELPERS
# =============================================================================


def _val(x):
    """Enum member -> its plain value ('REMINDER'), anything else unchanged.
    str() on a str-Enum gives 'CollectionStage.REMINDER', which is not what we
    want in timeline text or JSON metadata."""
    return getattr(x, "value", x)


async def _require_account(db: AsyncSession, account_id: int) -> CollectionsAccount:
    account = await get_account(db, account_id)
    if not account:
        raise CollectionsNotFound(f"Account {account_id} not found")
    return account


def _calc_score(days_overdue: int, amount: float, track: str) -> int:
    if days_overdue <= 10:
        days_score = 5
    elif days_overdue <= 30:
        days_score = 15
    elif days_overdue <= 60:
        days_score = 30
    elif days_overdue <= 90:
        days_score = 40
    else:
        days_score = 50

    if amount <= 500:
        amt_score = 5
    elif amount <= 2000:
        amt_score = 10
    elif amount <= 5000:
        amt_score = 20
    elif amount <= 10000:
        amt_score = 25
    else:
        amt_score = 30

    track_score = 20 if track == "INACTIVE" else 10
    return days_score + amt_score + track_score


def _score_to_tier(score: int) -> str:
    if score >= 80:
        return "CRITICAL"
    elif score >= 60:
        return "HIGH"
    elif score >= 35:
        return "MEDIUM"
    else:
        return "LOW"


async def _write_timeline(
    db: AsyncSession,
    account_id: int,
    actor_type: ActorType,
    actor_name: str,
    event_type: EventType,
    subject: Optional[str] = None,
    body: Optional[str] = None,
    metadata: Optional[dict] = None,
    approval_queue_id: Optional[int] = None,
) -> CollectionsTimeline:
    entry = CollectionsTimeline(
        account_id=account_id,
        actor_type=actor_type,
        actor_name=actor_name,
        event_type=event_type,
        subject=subject,
        body=body,
        event_metadata=metadata,
        approval_queue_id=approval_queue_id,
    )
    db.add(entry)
    await db.flush()
    return entry
