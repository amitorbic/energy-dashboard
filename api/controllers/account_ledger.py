"""Account balance ledger (billing engine step 1).

One account = customer number + ESI ID; a master's own meter is an account
like any other. Every money event is one row in account_ledger, signed:
+ owed, - credit. The balance is the sum of 'posted' rows.

Rules held here:
  * 'pending' rows can be edited or voided; 'posted' rows are never changed,
    only corrected by a new row that points at them (corrects_entry_id).
  * A bill picks up every posted payment / adjustment not yet billed whose
    posted_date is on or before the invoice date ("applied on the next bill").
  * amount_due = previous_balance + current charges + adjustments - payments
    (the rule iSigma bills followed on every row checked).
  * Payments come from the payments table until the payment module exists:
    each POSTED payment becomes a 'payment' row; a bounced one also gets a
    'returned_payment' row adding it back. iSigma showed returned payments as
    adjustments, so they count in adjustments_total on the bill.

Migration: 077_create_account_ledger.sql.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CENT = Decimal("0.01")

ENTRY_PREFIX = {
    "opening_balance": "OB",
    "invoice": "IV",
    "payment": "PY",
    "returned_payment": "RP",
    "adjustment": "AJ",
    "transfer": "XR",
    "rebill": "RI",
    "late_fee": "LF",
}

# Rows that show on a bill as payments; everything else unbilled is an adjustment.
PAYMENT_TYPES = {"payment"}
# Rows that are never "picked up" as payments/adjustments by a bill.
NOT_PICKED_UP = {"opening_balance", "invoice"}


class LedgerError(ValueError):
    """A ledger rule was broken; the message is safe to show the user."""


def money(v) -> Decimal:
    if v is None or v == "":
        return Decimal("0.00")
    return Decimal(str(v)).quantize(CENT, rounding=ROUND_HALF_UP)


def row_total(r: dict) -> Decimal:
    return money(r.get("amount")) + money(r.get("tax_amount"))


# ---------------------------------------------------------------------------
# Pure math — no database. Tested directly.
# ---------------------------------------------------------------------------

def bill_figures(rows: Iterable[dict], invoice_date: date, current_charges) -> dict:
    """The balance block of one bill.

    rows: every ledger row of the account (any status). Only 'posted' rows
    count. Previous balance = rows already billed + opening balances. Picked
    up = posted, not yet billed, posted on/before invoice_date, and not an
    invoice or opening balance.
    """
    previous = Decimal("0.00")
    payments = Decimal("0.00")
    adjustments = Decimal("0.00")
    picked: list = []
    for r in rows:
        if r.get("status") != "posted":
            continue
        t = r["entry_type"]
        if r.get("billed_invoice_id") is not None or t == "opening_balance":
            previous += row_total(r)
            continue
        if t in NOT_PICKED_UP:
            continue
        pd = r.get("posted_date")
        if pd is None or pd > invoice_date:
            continue
        picked.append(r["id"])
        if t in PAYMENT_TYPES:
            payments -= row_total(r)          # payment rows are negative
        else:
            adjustments += row_total(r)
    current = money(current_charges)
    return {
        "previous_balance": previous,
        "payments_total": payments,
        "adjustments_total": adjustments,
        "current_charges": current,
        "amount_due": previous + current + adjustments - payments,
        "picked_ids": picked,
    }


def balance(rows: Iterable[dict]) -> Decimal:
    return sum((row_total(r) for r in rows if r.get("status") == "posted"), Decimal("0.00"))


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------

_COLS = ("id, entry_no, account_number, esi_id, entry_type, amount, tax_amount, "
         "reference, description, entry_date, posted_date, status, invoice_id, late_fee_invoice_id, "
         "billed_invoice_id, payment_id, corrects_entry_id, transfer_group, "
         "entry_source, entered_by, modified_by, modified_at, plan_group, "
         "utility_name, market, operating_company, created_at")


def _acct_clause(account_number: Optional[str]) -> str:
    return "account_number = :acct" if account_number else "account_number IS NULL"


async def active_customer_ids(db: AsyncSession, esi_id: str) -> list[str]:
    """Customer IDs of the ESI ID's active enrollments (status 'active' or
    'going_final'). Enrolling an ESI ID makes a home for it, and the customer
    ID names that home; all operations sit under it (user, 2026-12-23). An ESI
    ID has at most one active home: more than one is an error (red flag). When
    an ESI ID goes inactive its account closes with its customer ID; enrolling
    it again gives a new customer ID."""
    r = await db.execute(text("""
        SELECT DISTINCT customer_id FROM enrollment_masterroll
        WHERE esi_id = :esi AND status IN ('active', 'going_final')
          AND customer_id IS NOT NULL AND customer_id <> ''
    """), {"esi": esi_id})
    return [str(x[0]).strip() for x in r.fetchall()]


def _day(v):
    return v.date() if isinstance(v, datetime) else v


async def _two_homes(db: AsyncSession, esi_id: str) -> Optional[list[dict]]:
    """The ESI ID's going-final and active homes, when it has exactly one of
    each (Assignment, move-out, switch); otherwise None."""
    r = await db.execute(text("""
        SELECT customer_id, status, service_start, service_end FROM enrollment_masterroll
        WHERE esi_id = :esi AND status IN ('active', 'going_final')
          AND customer_id IS NOT NULL AND customer_id <> ''
    """), {"esi": esi_id})
    homes = [dict(m) for m in r.mappings().all()]
    if sorted(h["status"] for h in homes) != ["active", "going_final"]:
        return None
    for h in homes:
        h["customer_id"] = str(h["customer_id"]).strip()
        h["service_start"], h["service_end"] = _day(h["service_start"]), _day(h["service_end"])
    return homes


async def customer_id_for_period(db: AsyncSession, esi_id: str,
                                 start: date, end: date) -> Optional[str]:
    """Customer ID of the home a bill's service period belongs to, when the ESI
    ID has one going-final and one active home. A home fits when its
    service_start is on or before the period start and its service_end (blank =
    still running; a blank end on the going-final home is flagged on the bill)
    is on or after the period end. Only one home may fit; both or neither gives
    None, and the bill is held (user, 2026-12-24)."""
    homes = await _two_homes(db, esi_id)
    if not homes:
        return None
    fits = [h["customer_id"] for h in homes
            if (h["service_start"] is None or h["service_start"] <= start)
            and (h["service_end"] is None or h["service_end"] >= end)]
    return fits[0] if len(fits) == 1 else None


async def going_final_without_end(db: AsyncSession, esi_id: str) -> bool:
    """The ESI ID has one going-final and one active home, and the going-final
    home's service_end is blank (user, 2026-12-24: flag it)."""
    homes = await _two_homes(db, esi_id)
    return bool(homes) and any(h["status"] == "going_final" and h["service_end"] is None for h in homes)


