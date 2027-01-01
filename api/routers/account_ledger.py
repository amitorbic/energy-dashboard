"""Account ledger endpoints (billing engine step 1). Logic: controllers/account_ledger.py."""
import io
from datetime import date
from typing import Optional

import pandas as pd
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger
from middleware.auth import require_admin, require_auth
from utils.database import get_db

router = APIRouter(prefix="/billing-engine/ledger", tags=["billing-engine"])


def _who(user) -> str:
    u = user if isinstance(user, dict) else {}
    return str(u.get("email") or u.get("username") or u.get("user_id") or "system")


def _out(v):
    if isinstance(v, dict):
        return {k: _out(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_out(x) for x in v]
    if hasattr(v, "isoformat"):
        return v.isoformat()
    if v.__class__.__name__ == "Decimal":
        return str(v)
    return v


class LogFields(BaseModel):
    plan_group: Optional[str] = None
    utility_name: Optional[str] = None
    market: Optional[str] = None
    operating_company: Optional[str] = None


class AdjustmentIn(LogFields):
    esi_id: str
    account_number: Optional[str] = None
    amount: float
    tax_amount: float = 0
    reference: str = Field(..., description="Adjustment name, e.g. Late Payment Charges")
    description: Optional[str] = None
    entry_date: date = Field(default_factory=date.today)
    post_now: bool = False


class TransferIn(BaseModel):
    from_esi_id: str
    from_account_number: Optional[str] = None
    to_esi_id: str
    to_account_number: Optional[str] = None
    amount: float
    reference: str = "Account Transfer"
    description: Optional[str] = None
    entry_date: date = Field(default_factory=date.today)
    post_now: bool = False


async def _run(db, coro):
    try:
        result = await coro
    except ledger.LedgerError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    await db.commit()
    return result


@router.get("/account/{esi_id}")
async def get_account(esi_id: str, account_number: Optional[str] = Query(None),
                      db: AsyncSession = Depends(get_db)):
    """Every ledger row of one account and its posted balance. Without
    account_number, the customer on the meter's newest contract is used."""
    acct = account_number or await ledger.account_for_esi(db, esi_id)
    rows = await ledger.account_rows(db, esi_id, acct)
    pending = sum((ledger.row_total(r) for r in rows if r["status"] == "pending"), ledger.money(0))
    return _out({"esi_id": esi_id, "account_number": acct, "balance": ledger.balance(rows),
                 "pending_total": pending, "entries": rows})


@router.get("/account/{esi_id}/next-bill")
async def next_bill(esi_id: str, account_number: Optional[str] = Query(None),
                    invoice_date: Optional[date] = Query(None),
                    current_charges: float = Query(0),
                    db: AsyncSession = Depends(get_db)):
    """What the next bill's balance block would show if made on invoice_date (default today)."""
    invoice_date = invoice_date or date.today()
    acct = account_number or await ledger.account_for_esi(db, esi_id, invoice_date)
    fig = await ledger.preview_bill(db, esi_id, acct, invoice_date, current_charges)
    return _out({"esi_id": esi_id, "account_number": acct, **fig})


@router.post("/sync-payments")
async def sync_payments(esi_id: Optional[str] = Body(None, embed=True),
                        db: AsyncSession = Depends(get_db)):
    """Copy posted / bounced payments from the payments table into the ledger."""
    return await _run(db, ledger.sync_payments(db, esi_id))


async def _admin_to_post(post_now: bool, user: dict) -> None:
    """Staff enter, an admin posts (user, 2026-12-26)."""
    if post_now:
        await require_admin(user)


@router.post("/adjustments")
async def add_adjustment(body: AdjustmentIn, db: AsyncSession = Depends(get_db),
                         user: dict = Depends(require_auth)):
    await _admin_to_post(body.post_now, user)
    return await _run(db, ledger.add_adjustment(
        db, esi_id=body.esi_id, account_number=body.account_number, amount=body.amount,
        tax_amount=body.tax_amount, reference=body.reference, description=body.description,
        entry_date=body.entry_date, entered_by=_who(user), entry_source="manual",
        post_now=body.post_now, plan_group=body.plan_group, utility_name=body.utility_name,
        market=body.market, operating_company=body.operating_company))


@router.post("/transfers")
async def add_transfer(body: TransferIn, db: AsyncSession = Depends(get_db),
                       user: dict = Depends(require_auth)):
    await _admin_to_post(body.post_now, user)
    return await _run(db, ledger.add_transfer(
        db, from_esi=body.from_esi_id, from_account=body.from_account_number,
        to_esi=body.to_esi_id, to_account=body.to_account_number, amount=body.amount,
        reference=body.reference, description=body.description, entry_date=body.entry_date,
        entered_by=_who(user), post_now=body.post_now))


@router.patch("/entries/{entry_id}")
async def edit_entry(entry_id: int, changes: dict = Body(...),
                     db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Edit a pending entry. Posted entries cannot be edited."""
    return _out(await _run(db, ledger.edit_pending(db, entry_id, changes, _who(user))))


@router.post("/entries/{entry_id}/post")
async def post_entry(entry_id: int, posted_date: Optional[date] = Body(None, embed=True),
                     db: AsyncSession = Depends(get_db), user: dict = Depends(require_admin)):
    return {"posted_ids": await _run(db, ledger.post_entry(db, entry_id, _who(user), posted_date))}


@router.post("/entries/{entry_id}/void")
async def void_entry(entry_id: int, db: AsyncSession = Depends(get_db),
                     user: dict = Depends(require_auth)):
    return {"voided_ids": await _run(db, ledger.void_entry(db, entry_id, _who(user)))}


@router.post("/entries/{entry_id}/correct")
async def correct_entry(entry_id: int, description: Optional[str] = Body(None, embed=True),
                        post_now: bool = Body(False, embed=True),
                        db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Undo a posted entry with a new entry of the opposite amount."""
    await _admin_to_post(post_now, user)
    return await _run(db, ledger.correct_entry(db, entry_id, _who(user), description, post_now))


_OB_COLUMNS = {
    "esi_id": ("esi id", "esiid", "esi_id", "premise id", "premise_id"),
    "account_number": ("account number", "account_number", "cust id", "cust_id", "customer id"),
    "amount": ("amount", "balance", "opening balance"),
    "as_of_date": ("as of date", "as_of_date", "as of", "date"),
}


@router.post("/opening-balances")
async def opening_balances(file: UploadFile = File(...), dry_run: bool = Form(True),
                           db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Upload opening balances (CSV or Excel): ESI ID, Account Number (optional),
    Amount (+ owed, - credit), As Of Date. dry_run=true only checks the file.
    Nothing is written unless every row is valid."""
    raw = await file.read()
    try:
        if (file.filename or "").lower().endswith((".xlsx", ".xls")):
            df = pd.read_excel(io.BytesIO(raw), dtype=str)
        else:
            df = pd.read_csv(io.BytesIO(raw), dtype=str)
    except Exception:
        raise HTTPException(status_code=422, detail="Could not read the file as CSV or Excel")
    lower = {str(c).strip().lower(): c for c in df.columns}
    cols = {}
    for key, names in _OB_COLUMNS.items():
        for n in names:
            if n in lower:
                cols[key] = lower[n]
                break
    missing = [k for k in ("esi_id", "amount", "as_of_date") if k not in cols]
    if missing:
        raise HTTPException(status_code=422, detail=f"Missing column(s): {', '.join(missing)}")
    df = df.where(pd.notna(df), None)
    rows = [{k: rec.get(c) for k, c in cols.items()} for rec in df.to_dict("records")]
    return _out(await _run(db, ledger.import_opening_balances(db, rows, _who(user), dry_run)))
