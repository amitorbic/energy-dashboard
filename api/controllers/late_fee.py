"""Due days and late fees (billing engine step 3).

Terms come from the customer's contract (set at enrollment):
contract_renewal.due_days and late_fee_pct. Blank = the company default,
BILL_DUE_DAYS (16) and LATE_FEE_PCT (5). late_fee_pct 0 = no late fee.

A bill's due date = invoice date + due days, set when the bill is generated.

Late fee (user, 2026-12-22): once a bill's due date has passed, a daily run
charges the contract's % on what is still unpaid; late fees are never charged
a late fee. The fee goes on the account as a posted 'late_fee' ledger row and
the next bill picks it up. One late fee per bill at most.

Unpaid = the bill's amount due, less any late fees inside it, less payments
and credits posted since that bill (a returned payment adds back). Payments
count against the bill's other charges before its late fees.
Only the account's latest bill is charged: once a newer bill is out, the
older one's unpaid amount is in the newer bill's balance.

A late fee is an adjustment with its own posting, like payments: unposting
or reverting a bill leaves it posted. A wrong one is fixed on its own.
"""
import os
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger
from controllers.billing_engine import _parse_date

LATE_FEE_BY = "system (late fee run)"
CREDIT_TYPES = {"payment", "returned_payment"}


def default_due_days() -> int:
    return int(os.getenv("BILL_DUE_DAYS") or 16)


def default_late_fee_pct() -> Decimal:
    return Decimal(str(os.getenv("LATE_FEE_PCT") or 5))


async def contract_terms(db: AsyncSession, esi_id: str, on: Optional[date]) -> dict:
    """Due days and late fee % for this meter on a day: the active contract
    covering that day (else the latest active one), else company defaults."""
    r = await db.execute(text("""
        SELECT serial, contract_start_date, contract_end_date, due_days, late_fee_pct,
               cust_type, master_customer_id, bill_to_id
        FROM contract_renewal
        WHERE premise_id = :e AND status = 'active'
        ORDER BY contract_start_date DESC, serial DESC
    """), {"e": esi_id})
    rows = [dict(m) for m in r.mappings().fetchall()]
    pick = None
    for c in rows:
        start = c["contract_start_date"]
        start = start if isinstance(start, date) or start is None else _parse_date(str(start))
        end = _parse_date(str(c["contract_end_date"] or ""))
        if on and start and start <= on and (end is None or on <= end):
            pick = c
            break
    pick = pick or (rows[0] if rows else None)
    due_src = pick
    master_id = ((pick.get("master_customer_id") or pick.get("bill_to_id") or "").strip()
                 if pick and (pick.get("cust_type") or "").lower() == "sub" else "")
    if master_id:
        # A sub billed under a master gets the master's due date (user, 2026-12-22).
        # Once the sub is taken off the master (link cleared), its own terms apply.
        m = await db.execute(text("""
            SELECT due_days FROM contract_renewal
            WHERE cust_id = :m AND cust_type = 'Master' AND status = 'active'
            ORDER BY contract_start_date DESC, serial DESC LIMIT 1
        """), {"m": master_id})
        mrow = m.mappings().first()
        if mrow is not None:
            due_src = dict(mrow)
    due = due_src["due_days"] if due_src and due_src["due_days"] is not None else default_due_days()
    pct = (Decimal(str(pick["late_fee_pct"])) if pick and pick["late_fee_pct"] is not None
           else default_late_fee_pct())
    return {"contract_serial": pick["serial"] if pick else None,
            "due_days": int(due), "late_fee_pct": pct,
            "due_days_from_master": master_id if due_src is not pick else None,
            "own_due_days": int(pick["due_days"] if pick and pick["due_days"] is not None
                                else default_due_days()),
            "from_contract": bool(pick and (due_src["due_days"] is not None
                                           or pick["late_fee_pct"] is not None))}


def due_date_for(invoice_date: date, due_days: int) -> date:
    return invoice_date + timedelta(days=due_days)