async def _customer_id_on(db: AsyncSession, esi_id: str, on: date) -> Optional[str]:
    """One going-final + one active home: the home whose service covers the day
    `on` (from service_start, up to but not including service_end; blank =
    still running). None when both or neither cover it."""
    homes = await _two_homes(db, esi_id)
    if not homes:
        return None
    fits = [h["customer_id"] for h in homes
            if (h["service_start"] is None or h["service_start"] <= on)
            and (h["service_end"] is None or on < h["service_end"])]
    return fits[0] if len(fits) == 1 else None


async def account_for_esi(db: AsyncSession, esi_id: str, on: Optional[date] = None) -> Optional[str]:
    """Customer ID of the ESI ID's one active home. With one going-final and
    one active home, the home whose service covers the day `on` (default
    today): everything goes on its own customer ID (user, 2026-12-24). None
    when it has no home, or it can't be told (never guess)."""
    ids = await active_customer_ids(db, esi_id)
    if len(ids) == 1:
        return ids[0]
    if len(ids) > 1:
        return await _customer_id_on(db, esi_id, on or date.today())
    return None


async def account_rows(db: AsyncSession, esi_id: str, account_number: Optional[str]) -> list[dict]:
    r = await db.execute(text(
        f"SELECT {_COLS} FROM account_ledger WHERE esi_id = :esi AND {_acct_clause(account_number)} "
        "ORDER BY entry_date, id"
    ), {"esi": esi_id, "acct": account_number})
    return [dict(m) for m in r.mappings().all()]


