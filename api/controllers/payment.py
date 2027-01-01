# =============================================================================
# payments/service.py
# Core business logic — called by both the router and the import processor.
# This is the single source of truth for how payments affect account state.
# =============================================================================

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text, update
from datetime import date, datetime
from typing import Optional
import json
import logging

from models.payment import Payment, PaymentImport, PaymentPlanInstallment
from models.payment import PaymentStatus, PaymentSource, AppliedTo, InstallmentStatus

from models.collections import CollectionsAccount, CollectionsTimeline
from models.collections import CollectionStage, EventType
from controllers import account_ledger as ledger

logger = logging.getLogger(__name__)


# =============================================================================
# POST A SINGLE PAYMENT
# The core function. Called when a waiting payment is posted
# (controllers/payments_waiting.py); nothing else posts a payment.
# Handles: balance update, ETF flag check, timeline write, stage transition.
# =============================================================================


async def post_payment(
    db: AsyncSession,
    esiid: str,
    amount: float,
    payment_date: date,
    received_date: date,
    method: str,
    source: PaymentSource,
    entered_by: str,
    applied_to: AppliedTo = AppliedTo.USAGE,
    applied_to_etf: float = 0.0,
    reference_number: Optional[str] = None,
    account_number: Optional[str] = None,
    customer_name: Optional[str] = None,
    import_id: Optional[int] = None,
    notes: Optional[str] = None,
) -> Payment:
    """
    Post a payment against a customer ID (account_number). Does not commit:
    the caller saves the payment, its ledger row and its history together.

    Logic:
    1. Look up the customer ID's collections account
    2. Snapshot balances before
    3. Apply payment to usage first, then ETF if BOTH
    4. Check ETF flag condition
    5. Recalculate delinquency score
    6. Check if account should be resolved
    7. Write timeline entry
    8. Write payment record
    9. Check payment plan installment if active
    """

    # ── 1. Find account ────────────────────────────────────────────────────
    # Only the customer ID's own account: another customer's debt at the same
    # ESI ID is never lowered by this payment. Locked until the save, so two
    # payments posted at once cannot overwrite each other's balance.
    account = await _customer_account(db, account_number, esiid)

    # Snapshot balances (use 0 if account not in collections)
    usage_before = float(account.usage_balance or 0) if account else 0.0
    # A waived / already-collected ETF is no longer owed — don't let a payment
    # be applied against it (matches how total_due is computed elsewhere).
    etf_status_before = getattr(account.etf_status, "value", account.etf_status) if account else None
    etf_before = (
        float(account.etf_amount or 0)
        if account and etf_status_before not in ("WAIVED", "COLLECTED")
        else 0.0
    )
    total_before = usage_before + etf_before

    # ── 2. Calculate application split ────────────────────────────────────
    if applied_to == AppliedTo.USAGE:
        applied_usage = min(amount, usage_before)
        applied_etf = 0.0
    elif applied_to == AppliedTo.ETF:
        applied_usage = 0.0
        applied_etf = min(amount, etf_before)
    else:  # BOTH
        applied_etf = min(applied_to_etf, etf_before)
        applied_usage = min(amount - applied_etf, usage_before)

    usage_after = max(0.0, usage_before - applied_usage)
    etf_after = max(0.0, etf_before - applied_etf)
    total_after = usage_after + etf_after

    # ── 3. ETF flag check ─────────────────────────────────────────────────
    # Flag triggers when usage hits zero but ETF remains
    etf_flag_triggered = (
        usage_after == 0.0
        and etf_after > 0.0
        and account is not None
        and etf_before > 0
    )

    # ── 4. Write payment record ───────────────────────────────────────────
    payment = Payment(
        esiid=esiid,
        account_number=account_number or (account.account_number if account else None),
        customer_name=(account.customer_name if account else None) or customer_name or "Unknown",
        collections_account_id=account.id if account else None,
        payment_date=payment_date,
        received_date=received_date,
        amount=amount,
        method=method,
        reference_number=reference_number,
        applied_to=applied_to,
        applied_to_usage=applied_usage,
        applied_to_etf=applied_etf,
        balance_before=total_before,
        balance_after=total_after,
        usage_balance_before=usage_before,
        usage_balance_after=usage_after,
        etf_balance_before=etf_before,
        etf_balance_after=etf_after,
        triggered_etf_flag=etf_flag_triggered,
        source=source,
        import_id=import_id,
        entered_by=entered_by,
        status=PaymentStatus.POSTED,
        notes=notes,
    )
    db.add(payment)
    await db.flush()  # get payment.id

    # ── 5. Update collections account if linked ────────────────────────────
    if account:
        stage_before = getattr(account.stage, "value", account.stage)
        last_date_before = account.last_payment_date
        last_amount_before = account.last_payment_amount
        account.usage_balance = usage_after
        # Previously only usage was written back: the ETF balance never went
        # down.
        if applied_etf > 0:
            account.etf_amount = etf_after
            if etf_after == 0.0:
                account.etf_status = "COLLECTED"
                account.etf_flag = False
        account.amount_paid = (account.amount_paid or 0) + amount
        account.last_payment_date = received_date
        account.last_payment_amount = amount
        account.updated_at = datetime.utcnow()

        # ETF flag
        if etf_flag_triggered:
            account.etf_flag = True

        # Check if fully resolved
        is_resolved = usage_after == 0.0 and etf_after == 0.0
        if is_resolved:
            account.is_paid = True
            account.stage = CollectionStage.RESOLVED
            account.resolved_at = datetime.utcnow()

        # Recalculate delinquency score
        account.delinquency_score = _calc_delinquency_score(
            days_overdue=account.days_overdue,
            amount=total_after,
            track=account.track,
        )
        account.delinquency_tier = _score_to_tier(account.delinquency_score)

        # ── 6. Write timeline entry ────────────────────────────────────────
        event_type = (
            EventType.PAYMENT_RECEIVED
            if total_after == 0
            else EventType.PAYMENT_PARTIAL
        )
        if etf_flag_triggered:
            event_type = EventType.ETF_FLAGGED

        timeline_body = _build_payment_timeline_body(
            amount=amount,
            method=method,
            applied_usage=applied_usage,
            applied_etf=applied_etf,
            usage_before=usage_before,
            usage_after=usage_after,
            etf_before=etf_before,
            etf_after=etf_after,
            etf_flagged=etf_flag_triggered,
            resolved=is_resolved,
            source=source,
        )

        timeline = CollectionsTimeline(
            account_id=account.id,
            actor_type="SYSTEM" if source != PaymentSource.MANUAL else "HUMAN",
            actor_name=entered_by,
            event_type=event_type,
            subject=f"Payment posted — ${amount:,.2f} via {method}",
            body=timeline_body,
            event_metadata={
                "payment_id": payment.id,
                "amount": amount,
                "method": method,
                "source": source,
                "balance_before": total_before,
                "balance_after": total_after,
                "etf_flag": etf_flag_triggered,
                "resolved": is_resolved,
                # Needed to undo this payment exactly if it later bounces.
                "stage_before": stage_before,
                "etf_status_before": etf_status_before,
                "last_payment_date_before": last_date_before.isoformat() if last_date_before else None,
                "last_payment_amount_before": float(last_amount_before) if last_amount_before is not None else None,
            },
        )
        db.add(timeline)

        # ETF flag gets its own timeline entry for visibility
        if etf_flag_triggered:
            etf_timeline = CollectionsTimeline(
                account_id=account.id,
                actor_type="SYSTEM",
                actor_name="payment_processor",
                event_type=EventType.ETF_FLAGGED,
                subject="ETF balance open after usage cleared",
                body=(
                    f"Usage balance cleared (${usage_before:,.2f} → $0.00) but "
                    f"ETF of ${etf_after:,.2f} remains. "
                    f"Account flagged — ETF requires human negotiation."
                ),
                event_metadata={
                    "payment_id": payment.id,
                    "etf_amount": etf_after,
                },
            )
            db.add(etf_timeline)

        # ── 7. Check payment plan installments ────────────────────────────
        await _check_installment(db, account.id, payment.id, received_date, amount)

    await db.flush()
    return payment