def unpaid_amount(rows: list, invoice_row_id: int, amount_due, today: date) -> Decimal:
    """Pure math. rows: the account's ledger rows; invoice_row_id: the bill's
    own 'invoice' row. Late fees are left out of the base, and so are the
    entries that waive or correct one: they belong to the fee."""
    base = ledger.money(amount_due)
    of_fees = {r["id"] for r in rows if r["entry_type"] == "late_fee"}
    for r in sorted((r for r in rows if r.get("corrects_entry_id")), key=lambda r: r["id"]):
        if r["corrects_entry_id"] in of_fees:
            of_fees.add(r["id"])
    for r in rows:
        if r.get("status") != "posted":
            continue
        t = r["entry_type"]
        if t == "late_fee" or r.get("id") in of_fees:
            if r.get("billed_invoice_id") is not None:
                base -= ledger.row_total(r)          # a late fee (or its credit) inside the bill
            continue
        if r.get("billed_invoice_id") is not None or t in ledger.NOT_PICKED_UP:
            continue
        pd = r.get("posted_date")
        if pd is None or pd > today:
            continue
        amt = ledger.row_total(r)
        if t in CREDIT_TYPES or amt < 0:             # payments, bounces, credits since the bill
            base += amt
    return base


def fee_for(unpaid: Decimal, pct: Decimal) -> Decimal:
    if unpaid <= 0 or pct <= 0:
        return Decimal("0.00")
    return (unpaid * pct / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


async def run_late_fees(db: AsyncSession, today: Optional[date] = None,
                        dry_run: bool = False, by: str = LATE_FEE_BY) -> dict:
    """The daily run. Looks at posted / sent bills past their due date that
    have no late fee yet. Commits unless dry_run."""
    today = today or date.today()
    r = await db.execute(text("""
        SELECT i.id, i.invoice_number, i.esi_id, i.account_number, i.invoice_date,
               i.due_date, i.amount_due, i.billing_period_id, bp.service_end
        FROM invoices i
        LEFT JOIN billing_periods bp ON bp.id = i.billing_period_id
        WHERE i.status IN ('posted', 'sent') AND i.due_date IS NOT NULL AND i.due_date < :t
          AND NOT EXISTS (SELECT 1 FROM account_ledger l WHERE l.late_fee_invoice_id = i.id)
        ORDER BY i.due_date, i.id
    """), {"t": today})
    bills = [dict(m) for m in r.mappings().fetchall()]
    out = {"run_date": today.isoformat(), "dry_run": dry_run, "checked": len(bills),
           "charged": 0, "charged_total": Decimal("0.00"), "paid_or_no_fee": 0,
           "newer_bill_out": 0, "errors": [], "fees": []}
    synced = set()
    for b in bills:
        try:
            if b["esi_id"] not in synced and not dry_run:
                await ledger.sync_payments(db, b["esi_id"])
                synced.add(b["esi_id"])
            rows = await ledger.account_rows(db, b["esi_id"], b["account_number"])
            own = [x for x in rows if x["entry_type"] == "invoice" and x["invoice_id"] == b["id"]]
            if not own:
                out["errors"].append({"invoice_id": b["id"], "reason": "bill is not in the ledger"})
                continue
            own = own[0]
            if any(x["entry_type"] == "invoice" and x["id"] > own["id"] for x in rows):
                out["newer_bill_out"] += 1
                continue
            terms = await contract_terms(db, b["esi_id"], b["service_end"])
            unpaid = unpaid_amount(rows, own["id"], b["amount_due"], today)
            fee = fee_for(unpaid, terms["late_fee_pct"])
            if fee <= 0:
                out["paid_or_no_fee"] += 1
                continue
            pct = terms["late_fee_pct"].normalize()
            entry = None
            if not dry_run:
                entry = await ledger.insert_entry(
                    db, esi_id=b["esi_id"], account_number=b["account_number"],
                    entry_type="late_fee", amount=fee, entry_date=today, posted_date=today,
                    status="posted", reference=b["invoice_number"],
                    description=(f"Late fee {pct}% of {unpaid} unpaid after "
                                 f"due date {b['due_date']:%m/%d/%Y}")[:255],
                    entry_source="system", entered_by=by)
                await db.execute(text(
                    "UPDATE account_ledger SET late_fee_invoice_id = :i WHERE id = :id"),
                    {"i": b["id"], "id": entry["id"]})
            out["charged"] += 1
            out["charged_total"] += fee
            out["fees"].append({"invoice_id": b["id"], "unpaid": str(unpaid),
                                "late_fee_pct": str(pct), "fee": str(fee),
                                "entry_no": entry["entry_no"] if entry else None})
        except Exception as e:  # one bad account must not stop the run
            out["errors"].append({"invoice_id": b["id"], "reason": str(e)[:300]})
    if dry_run:
        await db.rollback()
    else:
        await db.commit()
    out["charged_total"] = str(out["charged_total"])
    return out