async def get_entry(db: AsyncSession, entry_id: int) -> dict:
    r = await db.execute(text(f"SELECT {_COLS} FROM account_ledger WHERE id = :id"), {"id": entry_id})
    m = r.mappings().first()
    if not m:
        raise LedgerError(f"Ledger entry {entry_id} not found")
    return dict(m)


async def _next_entry_no(db: AsyncSession, entry_type: str, on: date) -> str:
    stem = f"{ENTRY_PREFIX[entry_type]}{on:%y%m%d}"
    r = await db.execute(text(
        "SELECT entry_no FROM account_ledger WHERE entry_no LIKE :p ORDER BY entry_no DESC LIMIT 1"
    ), {"p": stem + "%"})
    last = r.scalar()
    n = int(last[len(stem):]) + 1 if last else 1
    return f"{stem}{n:04d}"


async def insert_entry(db: AsyncSession, *, esi_id: str, account_number: Optional[str],
                       entry_type: str, amount, entry_date: date, entered_by: str,
                       status: str = "pending", posted_date: Optional[date] = None,
                       tax_amount=0, reference: Optional[str] = None,
                       description: Optional[str] = None, invoice_id: Optional[int] = None,
                       billed_invoice_id: Optional[int] = None, payment_id: Optional[int] = None,
                       corrects_entry_id: Optional[int] = None, transfer_group: Optional[str] = None,
                       entry_source: str = "system", plan_group: Optional[str] = None,
                       utility_name: Optional[str] = None, market: Optional[str] = None,
                       operating_company: Optional[str] = None) -> dict:
    if entry_type not in ENTRY_PREFIX:
        raise LedgerError(f"Unknown entry type '{entry_type}'")
    if status not in ("pending", "posted"):
        raise LedgerError("A new entry is 'pending' or 'posted'")
    if status == "posted" and posted_date is None:
        posted_date = date.today()
    if not (esi_id or "").strip():
        raise LedgerError("ESI ID is required")
    entry_no = await _next_entry_no(db, entry_type, entry_date)
    r = await db.execute(text("""
        INSERT INTO account_ledger
          (entry_no, account_number, esi_id, entry_type, amount, tax_amount, reference,
           description, entry_date, posted_date, status, invoice_id, billed_invoice_id,
           payment_id, corrects_entry_id, transfer_group, entry_source, entered_by,
           plan_group, utility_name, market, operating_company)
        VALUES
          (:entry_no, :acct, :esi, :etype, :amount, :tax, :ref,
           :descr, :edate, :pdate, :status, :inv, :billed,
           :pay, :corr, :xgroup, :src, :by,
           :pg, :util, :market, :opco)
    """), {
        "entry_no": entry_no, "acct": account_number or None, "esi": esi_id.strip(),
        "etype": entry_type, "amount": money(amount), "tax": money(tax_amount),
        "ref": reference, "descr": description, "edate": entry_date, "pdate": posted_date,
        "status": status, "inv": invoice_id, "billed": billed_invoice_id, "pay": payment_id,
        "corr": corrects_entry_id, "xgroup": transfer_group, "src": entry_source,
        "by": entered_by, "pg": plan_group, "util": utility_name, "market": market,
        "opco": operating_company,
    })
    return {"id": r.lastrowid, "entry_no": entry_no}


# ---------------------------------------------------------------------------
# Adjustments, transfers, corrections
# ---------------------------------------------------------------------------

async def add_adjustment(db: AsyncSession, *, esi_id: str, account_number: Optional[str],
                         amount, entry_date: date, entered_by: str, reference: str,
                         tax_amount=0, description: Optional[str] = None,
                         entry_source: str = "manual", post_now: bool = False,
                         **log) -> dict:
    if not (reference or "").strip():
        raise LedgerError("An adjustment needs a reference (its name)")
    if money(amount) == 0 and money(tax_amount) == 0:
        raise LedgerError("An adjustment of zero does nothing")
    if account_number is None:
        account_number = await account_for_esi(db, esi_id, entry_date)
    return await insert_entry(
        db, esi_id=esi_id, account_number=account_number, entry_type="adjustment",
        amount=amount, tax_amount=tax_amount, entry_date=entry_date, entered_by=entered_by,
        reference=reference.strip(), description=description, entry_source=entry_source,
        status="posted" if post_now else "pending", **log)