# =============================================================================
# MARK PAYMENT AS BOUNCED
# =============================================================================


async def mark_bounced(
    db: AsyncSession,
    payment_id: int,
    bounce_reason: str,
    noted_by: str,
    notes: Optional[str] = None,
    commit: bool = True,
) -> Payment:
    payment = await locked_posted_payment(db, payment_id, "bounced")
    entry = await ledger_row(db, payment_id)
    before = payment_values(payment)

    payment.is_bounced = True
    payment.bounced_at = datetime.utcnow()
    payment.bounce_reason = bounce_reason
    payment.status = PaymentStatus.BOUNCED
    if notes:
        payment.notes = f"{payment.notes}\n{notes}" if payment.notes else notes

    account = await put_back_on_account(db, payment)
    if account:
        db.add(CollectionsTimeline(
            account_id=account.id,
            actor_type="HUMAN",
            actor_name=noted_by,
            event_type=EventType.PAYMENT_BOUNCED,
            subject=f"Payment bounced — ${payment.amount:,.2f} via {_word(payment.method)}",
            body=f"Reason: {bounce_reason}. Balance is now ${account.total_due:,.2f}.",
            event_metadata={
                "payment_id": payment.id,
                "amount": payment.amount,
                "bounce_reason": bounce_reason,
                "balance_restored_to": account.total_due,
            },
        ))

    # The amount is owed again on the account the payment is on. Written here,
    # not left to the ledger's payment sync: with one home left on the ESI ID
    # the sync would put a closed customer's returned payment on the new one.
    entry_id = None
    if entry:
        today = date.today()
        row = await ledger.insert_entry(
            db, esi_id=entry["esi_id"], account_number=entry["account_number"],
            entry_type="returned_payment", amount=-ledger.money(entry["amount"]),
            entry_date=today, posted_date=today, status="posted", payment_id=payment.id,
            # The description prints on the bill: the payment's own number, not the staff's reason.
            reference="Returned Payment", description=entry["description"],
            entered_by=noted_by[:100])
        entry_id = row["id"]
    await add_history(db, "bounced", noted_by, payment_id=payment.id, ledger_entry_id=entry_id,
                      reason=bounce_reason, before=before, after=payment_values(payment))

    if commit:
        await db.commit()
        await db.refresh(payment)
    return payment


