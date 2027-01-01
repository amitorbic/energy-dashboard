# =============================================================================
# routers/payment.py
# All payment endpoints. Mount at /api/payments in main.py
# =============================================================================

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, and_, desc, or_, true
from typing import List, Literal, Optional
from datetime import date, datetime
import pandas as pd
import io

from middleware.auth import require_admin, require_auth
from utils.database import get_db
from models.payment import Payment, PaymentImport, PaymentPlanInstallment
from models.payment import PaymentStatus, PaymentSource, ImportFileType, ImportStatus
from schemas.payment import (
    AdjustmentAdd,
    AdjustmentBody,
    AdjustmentTypeBody,
    LateFeeWaive,
    TransferAdd,
    PaymentCreate,
    PaymentResponse,
    PaymentBounceUpdate,
    PaymentListResponse,
    PaymentLedgerRow,
    ImportPreviewResponse,
    ImportPreviewRow,
    ImportCommitResponse,
    ImportSummaryResponse,
    HistoryAssign,
    ReasonBody,
    WaitingEdit,
    WaitingPost,
    AccountBalanceSummary,
    PaymentPlanCalculateResponse,
    DailyPaymentSummary,
)
from controllers import adjustments, payment_files, payments_daily, payments_split, payments_waiting as waiting
from controllers.account_ledger import LedgerError
from controllers.collections import resolve_account
from controllers.payment import (
    process_import,
    parse_payment_sheet_rows,
)
from models.collections import CollectionsAccount, CollectionsPaymentPlan

router = APIRouter(prefix="/api/payments", tags=["payments"])


def _actor(user: dict) -> str:
    return str(user.get("username") or user.get("email") or user.get("user_id") or "unknown")


def _real_reason(body: ReasonBody) -> str:
    """Same rule as unposting a bill."""
    from routers.admin_billing import _PLACEHOLDER_REASONS

    reason = body.reason.strip()
    if len(reason) < 10 or reason.lower().strip(".") in _PLACEHOLDER_REASONS:
        raise HTTPException(
            status_code=422,
            detail="A specific reason (at least 10 characters, not a placeholder) is required.",
        )
    return reason


async def _or_409(db: AsyncSession, work):
    """A refused change is told to the person as it is; nothing is saved."""
    try:
        return await work
    except (ValueError, LedgerError) as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))