_EDITABLE = {"amount", "tax_amount", "reference", "description", "entry_date",
             "plan_group", "utility_name", "market", "operating_company"}


async def edit_pending(db: AsyncSession, entry_id: int, changes: dict, modified_by: str) -> dict:
    e = await get_entry(db, entry_id)
    if e["status"] != "pending":
        raise LedgerError(f"Entry {e['entry_no']} is '{e['status']}'; only pending entries can be edited")
    if e["transfer_group"]:
        raise LedgerError("A transfer is edited by voiding it and entering it again")
    bad = set(changes) - _EDITABLE
    if bad:
        raise LedgerError(f"Cannot edit: {', '.join(sorted(bad))}")
    if not changes:
        return e
    sets, params = [], {"id": entry_id, "by": modified_by, "at": datetime.now()}
    for k, v in changes.items():
        if k in ("amount", "tax_amount"):
            v = money(v)
        sets.append(f"{k} = :{k}")
        params[k] = v
    await db.execute(text(
        f"UPDATE account_ledger SET {', '.join(sets)}, modified_by = :by, modified_at = :at "
        "WHERE id = :id AND status = 'pending'"), params)
    return await get_entry(db, entry_id)


async def _group_ids(db: AsyncSession, e: dict) -> list[int]:
    if not e["transfer_group"]:
        return [e["id"]]
    r = await db.execute(text("SELECT id FROM account_ledger WHERE transfer_group = :g"),
                         {"g": e["transfer_group"]})
    return [x[0] for x in r.fetchall()]


async def post_entry(db: AsyncSession, entry_id: int, posted_by: str,
                     posted_date: Optional[date] = None) -> list[int]:
    """Post a pending entry (both rows of a transfer together)."""
    e = await get_entry(db, entry_id)
    if e["status"] != "pending":
        raise LedgerError(f"Entry {e['entry_no']} is '{e['status']}'; only pending entries can be posted")
    ids = await _group_ids(db, e)
    await db.execute(text(
        "UPDATE account_ledger SET status = 'posted', posted_date = :pd, modified_by = :by, "
        "modified_at = :at WHERE id IN :ids AND status = 'pending'"
    ).bindparams(_expanding("ids")), {"pd": posted_date or date.today(), "by": posted_by,
                                      "at": datetime.now(), "ids": ids})
    return ids


async def void_entry(db: AsyncSession, entry_id: int, voided_by: str) -> list[int]:
    """Void a pending entry (both rows of a transfer together). Posted rows are corrected instead."""
    e = await get_entry(db, entry_id)
    if e["status"] != "pending":
        raise LedgerError(f"Entry {e['entry_no']} is '{e['status']}'; a posted entry is corrected, not voided")
    ids = await _group_ids(db, e)
    await db.execute(text(
        "UPDATE account_ledger SET status = 'void', modified_by = :by, modified_at = :at "
        "WHERE id IN :ids AND status = 'pending'"
    ).bindparams(_expanding("ids")), {"by": voided_by, "at": datetime.now(), "ids": ids})
    return ids


async def correct_entry(db: AsyncSession, entry_id: int, entered_by: str,
                        description: Optional[str] = None, post_now: bool = False) -> dict:
    """Undo a posted row with a new row of the opposite amount. The original stays."""
    e = await get_entry(db, entry_id)
    if e["status"] != "posted":
        raise LedgerError(f"Entry {e['entry_no']} is '{e['status']}'; only posted entries are corrected")
    if e["entry_type"] == "invoice":
        raise LedgerError("An invoice is corrected by cancel/rebill, not here")
    r = await db.execute(text(
        "SELECT entry_no FROM account_ledger WHERE corrects_entry_id = :id AND status <> 'void'"
    ), {"id": entry_id})
    done = r.scalar()
    if done:
        raise LedgerError(f"Entry {e['entry_no']} is already corrected by {done}")
    etype = e["entry_type"] if e["entry_type"] in ("adjustment", "transfer", "rebill") else "adjustment"
    return await insert_entry(
        db, esi_id=e["esi_id"], account_number=e["account_number"], entry_type=etype,
        amount=-money(e["amount"]), tax_amount=-money(e["tax_amount"]),
        entry_date=date.today(), entered_by=entered_by,
        reference=e["reference"] or e["entry_type"],
        description=description or f"Correction of {e['entry_no']}",
        corrects_entry_id=entry_id, entry_source="manual",
        status="posted" if post_now else "pending",
        plan_group=e["plan_group"], utility_name=e["utility_name"], market=e["market"],
        operating_company=e["operating_company"])