# =============================================================================
# SHARED BY BOUNCE, UNPOST AND REVERSE
# =============================================================================


def _word(v) -> str:
    return str(getattr(v, "value", v))


async def _customer_account(db: AsyncSession, customer_id: Optional[str], esiid: str
                            ) -> Optional[CollectionsAccount]:
    """The customer ID's own collections account, locked until the save."""
    cid = (customer_id or "").strip()
    if not cid:
        return None
    r = await db.execute(
        select(CollectionsAccount)
        .where(CollectionsAccount.account_number == cid)
        .order_by((CollectionsAccount.esiid == esiid).desc(), CollectionsAccount.id.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return r.scalars().first()


async def locked_posted_payment(db: AsyncSession, payment_id: int, what: str) -> Payment:
    r = await db.execute(
        select(Payment).where(Payment.id == payment_id)
        .with_for_update().execution_options(populate_existing=True))
    payment = r.scalar_one_or_none()
    if not payment:
        raise ValueError(f"Payment {payment_id} not found")
    if payment.status != PaymentStatus.POSTED:
        raise ValueError(f"This payment is {_word(payment.status).lower().replace('_', ' ')}; "
                         f"only a posted payment can be {what}")
    return payment


async def ledger_row(db: AsyncSession, payment_id: int) -> Optional[dict]:
    """The payment's own row in the account ledger, locked. None for an older
    payment not copied there yet. Refused when a person already corrected it."""
    r = await db.execute(text(
        "SELECT id, entry_no, esi_id, account_number, amount, billed_invoice_id, entry_date, posted_date,"
        " reference, description, entered_by FROM account_ledger"
        " WHERE payment_id = :p AND entry_type = 'payment' AND status = 'posted' FOR UPDATE"),
        {"p": payment_id})
    row = r.mappings().first()
    if not row:
        return None
    done = (await db.execute(text(
        "SELECT entry_no FROM account_ledger WHERE corrects_entry_id = :i AND status <> 'void'"),
        {"i": row["id"]})).scalar()
    if done:
        raise ValueError(f"This payment was already corrected in the ledger by {done}")
    return dict(row)


def payment_values(p: Payment) -> dict:
    """What the history keeps of a payment."""
    # Only what is loaded: a value the database fills in is not there until read back.
    return {c.name: p.__dict__[c.key] for c in Payment.__table__.columns if c.key in p.__dict__}


def _plain(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if hasattr(v, "value"):
        return v.value
    return str(v)


async def add_history(db: AsyncSession, action: str, actor: str, *, waiting_id: Optional[int] = None,
                      payment_id: Optional[int] = None, ledger_entry_id: Optional[int] = None,
                      reason: Optional[str] = None, before: Optional[dict] = None,
                      after: Optional[dict] = None) -> None:
    """One row per change; never edited or deleted."""
    js = lambda d: json.dumps(d, default=_plain) if d else None
    await db.execute(text(
        "INSERT INTO payments_history (action, waiting_id, payment_id, ledger_entry_id, actor, reason,"
        " before_json, after_json, created_at) VALUES (:a, :w, :p, :l, :by, :r, :b, :f, :t)"),
        {"a": action, "w": waiting_id, "p": payment_id, "l": ledger_entry_id, "by": actor[:100],
         "r": (reason or "")[:500] or None, "b": js(before), "f": js(after), "t": datetime.now()})


def reopen_account(account: CollectionsAccount, closing: dict) -> None:
    """Money is owed again: the account is open, at the stage it had before what
    closed it (closing: the timeline values written then)."""
    if account.is_paid and account.total_due > 0:
        account.is_paid = False
        account.resolved_at = None
        if _word(account.stage) == "RESOLVED":
            account.stage = closing.get("stage_before") or (
                "REMINDER" if _word(account.track) == "ACTIVE" else "EMAIL_OUTREACH")
            account.stage_entered_at = datetime.utcnow()


async def put_back_on_account(db: AsyncSession, payment: Payment, taken_back: bool = False
                              ) -> Optional[CollectionsAccount]:
    """Add back to the collections account only what this payment took off it,
    so payments posted after it are kept. taken_back=True (unposted or reversed:
    the payment should not have been there) also gives back its installment and
    its 'last payment'."""
    if not payment.collections_account_id:
        return None
    account = (await db.execute(
        select(CollectionsAccount).where(CollectionsAccount.id == payment.collections_account_id)
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    if not account:
        return None

    metas = (await db.execute(
        select(CollectionsTimeline.event_metadata)
        .where(CollectionsTimeline.account_id == account.id)
        .order_by(CollectionsTimeline.id.desc()))).scalars().all()
    # The entry carrying balance_before is the one written when it was posted
    # (its ETF_FLAGGED entry shares payment_id but not the snapshot). An adjustment
    # that closed the account has one too.
    posts = [m for m in metas if m and "balance_before" in m]
    snap = next((m for m in posts if m.get("payment_id") == payment.id), {})

    etf_back = float(payment.applied_to_etf or 0)
    account.usage_balance = round(float(account.usage_balance or 0) + float(payment.applied_to_usage or 0), 2)
    if etf_back > 0:
        account.etf_amount = round(float(account.etf_amount or 0) + etf_back, 2)
        if _word(account.etf_status) == "COLLECTED":
            before = snap.get("etf_status_before")
            account.etf_status = before if before and before != "COLLECTED" else "PENDING"
    account.amount_paid = max(0.0, round(float(account.amount_paid or 0) - float(payment.amount), 2))
    if account.usage_balance > 0:
        if payment.triggered_etf_flag:
            account.etf_flag = False
    elif etf_back > 0 and account.etf_amount > 0:
        account.etf_flag = True

    reopen_account(account, snap if snap.get("resolved") else next((m for m in posts if m.get("resolved")), {}))

    if taken_back:
        # The column holds date and time; the payment has only the date.
        if (account.last_payment_date and account.last_payment_date.strftime("%Y-%m-%d")
                == payment.received_date.strftime("%Y-%m-%d")
                and round(float(account.last_payment_amount or 0), 2) == round(float(payment.amount), 2)):
            prev = (await db.execute(
                select(Payment.received_date, Payment.amount)
                .where(Payment.collections_account_id == account.id, Payment.id != payment.id,
                       Payment.status == PaymentStatus.POSTED)
                .order_by(Payment.received_date.desc(), Payment.id.desc()).limit(1))).first()
            if prev:
                account.last_payment_date, account.last_payment_amount = prev
            else:
                d = snap.get("last_payment_date_before")
                account.last_payment_date = datetime.fromisoformat(d) if d else None
                account.last_payment_amount = snap.get("last_payment_amount_before")
        await db.execute(
            update(PaymentPlanInstallment)
            .where(PaymentPlanInstallment.payment_id == payment.id)
            .values(payment_id=None, paid_date=None, paid_amount=0.0,
                    status=InstallmentStatus.SCHEDULED))

    account.delinquency_score = _calc_delinquency_score(
        days_overdue=account.days_overdue, amount=account.total_due, track=_word(account.track))
    account.delinquency_tier = _score_to_tier(account.delinquency_score)
    return account


# =============================================================================
# IMPORT PROCESSOR
# Called after user confirms the preview. Every row goes to the waiting list;
# a person posts it from there.
# =============================================================================


async def process_import(
    db: AsyncSession,
    import_id: int,
    rows: list,
    uploaded_by: str,
    source: PaymentSource,
) -> dict:
    """
    Process a committed import.
    Each row: {esiid, account_number, customer_name, payment_date, amount, method}
    Returns summary stats.
    """
    from controllers.payments_waiting import add_waiting

    stats = {
        "rows_processed": 0,
        "rows_skipped": 0,
        "rows_errored": 0,
        "total_payment_amount": 0.0,
        "accounts_updated": 0,
        "accounts_resolved": 0,
        "etf_flags_triggered": 0,
        "bounced_found": 0,
        "errors": [],
    }

    for i, row in enumerate(rows):
        try:
            async with db.begin_nested():
                await add_waiting(
                    db, uploaded_by, source=_word(source), esi_id=row.get("esiid"),
                    customer_id=row.get("account_number"), customer_name=row.get("customer_name"),
                    amount=row.get("amount"), payment_date=row.get("payment_date"),
                    method=row.get("method"), import_id=import_id, file_row=i + 2)
            stats["rows_processed"] += 1
            stats["total_payment_amount"] += float(row["amount"])

        except Exception as e:
            stats["rows_errored"] += 1
            stats["errors"].append(
                {
                    "row": i + 2,  # 1-indexed, row 1 is header
                    "esiid": row.get("esiid", "unknown"),
                    "error": str(e),
                }
            )
            logger.warning(f"Import row {i+2} error: {e}")
            continue

    # Update import record
    await db.execute(
        update(PaymentImport)
        .where(PaymentImport.id == import_id)
        .values(
            status=(
                "COMPLETED" if stats["rows_errored"] == 0 else "COMPLETED_WITH_ERRORS"
            ),
            processed_at=datetime.utcnow(),
            rows_processed=stats["rows_processed"],
            rows_errored=stats["rows_errored"],
            total_payment_amount=stats["total_payment_amount"],
            accounts_updated=stats["accounts_updated"],
            accounts_resolved=stats["accounts_resolved"],
            etf_flags_triggered=stats["etf_flags_triggered"],
            error_log=stats["errors"] if stats["errors"] else None,
        )
    )
    await db.commit()
    return stats


# =============================================================================
# PARSE SHEET ROWS
# Converts raw Excel/CSV rows into normalized dicts for process_import.
# Handles the column formats from both payment sheet and billing sheet.
# =============================================================================


def parse_payment_sheet_rows(raw_rows: list, file_type: str) -> tuple[list, list]:
    """
    Returns (valid_rows, error_rows)
    Strips $, commas, whitespace. Normalises dates. Flags bad rows.
    """
    valid, errors = [], []
    strip_chars = str.maketrans("", "", "$,")

    for i, row in enumerate(raw_rows):
        try:
            if file_type == "PAYMENT_SHEET":
                # Col positions from old PHP: 1=date, 6=cust_id/esiid, 8=premise, 21=dnp
                esiid = str(row.get("esiid") or row.get(7, "")).strip()
                account_number = str(
                    row.get("account_number") or row.get(5, "")
                ).strip()
                customer_name = str(row.get("customer_name") or row.get(4, "")).strip()
                amount_raw = str(row.get("amount") or row.get(10, "0")).translate(
                    strip_chars
                )
                payment_date = row.get("payment_date") or row.get(0)
                method = str(row.get("method", "ACH")).upper()

            else:  # BILLING_SHEET — cols from upload_sheet.php
                esiid = str(row.get(1, "")).strip()  # premise_id
                account_number = str(row.get(0, "")).strip()  # cust_id
                customer_name = str(row.get(4, "")).strip()  # comp_name
                amount_raw = str(row.get(11, "0")).translate(
                    strip_chars
                )  # total_due_amt
                payment_date = row.get(8)  # last_payment_date
                method = "ACH"

            if not esiid and not account_number:
                raise ValueError("Missing customer ID and ESI ID")
            amount = float(amount_raw or 0)
            if amount <= 0:
                raise ValueError(f"Invalid amount: {amount_raw}")

            valid.append(
                {
                    "esiid": esiid,
                    "account_number": account_number,
                    "customer_name": customer_name,
                    "amount": amount,
                    "payment_date": payment_date,
                    "method": (
                        method if method in ("ACH", "CC", "CHECK", "WIRE") else "OTHER"
                    ),
                }
            )

        except Exception as e:
            errors.append({"row": i + 2, "error": str(e), "raw": str(row)})

    return valid, errors


# =============================================================================
# HELPERS
# =============================================================================


def _calc_delinquency_score(days_overdue: int, amount: float, track: str) -> int:
    """
    Score = days weight (0-50) + amount weight (0-30) + track weight (0-20)
    Max = 100
    """
    # Days overdue: 0–50 points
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

    # Amount: 0–30 points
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

    # Track: inactive is harder to collect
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


def _build_payment_timeline_body(
    amount,
    method,
    applied_usage,
    applied_etf,
    usage_before,
    usage_after,
    etf_before,
    etf_after,
    etf_flagged,
    resolved,
    source,
) -> str:
    lines = [f"Payment of ${amount:,.2f} posted via {method} from {source}."]

    if applied_usage > 0:
        lines.append(
            f"Applied to usage balance: ${applied_usage:,.2f} "
            f"(${usage_before:,.2f} → ${usage_after:,.2f})"
        )
    if applied_etf > 0:
        lines.append(
            f"Applied to ETF: ${applied_etf:,.2f} "
            f"(${etf_before:,.2f} → ${etf_after:,.2f})"
        )
    if etf_flagged:
        lines.append(
            f"⚠ ETF FLAGGED: Usage balance cleared but ${etf_after:,.2f} ETF remains."
        )
    if resolved:
        lines.append("✓ Account fully resolved — balance is $0.00.")

    return "\n".join(lines)


async def _check_installment(
    db: AsyncSession,
    account_id: int,
    payment_id: int,
    paid_date: date,
    amount: float,
) -> None:
    """
    If account has an active payment plan, mark the next scheduled
    installment as paid or partial.
    """
    result = await db.execute(
        select(PaymentPlanInstallment)
        .where(
            PaymentPlanInstallment.collections_account_id == account_id,
            PaymentPlanInstallment.status == InstallmentStatus.SCHEDULED,
        )
        .order_by(PaymentPlanInstallment.due_date.asc())
        .limit(1)
    )
    installment = result.scalar_one_or_none()
    if not installment:
        return

    installment.payment_id = payment_id
    installment.paid_date = paid_date
    installment.paid_amount = amount
    installment.status = (
        InstallmentStatus.PAID
        if amount >= installment.amount_due
        else InstallmentStatus.PARTIAL
    )