# =============================================================================
# MANUAL PAYMENT ENTRY
# =============================================================================


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_payment(
    payload: PaymentCreate,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    """Goes to the waiting list; it is on the account only once it is posted."""
    waiting_id = await waiting.add_waiting(
        db,
        _actor(user),
        source=PaymentSource.MANUAL.value,
        customer_id=payload.account_number,
        esi_id=payload.esiid,
        amount=payload.amount,
        payment_date=payload.payment_date,
        received_date=payload.received_date,
        method=payload.method.value,
        reference_number=payload.reference_number,
        applied_to=payload.applied_to.value,
        applied_to_etf=payload.applied_to_etf or 0,
        notes=payload.notes,
    )
    await db.commit()
    return {"waiting_id": waiting_id, "status": "waiting"}


# =============================================================================
# WAITING LIST
# These fixed paths stay above /{payment_id}.
# =============================================================================


@router.get("/waiting")
async def list_waiting(
    show: str = Query("all", pattern="^(all|ready|check|removed)$"),
    search: Optional[str] = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    return await waiting.list_waiting(db, show, search, offset, limit)


@router.get("/waiting/last-run")
async def last_daily_run(db: AsyncSession = Depends(get_db)):
    """The latest run of daily posting, or null when it has never run."""
    return await payments_daily.last_run(db)


@router.post("/waiting/post")
async def post_waiting(
    payload: WaitingPost,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    return await waiting.post_many(db, [i.model_dump() for i in payload.items], _actor(user),
                                   admin=str(user.get("role")) in ("1", "admin"))


@router.patch("/waiting/{waiting_id}")
async def edit_waiting(
    waiting_id: int,
    payload: WaitingEdit,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    changes = payload.model_dump(exclude_unset=True, exclude={"reason"})
    if changes.get("method"):
        changes["method"] = changes["method"].value
    await _or_409(db, waiting.edit_waiting(db, waiting_id, changes, _actor(user), payload.reason))
    return {"ok": True}


@router.post("/waiting/{waiting_id}/not-duplicate")
async def clear_duplicate(
    waiting_id: int,
    payload: ReasonBody,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    await _or_409(db, waiting.not_duplicate(db, waiting_id, _real_reason(payload), _actor(user)))
    return {"ok": True}


@router.post("/waiting/{waiting_id}/remove")
async def remove_waiting(
    waiting_id: int,
    payload: ReasonBody,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    await _or_409(db, waiting.remove(db, waiting_id, _real_reason(payload), _actor(user)))
    return {"ok": True}


@router.get("/history")
async def payment_history(
    waiting_id: Optional[int] = Query(None),
    payment_id: Optional[int] = Query(None),
    ledger_entry_id: Optional[int] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    if ledger_entry_id is not None:
        return {"results": await adjustments.history(db, ledger_entry_id)}
    if waiting_id is None and payment_id is None:
        raise HTTPException(status_code=422, detail="Give waiting_id, payment_id or ledger_entry_id")
    return {"results": await waiting.history(db, waiting_id=waiting_id, payment_id=payment_id)}


# =============================================================================
# ADJUSTMENTS: staff enter, an admin posts
# =============================================================================


@router.get("/adjustments")
async def list_adjustments(
    status: Literal["pending", "posted"] = Query("pending"),
    search: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    return await adjustments.list_entries(db, status, search, limit, offset)


@router.post("/adjustments")
async def add_adjustment(body: AdjustmentAdd, user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    return {"id": await _or_409(db, adjustments.add(
        db, _actor(user), customer_id=body.customer_id, direction=body.direction, amount=body.amount,
        tax_amount=body.tax_amount, type_id=body.type_id, entry_date=body.entry_date,
        cancel_rebill_id=body.cancel_rebill_id, reason=_real_reason(body)))}


@router.post("/adjustments/transfer")
async def add_transfer(body: TransferAdd, user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    return await _or_409(db, adjustments.add_transfer(
        db, _actor(user), from_customer_id=body.from_customer_id, to_customer_id=body.to_customer_id,
        amount=body.amount, entry_date=body.entry_date, reason=_real_reason(body)))


@router.get("/adjustments/homes")
async def adjustment_homes(q: str = Query(...), user: dict = Depends(require_auth),
                           db: AsyncSession = Depends(get_db)):
    """The customers a customer ID or ESI ID points at; a person chooses when there are several."""
    return {"results": await adjustments.find_homes(db, q)}


@router.get("/adjustments/late-fees")
async def customer_late_fees(customer_id: str = Query(...), user: dict = Depends(require_auth),
                             db: AsyncSession = Depends(get_db)):
    return {"results": await _or_409(db, adjustments.late_fees(db, customer_id))}


@router.post("/adjustments/waive-late-fee")
async def waive_late_fee(body: LateFeeWaive, user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    return {"id": await _or_409(db, adjustments.waive_late_fee(
        db, _actor(user), fee_entry_id=body.fee_entry_id, amount=body.amount, reason=_real_reason(body)))}


@router.post("/adjustments/from-cancel-rebill")
async def adjustments_from_cancel_rebill(user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    """Makes the pending adjustments that are certain; returns the items that need a person."""
    return await adjustments.bring_in_rebills(db)


@router.post("/adjustments/from-cancel-rebill/{item_id}/close")
async def close_cancel_rebill_item(item_id: int, body: ReasonBody, admin: dict = Depends(require_admin),
                                   db: AsyncSession = Depends(get_db)):
    """No adjustment is needed for this item."""
    await _or_409(db, adjustments.close_rebill(db, item_id, _real_reason(body), _actor(admin)))
    return {"closed": item_id}


@router.get("/adjustments/types")
async def adjustment_types(user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    return {"results": await adjustments.list_types(db)}


@router.post("/adjustments/types")
async def add_adjustment_type(body: AdjustmentTypeBody, admin: dict = Depends(require_admin),
                              db: AsyncSession = Depends(get_db)):
    return {"id": await _or_409(db, adjustments.save_type(db, _actor(admin), **body.model_dump()))}


@router.put("/adjustments/types/{type_id}")
async def change_adjustment_type(type_id: int, body: AdjustmentTypeBody, admin: dict = Depends(require_admin),
                                 db: AsyncSession = Depends(get_db)):
    return {"id": await _or_409(db, adjustments.save_type(db, _actor(admin), type_id=type_id, **body.model_dump()))}


@router.patch("/adjustments/{entry_id}")
async def edit_adjustment(entry_id: int, body: AdjustmentBody, user: dict = Depends(require_auth),
                          db: AsyncSession = Depends(get_db)):
    await _or_409(db, adjustments.edit(
        db, entry_id, _actor(user), direction=body.direction, amount=body.amount, tax_amount=body.tax_amount,
        type_id=body.type_id, entry_date=body.entry_date, reason=_real_reason(body)))
    return {"ok": True}


@router.post("/adjustments/{entry_id}/void")
async def void_adjustment(entry_id: int, body: ReasonBody, user: dict = Depends(require_auth),
                          db: AsyncSession = Depends(get_db)):
    return {"entry_ids": await _or_409(db, adjustments.void(db, entry_id, _real_reason(body), _actor(user)))}


@router.post("/adjustments/{entry_id}/post")
async def post_adjustment(entry_id: int, admin: dict = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    return {"entry_ids": await _or_409(db, adjustments.post(db, entry_id, _actor(admin)))}


@router.post("/adjustments/{entry_id}/unpost")
async def unpost_adjustment(entry_id: int, body: ReasonBody, admin: dict = Depends(require_admin),
                            db: AsyncSession = Depends(get_db)):
    return {"entry_ids": await _or_409(db, adjustments.unpost(db, entry_id, _real_reason(body), _actor(admin)))}


@router.post("/adjustments/{entry_id}/correct")
async def correct_adjustment(entry_id: int, body: ReasonBody, admin: dict = Depends(require_admin),
                             db: AsyncSession = Depends(get_db)):
    return {"entry_ids": await _or_409(db, adjustments.correct(db, entry_id, _real_reason(body), _actor(admin)))}


# =============================================================================
# OLD HISTORY OF A NEW REP: for viewing, never on an account. Loaded in imports.py
# =============================================================================


@router.get("/old-history")
async def old_history(customer_id: str = Query(..., min_length=1), limit: int = Query(200, ge=1, le=500),
                      offset: int = Query(0, ge=0), user: dict = Depends(require_auth),
                      db: AsyncSession = Depends(get_db)):
    return await payment_files.customer_history(db, customer_id, limit, offset)


@router.get("/old-history/waiting")
async def old_history_waiting(user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    """Old customers we don't have, and the files loaded so far."""
    return {"results": await payment_files.history_waiting(db), "files": await payment_files.loaded_history_files(db)}


@router.post("/old-history/assign")
async def assign_old_history(body: HistoryAssign, user: dict = Depends(require_auth), db: AsyncSession = Depends(get_db)):
    return {"rows": await _or_409(db, payment_files.assign_history(
        db, _actor(user), customer_id=body.customer_id, old_customer_id=body.old_customer_id, row_id=body.row_id))}


# =============================================================================
# PAYMENT LEDGER
# =============================================================================


# Both addresses: the page asks without the slash, and a redirect to the other
# one can lose the sign-in on the way.
@router.get("", response_model=PaymentListResponse, include_in_schema=False)
@router.get("/", response_model=PaymentListResponse)
async def list_payments(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    esiid: Optional[str] = Query(None),
    account_number: Optional[str] = Query(None),
    customer_name: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    source: Optional[str] = Query(None),
    method: Optional[str] = Query(None),
    date_from: Optional[date] = Query(None),
    date_to: Optional[date] = Query(None),
    bounced_only: bool = Query(False),
    etf_flag_only: bool = Query(False),
    db: AsyncSession = Depends(get_db),
):
    filters = []
    if esiid:
        masters = await payments_split.master_ids(db, esi_id=esiid)
        filters.append(or_(Payment.esiid == esiid, Payment.id.in_(payments_split.paid_to(masters))))
    if account_number:
        filters.append(or_(Payment.account_number == account_number,
                           Payment.id.in_(payments_split.paid_to([account_number]))))
    if customer_name:
        masters = await payments_split.master_ids(db, name=customer_name)
        filters.append(or_(Payment.customer_name.ilike(f"%{customer_name}%"),
                           Payment.id.in_(payments_split.paid_to(masters))))
    if status_filter:
        filters.append(Payment.status == status_filter)
    if source:
        filters.append(Payment.source == source)
    if method:
        filters.append(Payment.method == method)
    if date_from:
        filters.append(Payment.received_date >= date_from)
    if date_to:
        filters.append(Payment.received_date <= date_to)
    if bounced_only:
        filters.append(Payment.is_bounced == True)
    if etf_flag_only:
        filters.append(Payment.triggered_etf_flag == True)

    where = payments_split.list_once(and_(true(), *filters))

    count_q = select(func.count(Payment.id)).where(where)
    total = (await db.execute(count_q)).scalar() or 0

    rows_q = (
        select(Payment)
        .where(where)
        .order_by(desc(Payment.received_date), desc(Payment.id))
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = (await db.execute(rows_q)).scalars().all()

    whole = await payments_split.shown(db, [r.id for r in rows])

    return PaymentListResponse(
        total=total,
        page=page,
        page_size=page_size,
        results=[PaymentLedgerRow.model_validate(r).model_copy(update=whole.get(r.id)) for r in rows],
    )


# =============================================================================
# SINGLE PAYMENT
# =============================================================================


@router.get("/{payment_id}", response_model=PaymentResponse)
async def get_payment(
    payment_id: int,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(select(Payment).where(Payment.id == payment_id))
    payment = result.scalar_one_or_none()
    if not payment:
        raise HTTPException(status_code=404, detail="Payment not found")
    return payment


# =============================================================================
# MARK BOUNCED
# =============================================================================


@router.patch("/{payment_id}/bounce", response_model=PaymentResponse)
async def bounce_payment(
    payment_id: int,
    payload: PaymentBounceUpdate,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    return await _or_409(db, waiting.bounce(db, payment_id, payload.bounce_reason, _actor(user), payload.notes))


# =============================================================================
# UNPOST / REVERSE (admin, one at a time)
# =============================================================================


@router.post("/{payment_id}/unpost")
async def unpost_payment(
    payment_id: int,
    payload: ReasonBody,
    admin: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    waiting_id = await _or_409(db, waiting.unpost(db, payment_id, _real_reason(payload), _actor(admin)))
    return {"waiting_id": waiting_id, "status": "waiting"}


@router.post("/{payment_id}/reverse")
async def reverse_payment(
    payment_id: int,
    payload: ReasonBody,
    admin: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    entry_no = await _or_409(db, waiting.reverse(db, payment_id, _real_reason(payload), _actor(admin)))
    return {"correcting_entry": entry_no, "status": "REVERSED"}


# =============================================================================
# ACCOUNT BALANCE SUMMARY
# =============================================================================


@router.get("/balance/{esiid}", response_model=AccountBalanceSummary)
async def get_account_balance(
    esiid: str,
    db: AsyncSession = Depends(get_db),
):
    account = await resolve_account(db, esiid)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    last_pay_q = (
        select(Payment)
        .where(Payment.esiid == esiid, Payment.status == PaymentStatus.POSTED)
        .order_by(desc(Payment.received_date))
        .limit(1)
    )
    last_pay = (await db.execute(last_pay_q)).scalar_one_or_none()

    plan_q = (
        select(CollectionsPaymentPlan)
        .where(
            CollectionsPaymentPlan.account_id == account.id,
            CollectionsPaymentPlan.status == "ACTIVE",
        )
        .limit(1)
    )
    plan = (await db.execute(plan_q)).scalar_one_or_none()

    next_installment = None
    if plan:
        inst_q = (
            select(PaymentPlanInstallment)
            .where(
                PaymentPlanInstallment.payment_plan_id == plan.id,
                PaymentPlanInstallment.status == "SCHEDULED",
            )
            .order_by(PaymentPlanInstallment.due_date.asc())
            .limit(1)
        )
        next_installment = (await db.execute(inst_q)).scalar_one_or_none()

    return AccountBalanceSummary(
        esiid=account.esiid,
        account_number=account.account_number,
        customer_name=account.customer_name,
        track=account.track,
        stage=account.stage,
        usage_balance=account.usage_balance,
        etf_amount=account.etf_amount,
        etf_status=account.etf_status,
        etf_flag=account.etf_flag,
        total_due=account.total_due,
        amount_paid=account.amount_paid,
        last_payment_date=account.last_payment_date,
        last_payment_amount=account.last_payment_amount,
        last_payment_method=last_pay.method if last_pay else None,
        last_payment_status=last_pay.status if last_pay else None,
        days_overdue=account.days_overdue,
        delinquency_tier=account.delinquency_tier,
        is_payment_plan=account.is_payment_plan,
        active_plan_id=plan.id if plan else None,
        next_installment_due=next_installment.due_date if next_installment else None,
        next_installment_amount=(
            next_installment.amount_due if next_installment else None
        ),
    )


# =============================================================================
# FILE UPLOAD — STEP 1: PREVIEW
# =============================================================================


@router.post("/import/upload", response_model=ImportPreviewResponse)
async def upload_payment_sheet(
    file: UploadFile = File(...),
    file_type: ImportFileType = Query(ImportFileType.PAYMENT_SHEET),
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    if not file.filename.endswith((".xlsx", ".xls", ".csv")):
        raise HTTPException(status_code=400, detail="File must be .xlsx, .xls, or .csv")

    content = await file.read()

    try:
        if file.filename.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(content))
        else:
            df = pd.read_excel(io.BytesIO(content))
        raw_rows = df.to_dict(orient="records")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not parse file: {e}")

    valid_rows, error_rows = parse_payment_sheet_rows(raw_rows, file_type.value)

    import_record = PaymentImport(
        filename=file.filename,
        file_type=file_type,
        file_size_bytes=len(content),
        uploaded_by=_actor(user),
        status=ImportStatus.PENDING,
        total_rows=len(raw_rows),
        rows_errored=len(error_rows),
        error_log=error_rows if error_rows else None,
    )
    db.add(import_record)
    await db.flush()

    preview_rows = []
    total_amount = 0.0
    etf_flags = 0
    resolves = 0
    warnings = 0

    for row in valid_rows:
        account = await resolve_account(db, row["esiid"], row.get("account_number"))

        current_balance = float(account.total_due) if account else None
        balance_after = (
            max(0.0, (current_balance or 0) - row["amount"])
            if current_balance is not None
            else None
        )

        will_etf_flag = (
            account is not None
            and account.etf_amount > 0
            and account.usage_balance > 0
            and row["amount"] >= account.usage_balance
            and account.etf_status not in ("WAIVED", "COLLECTED")
        )
        will_resolve = account is not None and balance_after == 0.0

        warning = None
        if account and account.is_legal:
            warning = "Account is In Legal — review before posting"
        elif account and account.is_dnp_active:
            warning = "Account has active DNP — verify before posting"
        elif account is None:
            warning = (
                "Account not found in collections — payment recorded but not linked"
            )

        if will_etf_flag:
            etf_flags += 1
        if will_resolve:
            resolves += 1
        if warning:
            warnings += 1
        total_amount += row["amount"]

        action = "NEW_PAYMENT"
        if will_resolve:
            action = "RESOLVE"
        elif will_etf_flag:
            action = "ETF_FLAG"
        elif account:
            action = "UPDATE_BALANCE"

        preview_rows.append(
            ImportPreviewRow(
                row_number=len(preview_rows) + 2,
                esiid=row["esiid"],
                account_number=row.get("account_number"),
                customer_name=row.get("customer_name", ""),
                payment_date=str(row.get("payment_date", "")),
                amount=row["amount"],
                method=row["method"],
                action=action,
                current_balance=current_balance,
                balance_after=balance_after,
                etf_flag_will_trigger=will_etf_flag,
                warning=warning,
                error=None,
            )
        )

    for err in error_rows:
        preview_rows.append(
            ImportPreviewRow(
                row_number=err["row"],
                esiid="",
                account_number=None,
                customer_name="",
                payment_date="",
                amount=0,
                method="",
                action="SKIP",
                current_balance=None,
                balance_after=None,
                etf_flag_will_trigger=False,
                warning=None,
                error=err["error"],
            )
        )

    import_record.preview_data = [r.model_dump() for r in preview_rows]
    await db.commit()

    return ImportPreviewResponse(
        import_id=import_record.id,
        filename=file.filename,
        file_type=file_type,
        total_rows=len(raw_rows),
        valid_rows=len(valid_rows),
        error_rows=len(error_rows),
        warning_rows=warnings,
        total_amount=total_amount,
        etf_flags_to_trigger=etf_flags,
        accounts_to_resolve=resolves,
        rows=preview_rows,
    )


# =============================================================================
# FILE UPLOAD — STEP 2: COMMIT
# =============================================================================


@router.post("/import/{import_id}/commit", response_model=ImportCommitResponse)
async def commit_import(
    import_id: int,
    user: dict = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(PaymentImport).where(PaymentImport.id == import_id)
    )
    import_record = result.scalar_one_or_none()
    if not import_record:
        raise HTTPException(status_code=404, detail="Import not found")
    if import_record.status not in (ImportStatus.PENDING,):
        raise HTTPException(
            status_code=400,
            detail=f"Import already {import_record.status} — cannot recommit",
        )

    valid_rows = [
        r
        for r in (import_record.preview_data or [])
        if r.get("action") != "SKIP" and not r.get("error")
    ]

    import_record.status = ImportStatus.PROCESSING
    await db.commit()

    source = (
        PaymentSource.BILLING_SHEET
        if import_record.file_type == ImportFileType.BILLING_SHEET
        else PaymentSource.PAYMENT_SHEET
    )

    service_rows = [
        {
            "esiid": r["esiid"],
            "account_number": r.get("account_number"),
            "customer_name": r.get("customer_name", ""),
            "amount": r["amount"],
            "payment_date": r.get("payment_date"),
            "method": r.get("method", "ACH"),
        }
        for r in valid_rows
    ]

    stats = await process_import(
        db=db,
        import_id=import_id,
        rows=service_rows,
        uploaded_by=_actor(user),
        source=source,
    )

    return ImportCommitResponse(
        import_id=import_id,
        status="COMPLETED" if not stats["rows_errored"] else "COMPLETED_WITH_ERRORS",
        rows_processed=stats["rows_processed"],
        rows_skipped=stats["rows_skipped"],
        rows_errored=stats["rows_errored"],
        total_payment_amount=stats["total_payment_amount"],
        accounts_updated=stats["accounts_updated"],
        accounts_resolved=stats["accounts_resolved"],
        etf_flags_triggered=stats["etf_flags_triggered"],
        bounced_found=stats["bounced_found"],
        errors=stats["errors"],
    )


# =============================================================================
# IMPORT HISTORY
# =============================================================================


@router.get("/imports/", response_model=List[ImportSummaryResponse])
async def list_imports(
    limit: int = Query(20, ge=1, le=100),
    file_type: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    filters = []
    if file_type:
        filters.append(PaymentImport.file_type == file_type)

    q = (
        select(PaymentImport)
        .where(and_(*filters) if filters else True)
        .order_by(desc(PaymentImport.uploaded_at))
        .limit(limit)
    )
    records = (await db.execute(q)).scalars().all()
    return [ImportSummaryResponse.model_validate(r) for r in records]


@router.get("/imports/{import_id}", response_model=ImportSummaryResponse)
async def get_import(
    import_id: int,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(PaymentImport).where(PaymentImport.id == import_id)
    )
    record = result.scalar_one_or_none()
    if not record:
        raise HTTPException(status_code=404, detail="Import not found")
    return record


# =============================================================================
# PAYMENT PLAN — CALCULATE OPTIONS
# =============================================================================


@router.post(
    "/plan/calculate/{account_id}", response_model=PaymentPlanCalculateResponse
)
async def calculate_payment_plan(
    account_id: int,
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(CollectionsAccount).where(CollectionsAccount.id == account_id)
    )
    account = result.scalar_one_or_none()
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    usage = float(account.usage_balance)
    etf = float(account.etf_amount) if account.etf_flag else 0.0
    days = account.days_overdue

    options = []
    for n in [2, 3, 4]:
        installment = round(usage / n, 2)
        first_due = date.today()

        note = f"{n} equal monthly payments of ${installment:,.2f}."
        if n == 2:
            note += " Fastest resolution."
        elif n == 3:
            note += " Balanced option."
        else:
            note += " Extended option for high balances."

        options.append(
            {
                "num_installments": n,
                "installment_amount": installment,
                "frequency": "MONTHLY",
                "first_payment_due": first_due,
                "total_amount": usage,
                "notes": note,
            }
        )

    reasoning = (
        f"Account {account.customer_name} owes ${usage:,.2f} usage balance "
        f"({days} days overdue). "
        f"{'ETF of $' + str(etf) + ' flagged separately. ' if etf > 0 else ''}"
        f"Offering 3 monthly installment options."
    )

    return PaymentPlanCalculateResponse(
        account_id=account_id,
        usage_balance=usage,
        etf_amount=etf,
        etf_flag=account.etf_flag,
        options=options,
        llm_reasoning=reasoning,
    )


# =============================================================================
# DAILY SUMMARY
# =============================================================================


@router.get("/summary/today", response_model=DailyPaymentSummary)
async def get_daily_summary(
    db: AsyncSession = Depends(get_db),
):
    today = date.today()
    # A reversed payment was entered by mistake, so it was never received.
    result = await db.execute(
        select(Payment).where(
            Payment.received_date == today,
            Payment.status != PaymentStatus.REVERSED,
        )
    )
    payments = result.scalars().all()
    later = set((await db.execute(payments_split.later_shares())).scalars().all())   # a split is one payment

    by_method: dict = {}
    by_source: dict = {}
    bounced_amount = 0.0

    for p in payments:
        by_method[p.method] = by_method.get(p.method, 0) + p.amount
        by_source[p.source] = by_source.get(p.source, 0) + p.amount
        if p.is_bounced:
            bounced_amount += p.amount

    return DailyPaymentSummary(
        date=today,
        total_received=sum(p.amount for p in payments if not p.is_bounced),
        payment_count=sum(1 for p in payments if p.id not in later),
        by_method=by_method,
        by_source=by_source,
        etf_flags_triggered=sum(1 for p in payments if p.triggered_etf_flag),
        bounced_count=sum(1 for p in payments if p.is_bounced and p.id not in later),
        bounced_amount=bounced_amount,
        accounts_resolved=sum(1 for p in payments if p.balance_after == 0),
    )