async def add_transfer(db: AsyncSession, *, from_esi: str, from_account: Optional[str],
                       to_esi: str, to_account: Optional[str], amount, entry_date: date,
                       entered_by: str, reference: str = "Account Transfer",
                       description: Optional[str] = None, post_now: bool = False) -> dict:
    """Move a balance: the 'from' account goes down by amount, the 'to' account up.
    The two rows add up to zero and are posted or voided together."""
    amt = money(amount)
    if amt <= 0:
        raise LedgerError("Transfer amount must be more than zero")
    if from_account is None:
        from_account = await account_for_esi(db, from_esi, entry_date)
    if to_account is None:
        to_account = await account_for_esi(db, to_esi, entry_date)
    if from_esi == to_esi and (from_account or None) == (to_account or None):
        raise LedgerError("Transfer needs two different accounts")
    status = "posted" if post_now else "pending"
    first = await insert_entry(
        db, esi_id=from_esi, account_number=from_account, entry_type="transfer", amount=-amt,
        entry_date=entry_date, entered_by=entered_by, reference=reference,
        description=description, entry_source="manual", status=status)
    group = first["entry_no"]
    await db.execute(text("UPDATE account_ledger SET transfer_group = :g WHERE id = :id"),
                     {"g": group, "id": first["id"]})
    second = await insert_entry(
        db, esi_id=to_esi, account_number=to_account, entry_type="transfer", amount=amt,
        entry_date=entry_date, entered_by=entered_by, reference=reference,
        description=description, entry_source="manual", status=status, transfer_group=group)
    return {"transfer_group": group, "from_id": first["id"], "to_id": second["id"]}


# ---------------------------------------------------------------------------
# Opening balances
# ---------------------------------------------------------------------------

async def import_opening_balances(db: AsyncSession, rows: list[dict], entered_by: str,
                                  dry_run: bool = True) -> dict:
    """rows: {esi_id, account_number?, amount, as_of_date}. One opening balance
    per account; an account that already has one (not void) is refused."""
    errors, ok = [], []
    seen = set()
    for i, raw in enumerate(rows, start=1):
        esi = str(raw.get("esi_id") or "").strip()
        acct = str(raw.get("account_number") or "").strip() or None
        try:
            if not esi:
                raise LedgerError("ESI ID is blank")
            amt = money(raw.get("amount"))
            d = raw.get("as_of_date")
            if isinstance(d, str):
                d = _parse_day(d)
            elif isinstance(d, datetime):
                d = d.date()
            if not isinstance(d, date):
                raise LedgerError("As-of date is missing or not a date")
            if acct is None:
                acct = await account_for_esi(db, esi, d)
            key = (esi, acct)
            if key in seen:
                raise LedgerError("Same account twice in this file")
            seen.add(key)
            r = await db.execute(text(
                f"SELECT entry_no FROM account_ledger WHERE esi_id = :esi AND {_acct_clause(acct)} "
                "AND entry_type = 'opening_balance' AND status <> 'void' LIMIT 1"
            ), {"esi": esi, "acct": acct})
            if r.scalar():
                raise LedgerError("Account already has an opening balance")
            ok.append({"row": i, "esi_id": esi, "account_number": acct, "amount": amt, "as_of_date": d})
        except (LedgerError, ArithmeticError, ValueError) as ex:
            errors.append({"row": i, "reason": str(ex) or "Amount is not a number"})
    if not dry_run and not errors:
        for o in ok:
            await insert_entry(
                db, esi_id=o["esi_id"], account_number=o["account_number"],
                entry_type="opening_balance", amount=o["amount"], entry_date=o["as_of_date"],
                posted_date=o["as_of_date"], status="posted", entered_by=entered_by,
                reference="Opening balance", entry_source="manual")
    return {
        "rows": len(rows), "valid": len(ok), "errors": errors,
        "total": str(sum((o["amount"] for o in ok), Decimal("0.00"))),
        "written": (not dry_run and not errors),
    }


def _parse_day(s: str) -> Optional[date]:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).date()
        except ValueError:
            pass
    return None


# ---------------------------------------------------------------------------
# Payments → ledger (until the payment module exists)
# ---------------------------------------------------------------------------

async def sync_payments(db: AsyncSession, esi_id: Optional[str] = None) -> dict:
    """Copy payments into the ledger. Safe to run again: each payment gives at
    most one 'payment' row and one 'returned_payment' row.

    POSTED -> payment row. BOUNCED (or is_bounced) -> payment row plus a
    returned_payment row. REVERSED / UNDER_REVIEW are left out and counted, so
    they can be looked at; what they should do is not decided yet."""
    where = "WHERE p.esiid = :esi" if esi_id else ""
    r = await db.execute(text(f"""
        SELECT p.id, p.esiid, p.account_number, p.payment_date, p.received_date, p.amount,
               p.method, p.reference_number, p.source, p.entered_by, p.status,
               p.is_bounced, p.bounced_at, p.bounce_reason,
               (SELECT COUNT(*) FROM account_ledger l
                 WHERE l.payment_id = p.id AND l.entry_type = 'payment') AS has_pay,
               (SELECT COUNT(*) FROM account_ledger l
                 WHERE l.payment_id = p.id AND l.entry_type = 'returned_payment') AS has_ret
        FROM payments p {where}
        ORDER BY p.id
    """), {"esi": esi_id})
    added_pay = added_ret = skipped = 0
    skipped_status: dict = {}
    for p in r.mappings().all():
        status = str(p["status"])
        bounced = bool(p["is_bounced"]) or status == "BOUNCED"
        if status not in ("POSTED", "BOUNCED"):
            skipped += 1
            skipped_status[status] = skipped_status.get(status, 0) + 1
            continue
        if not p["esiid"]:
            skipped += 1
            skipped_status["no ESI ID"] = skipped_status.get("no ESI ID", 0) + 1
            continue
        posted_on = p["received_date"] or p["payment_date"]
        # The payment's own customer ID when it is one of the ESI ID's homes.
        # With two homes (going final + active) a payment naming neither is
        # never guessed: it is copied with no customer ID. Flagging payments
        # with no customer ID is the payment module's job (user, 2026-12-24).
        own = str(p["account_number"] or "").strip()
        homes = await active_customer_ids(db, p["esiid"])
        if len(homes) > 1:
            acct = own if own in homes else None
        else:
            acct = await account_for_esi(db, p["esiid"], posted_on) or (own or None)
        src = "manual" if str(p["source"]) == "MANUAL" else "system"
        if not p["has_pay"]:
            await insert_entry(
                db, esi_id=p["esiid"], account_number=acct, entry_type="payment",
                amount=-money(p["amount"]), entry_date=p["payment_date"] or posted_on,
                posted_date=posted_on, status="posted", payment_id=p["id"],
                reference=f"Payment {p['method']}",
                description=p["reference_number"], entry_source=src,
                entered_by=p["entered_by"] or "system")
            added_pay += 1
        if bounced and not p["has_ret"]:
            when = p["bounced_at"].date() if p["bounced_at"] else date.today()
            await insert_entry(
                db, esi_id=p["esiid"], account_number=acct, entry_type="returned_payment",
                amount=money(p["amount"]), entry_date=when, posted_date=when, status="posted",
                payment_id=p["id"], reference="Returned Payment",
                description=p["bounce_reason"], entry_source="system", entered_by="system")
            added_ret += 1
    return {"payments_added": added_pay, "returned_added": added_ret,
            "left_out": skipped, "left_out_by_status": skipped_status}


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------

async def preview_bill(db: AsyncSession, esi_id: str, account_number: Optional[str],
                       invoice_date: date, current_charges) -> dict:
    rows = await account_rows(db, esi_id, account_number)
    return bill_figures(rows, invoice_date, current_charges)


async def post_invoice_to_ledger(db: AsyncSession, invoice_id: int, posted_by: str) -> dict:
    """Called when an invoice moves draft -> posted. Recomputes the balance block
    from the ledger as it stands now, marks the picked-up rows as billed on this
    invoice, writes the invoice row, and stores the figures on the invoice."""
    r = await db.execute(text("""
        SELECT id, invoice_number, esi_id, account_number, invoice_date, total_amount
        FROM invoices WHERE id = :id
    """), {"id": invoice_id})
    inv = r.mappings().first()
    if not inv:
        raise LedgerError(f"Invoice {invoice_id} not found")
    await sync_payments(db, inv["esi_id"])
    acct = inv["account_number"]
    rows = await account_rows(db, inv["esi_id"], acct)
    if any(x["invoice_id"] == invoice_id for x in rows):
        raise LedgerError(f"Invoice {inv['invoice_number']} is already in the ledger")
    fig = bill_figures(rows, inv["invoice_date"], inv["total_amount"])
    if fig["picked_ids"]:
        await db.execute(text(
            "UPDATE account_ledger SET billed_invoice_id = :inv WHERE id IN :ids "
            "AND billed_invoice_id IS NULL"
        ).bindparams(_expanding("ids")), {"inv": invoice_id, "ids": fig["picked_ids"]})
    await insert_entry(
        db, esi_id=inv["esi_id"], account_number=acct, entry_type="invoice",
        amount=fig["current_charges"], entry_date=inv["invoice_date"],
        posted_date=inv["invoice_date"], status="posted", invoice_id=invoice_id,
        billed_invoice_id=invoice_id, reference=inv["invoice_number"],
        description="Current charges", entry_source="system", entered_by=posted_by)
    await db.execute(text("""
        UPDATE invoices SET previous_balance = :prev, payments_total = :pay,
               adjustments_total = :adj, amount_due = :due
        WHERE id = :id
    """), {"prev": fig["previous_balance"], "pay": fig["payments_total"],
           "adj": fig["adjustments_total"], "due": fig["amount_due"], "id": invoice_id})
    return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in fig.items()}



async def unpost_invoice_from_ledger(db: AsyncSession, invoice_id: int) -> dict:
    """Unposting takes the bill back out of the account as if it had never
    been posted: its charge row is deleted, and the payments / adjustments /
    earlier balance it picked up go back to waiting for the next bill. The
    caller logs what was removed. Refused while a later bill on the same
    account is in the ledger, since that bill's previous balance counts
    this one -- unpost the later bill first."""
    r = await db.execute(text("""
        SELECT id, invoice_number, esi_id, account_number FROM invoices WHERE id = :id
    """), {"id": invoice_id})
    inv = r.mappings().first()
    if not inv:
        raise LedgerError(f"Invoice {invoice_id} not found")
    rows = await account_rows(db, inv["esi_id"], inv["account_number"])
    own = [x for x in rows if x["invoice_id"] == invoice_id and x["entry_type"] == "invoice"]
    if not own:
        return {"removed_entry": None, "released_entry_ids": []}
    own = own[0]
    later = [x for x in rows if x["entry_type"] == "invoice" and x["id"] > own["id"]
             and x["invoice_id"] != invoice_id]
    if later:
        raise LedgerError(
            f"Bill {inv['invoice_number']} can't be unposted: a later bill on this account "
            f"({later[0]['reference']}) already carries its balance. Unpost that one first.")
    released = [x["id"] for x in rows
                if x["billed_invoice_id"] == invoice_id and x["id"] != own["id"]]
    if released:
        await db.execute(text(
            "UPDATE account_ledger SET billed_invoice_id = NULL WHERE id IN :ids"
        ).bindparams(_expanding("ids")), {"ids": released})
    await db.execute(text("DELETE FROM account_ledger WHERE id = :id"), {"id": own["id"]})
    # Payments, adjustments and late fees keep their own posting (user,
    # 2026-12-22): unposting a bill leaves them posted -- the ones it picked up
    # go back to waiting for the next bill, and a late fee charged for this
    # bill stays. If one is wrong, a person unposts and fixes it on its own.
    await db.execute(text("""
        UPDATE invoices SET previous_balance = NULL, payments_total = NULL,
               adjustments_total = NULL, amount_due = NULL
        WHERE id = :id
    """), {"id": invoice_id})
    return {"removed_entry": {"id": own["id"], "entry_no": own["entry_no"],
                              "amount": str(own["amount"]),
                              "posted_date": str(own["posted_date"])},
            "released_entry_ids": released}

def _expanding(name: str):
    from sqlalchemy import bindparam
    return bindparam(name, expanding=True)
