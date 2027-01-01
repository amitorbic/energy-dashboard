"""
Payments waiting to be posted, and everything that takes a payment on or off an account.

A new payment waits in payments_waiting until a person posts it to a customer ID.
Posting writes the payment, its ledger row, the lower collections balance and the
history in one save. A payment belongs to the customer ID, never to the ESI ID: an
ESI ID can have several homes, a customer ID has one. An ESI ID on its own only
suggests a customer ID; a person approves it.
"""

import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Optional

from dateutil import parser as dparser
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger
from controllers.payment import (_plain, add_history, ledger_row, locked_posted_payment, mark_bounced, payment_values,
                                 post_payment, put_back_on_account)
from models.collections import CollectionsTimeline, EventType
from models.payment import AppliedTo, Payment, PaymentSource, PaymentStatus

METHODS = ("ACH", "CC", "CHECK", "WIRE", "OTHER")
MAX_AMOUNT = Decimal("99999999.99")          # what payments.amount can hold
DUE_SOON_DAYS = 3
_NOT_LIVE = ("cancelled", "rejected")
_EDITABLE = {"customer_id", "esi_id", "customer_name", "amount", "payment_date", "received_date",
             "method", "reference_number", "notes"}
_KEPT = ("customer_id", "esi_id", "customer_name", "amount", "payment_date", "received_date", "method",
         "reference_number", "applied_to", "applied_to_etf", "notes", "raw_amount", "raw_date", "source",
         "import_id", "file_row", "not_duplicate_by", "not_duplicate_note", "entered_by")


class PaymentRefused(ValueError):
    """The change is not allowed; the text is shown to the person."""


# ---------------------------------------------------------------------------
# Reading what a file or a person gave
# ---------------------------------------------------------------------------

def clean(v) -> Optional[str]:
    s = str(v).strip() if v is not None else ""
    return None if s.lower() in ("", "nan", "none", "null", "nat") else s


def _clean_id(v) -> Optional[str]:
    s = clean(v)
    return re.sub(r"^(\d+)\.0+$", r"\1", s) if s else None


def read_amount(v) -> Optional[Decimal]:
    """Dollars and cents, or None when it is not a number the payments table can hold."""
    s = clean(v)
    if not s:
        return None
    try:
        d = Decimal(re.sub(r"[$,\s]", "", s)).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return d if d.is_finite() and abs(d) <= MAX_AMOUNT else None


def read_date(v) -> Optional[date]:
    """The date, or None when it cannot be read for certain. A missing day, month
    or year is never filled in with today's."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = clean(v)
    if not s:
        return None
    try:
        a = dparser.parse(s, default=datetime(2000, 1, 1)).date()
        b = dparser.parse(s, default=datetime(2001, 2, 2)).date()
    except (ValueError, OverflowError, TypeError):
        return None
    return a if a == b and 2000 <= a.year <= date.today().year + 1 else None


async def add_waiting(db: AsyncSession, entered_by: str, *, source: str, amount, payment_date,
                      customer_id=None, esi_id=None, customer_name=None, received_date=None,
                      method=None, reference_number=None, applied_to: str = "USAGE", applied_to_etf=0,
                      notes=None, import_id: Optional[int] = None, file_row: Optional[int] = None) -> int:
    """Put a payment on the waiting list exactly as given. Nothing is skipped: what
    cannot be read is kept as text and stops it from posting. Does not commit."""
    amt, day = read_amount(amount), read_date(payment_date)
    m = (clean(method) or "ACH").upper()
    v = {
        "customer_id": (_clean_id(customer_id) or "")[:50] or None,
        "esi_id": (_clean_id(esi_id) or "")[:50] or None,
        "customer_name": (clean(customer_name) or "")[:255] or None,
        "amount": amt, "payment_date": day, "received_date": received_date or date.today(),
        "method": m if m in METHODS else "OTHER",
        "reference_number": (_clean_id(reference_number) or "")[:100] or None,
        "applied_to": applied_to, "applied_to_etf": applied_to_etf or 0, "notes": clean(notes),
        "raw_amount": None if amt is not None else (clean(amount) or "")[:100] or None,
        "raw_date": None if day else (clean(payment_date) or "")[:100] or None,
        "source": source, "import_id": import_id, "file_row": file_row,
        "not_duplicate_by": None, "not_duplicate_note": None, "entered_by": entered_by[:100],
    }
    wid = await _insert(db, v)
    await add_history(db, "added", entered_by, waiting_id=wid, after=v)
    return wid


async def _insert(db: AsyncSession, v: dict) -> int:
    r = await db.execute(text(
        f"INSERT INTO payments_waiting ({', '.join(_KEPT)}) VALUES ({', '.join(':' + k for k in _KEPT)})"), v)
    return r.lastrowid


# ---------------------------------------------------------------------------
# What stops a payment from posting, and which customer ID it may belong to
# ---------------------------------------------------------------------------

async def _rows(db: AsyncSession, sql: str, lists: dict, **params) -> list[dict]:
    """sql with IN lists; an empty list matches nothing."""
    q = text(sql).bindparams(*[bindparam(k, expanding=True) for k in lists])
    r = await db.execute(q, {**{k: list(v) for k, v in lists.items()}, **params})
    return [dict(x) for x in r.mappings().all()]


def _home(h: dict) -> dict:
    person = " ".join(x for x in (h["cust_first_name"], h["cust_last_name"]) if x)
    return {"customer_id": h["customer_id"], "esi_id": h["esi_id"], "name": h["company_name"] or person or None,
            "status": h["status"], "service_start": h["service_start"], "service_end": h["service_end"]}


def suggest(homes: list[dict]) -> tuple[Optional[str], list[dict]]:
    """(customer ID to fill in, or None; the homes to show) for one ESI ID.
    Serving now wins; two of those (one going final, one active) are a person's
    choice. With none serving, the home that closed last."""
    live = [h for h in homes if h["status"] in ("active", "going_final")]
    if not live:
        closed = [h for h in homes if h["status"] == "closed"]
        waiting = [h for h in homes if h["status"] in ("pending", "submitted")]
        if closed:
            closed.sort(key=lambda h: (h["service_end"] or date.min, h["row_id"]), reverse=True)
            live = closed[:1]
            # A new customer not serving yet may have paid too.
            if waiting:
                live += waiting
        else:
            live = waiting
    ids = {h["customer_id"] for h in live}
    return (ids.pop() if len(ids) == 1 else None), live


def _same_customer(a_cust, a_esi, b_cust, b_esi) -> bool:
    if a_cust and b_cust:
        return a_cust == b_cust
    return bool(a_esi and a_esi == b_esi)


async def check(db: AsyncSession, rows: list[dict], lock: bool = False) -> list[dict]:
    """Add to each waiting row: its home, the suggested customer ID, what stops it
    (flags), the due date of the customer's newest bill and, for a master account,
    the shares of its meters (split). lock=True while posting."""
    from controllers import payments_split          # it uses this file

    if not rows:
        return []
    homes = await _rows(db, """
        SELECT id AS row_id, customer_id, esi_id, status, service_start, service_end, company_name,
               cust_first_name, cust_last_name
        FROM enrollment_masterroll
        WHERE customer_id IS NOT NULL AND customer_id <> '' AND (customer_id IN :c OR esi_id IN :e)
        ORDER BY id""", {"c": {r["customer_id"] for r in rows if r["customer_id"]},
                         "e": {r["esi_id"] for r in rows if r["esi_id"]}})
    by_cust: dict[str, list] = {}
    by_esi: dict[str, list] = {}
    for h in homes:
        by_cust.setdefault(h["customer_id"], []).append(h)
        if h["status"] not in _NOT_LIVE:
            by_esi.setdefault(h["esi_id"], []).append(h)

    out = []
    for r in rows:
        w = dict(r)
        fill, choices = suggest(by_esi.get(r["esi_id"], []))
        w["choices"] = [_home(h) for h in choices]
        w["suggested_customer_id"] = fill if not r["customer_id"] else None
        cust = r["customer_id"] or w["suggested_customer_id"]
        w["check_customer"] = cust
        flags = []
        w["home"] = None
        if not cust:
            if not r["esi_id"]:
                flags.append("No customer ID and no ESI ID")
            elif choices:
                flags.append("This ESI ID has more than one customer: choose which one paid")
            else:
                flags.append("No customer ID, and no home found for this ESI ID")
        else:
            mine = by_cust.get(cust, [])
            mine = [h for h in mine if h["status"] not in _NOT_LIVE] or mine
            if not mine:
                flags.append("Customer ID not found")
            elif len({h["esi_id"] for h in mine}) > 1:
                flags.append("Customer ID is on more than one ESI ID")
            else:
                w["home"] = _home(mine[-1])
                if r["esi_id"] and mine[-1]["esi_id"] != r["esi_id"]:
                    flags.append("Customer ID does not belong to the ESI ID given")
        if r["amount"] is None:
            flags.append(f"Amount could not be read: {r['raw_amount']}" if r["raw_amount"] else "Amount is missing")
        elif r["amount"] <= 0:
            flags.append("Amount must be more than zero")
        if r["payment_date"] is None:
            flags.append(f"Payment date could not be read: {r['raw_date']}" if r["raw_date"]
                         else "Payment date is missing")
        w["flags"] = flags
        w["duplicate_of"] = w["split"] = None
        out.append(w)

    await _mark_duplicates(db, out)
    await _due_dates(db, out)
    await payments_split.add_plans(db, out, lock)
    for w in out:
        w["ready"] = not w["flags"] and not (w["split"] and w["split"]["reason"])
    return out


async def _mark_duplicates(db: AsyncSession, rows: list[dict]) -> None:
    """Same customer and amount, and the same reference or the same date, as a
    payment already posted or an earlier one still waiting. A matching reference
    alone is not a duplicate: one bank payment can cover several customers."""
    todo = [w for w in rows if not w["not_duplicate_by"] and w["amount"] is not None and w["amount"] > 0]
    if not todo:
        return
    amounts = {w["amount"] for w in todo}
    who = {"c": {w["check_customer"] for w in todo if w["check_customer"]},
           "e": {w["esi_id"] for w in todo if w["esi_id"]}
           | {w["home"]["esi_id"] for w in todo if w["home"]}}
    posted = await _rows(db, """
        SELECT id, account_number AS customer_id, esiid AS esi_id, amount, payment_date, reference_number
        FROM payments WHERE status NOT IN ('BOUNCED', 'REVERSED') AND amount IN :a
          AND (account_number IN :c OR esiid IN :e)""", {"a": amounts, **who})
    # A payment shared across the meters of a master is in `payments` only as its shares.
    posted += await _rows(db, """
        SELECT w.payment_id AS id, w.customer_id, w.esi_id, w.amount, w.payment_date, w.reference_number
        FROM payments_waiting w JOIN payments p ON p.id = w.payment_id
        WHERE w.status = 'posted' AND w.amount IN :a AND (w.customer_id IN :c OR w.esi_id IN :e)
          AND p.status NOT IN ('BOUNCED', 'REVERSED')
          AND w.id IN (SELECT waiting_id FROM payment_split_parts)""", {"a": amounts, **who})
    waiting = await _rows(db, """
        SELECT id, customer_id, esi_id, amount, payment_date, reference_number
        FROM payments_waiting WHERE status = 'waiting' AND amount IN :a
          AND (customer_id IN :c OR esi_id IN :e)""", {"a": amounts, **who})

    by_amount: dict = {}
    for kind, group in (("posted", posted), ("waiting", waiting)):
        for x in group:
            by_amount.setdefault(x["amount"], []).append((kind, x))
    for w in todo:
        esi = w["esi_id"] or (w["home"] or {}).get("esi_id")
        for kind, x in by_amount.get(w["amount"], []):
            if kind == "waiting" and x["id"] >= w["id"]:
                continue
            if not _same_customer(w["check_customer"], esi, x["customer_id"] or None, x["esi_id"]):
                continue
            same_ref = bool(w["reference_number"]) and w["reference_number"] == x["reference_number"]
            if same_ref or (w["payment_date"] and w["payment_date"] == x["payment_date"]):
                w["duplicate_of"] = {"where": kind, "id": x["id"], "payment_date": x["payment_date"]}
                w["flags"].append("Looks like a duplicate of a payment already posted" if kind == "posted"
                                  else "Looks like a duplicate of another waiting payment")
                break


async def person_only(db: AsyncSession, rows: list[dict], today: Optional[date] = None) -> dict[int, str]:
    """{waiting id: why the daily run leaves it, though a person may post it}. Only
    a customer ID that came with the payment or was saved by a person is posted
    without one (user, 2026-12-26)."""
    today = today or date.today()
    taken_off = {x["w"] for x in await _rows(
        db, "SELECT DISTINCT waiting_id AS w FROM payments_history WHERE action = 'unposted' AND waiting_id IN :i",
        {"i": [r["id"] for r in rows]})}
    out = {}
    for r in rows:
        if r["id"] in taken_off:
            out[r["id"]] = "It was unposted before"
        elif not r["customer_id"]:
            out[r["id"]] = "The customer ID is only suggested"
        elif r["payment_date"] and r["payment_date"] > today:
            out[r["id"]] = "The payment date is in the future"
    return out


async def _due_dates(db: AsyncSession, rows: list[dict]) -> None:
    ids = {w["check_customer"] for w in rows if w["check_customer"]}
    due: dict = {}
    if ids:
        for x in await _rows(db, "SELECT account_number AS c, due_date AS d FROM collections_accounts"
                                 " WHERE account_number IN :c AND due_date IS NOT NULL ORDER BY id", {"c": ids}):
            due[x["c"]] = x["d"]
        for x in await _rows(db, "SELECT account_number AS c, due_date AS d FROM invoices"
                                 " WHERE account_number IN :c AND status IN ('posted', 'sent') AND due_date IS NOT NULL"
                                 " ORDER BY invoice_date, id", {"c": ids}):
            due[x["c"]] = x["d"]
    today = date.today()
    for w in rows:
        d = due.get(w["check_customer"])
        w["due_date"] = d
        w["due"] = None if not d else "past" if d < today else "soon" if d <= today + timedelta(DUE_SOON_DAYS) else None


async def list_waiting(db: AsyncSession, show: str = "all", search: Optional[str] = None,
                       offset: int = 0, limit: int = 100) -> dict:
    """Customers whose due date is nearest or already past come first."""
    if show == "removed":
        rows = await _rows(db, "SELECT * FROM payments_waiting WHERE status = 'removed' ORDER BY updated_at DESC", {})
        checked = [{**r, "flags": [], "choices": [], "home": None, "suggested_customer_id": None, "ready": False,
                    "duplicate_of": None, "split": None, "due_date": None, "due": None} for r in rows]
        counts = {}
    else:
        rows = await _rows(db, "SELECT * FROM payments_waiting WHERE status = 'waiting' ORDER BY id", {})
        checked = await check(db, rows)
        checked.sort(key=lambda w: (w["due_date"] or date.max, w["id"]))
        ready = [w for w in checked if w["ready"]]
        counts = {"waiting": len(checked), "ready": len(ready), "needs_check": len(checked) - len(ready),
                  "amount": float(sum((w["amount"] or 0) for w in checked))}
        if show == "ready":
            checked = ready
        elif show == "check":
            checked = [w for w in checked if not w["ready"]]
    s = (search or "").strip().lower()
    if s:
        checked = [w for w in checked if any(s in str(v).lower() for v in (
            w["customer_id"], w["suggested_customer_id"], w["esi_id"], w["customer_name"],
            (w["home"] or {}).get("name"), w["reference_number"]) if v)]
    page = checked[offset:offset + limit]
    alone = {} if show == "removed" else await person_only(db, page)
    for w in page:
        w["person_only"] = alone.get(w["id"])
        w.pop("check_customer", None)
    return {"counts": counts, "total": len(checked), "results": page}


# ---------------------------------------------------------------------------
# Changes while it waits
# ---------------------------------------------------------------------------

async def _lock_waiting(db: AsyncSession, waiting_id: int) -> dict:
    r = await db.execute(text("SELECT * FROM payments_waiting WHERE id = :i FOR UPDATE"), {"i": waiting_id})
    row = r.mappings().first()
    if not row:
        raise PaymentRefused(f"Waiting payment {waiting_id} not found")
    if row["status"] != "waiting":
        raise PaymentRefused(f"This payment is already {row['status']}")
    return dict(row)


async def _set(db: AsyncSession, waiting_id: int, values: dict) -> None:
    await db.execute(text(f"UPDATE payments_waiting SET {', '.join(f'{k} = :{k}' for k in values)} WHERE id = :id"),
                     {**values, "id": waiting_id})


async def edit_waiting(db: AsyncSession, waiting_id: int, changes: dict, actor: str,
                       reason: Optional[str] = None) -> None:
    w = await _lock_waiting(db, waiting_id)
    new = {k: v for k, v in changes.items() if k in _EDITABLE}
    for k in ("customer_id", "esi_id", "reference_number"):
        if k in new:
            new[k] = _clean_id(new[k])
    for k in ("customer_name", "notes"):
        if k in new:
            new[k] = clean(new[k])
    new = {k: v for k, v in new.items() if v != w[k]}
    if not new:
        await db.rollback()
        return
    for k in ("amount", "payment_date", "received_date", "method"):
        if k in new and new[k] is None:
            raise PaymentRefused(f"{k.replace('_', ' ').capitalize()} cannot be blank")
    if "amount" in new:
        new["raw_amount"] = None
        if w["applied_to"] == "BOTH" and new["amount"] < w["applied_to_etf"]:
            raise PaymentRefused("The amount is less than the part set for the ETF")
    if "payment_date" in new:
        new["raw_date"] = None
    # "Not a duplicate" was said about the old values.
    if w["not_duplicate_by"] and {"customer_id", "esi_id", "amount", "payment_date", "reference_number"} & set(new):
        new.update(not_duplicate_by=None, not_duplicate_note=None)
    await _set(db, waiting_id, new)
    await add_history(db, "edited", actor, waiting_id=waiting_id, reason=reason,
                      before={k: w[k] for k in new}, after=new)
    await db.commit()


async def not_duplicate(db: AsyncSession, waiting_id: int, note: str, actor: str) -> None:
    await _lock_waiting(db, waiting_id)
    await _set(db, waiting_id, {"not_duplicate_by": actor[:100], "not_duplicate_note": note[:500]})
    await add_history(db, "not a duplicate", actor, waiting_id=waiting_id, reason=note)
    await db.commit()


async def remove(db: AsyncSession, waiting_id: int, reason: str, actor: str) -> None:
    w = await _lock_waiting(db, waiting_id)
    await _set(db, waiting_id, {"status": "removed"})
    await add_history(db, "removed", actor, waiting_id=waiting_id, reason=reason, before={k: w[k] for k in _KEPT})
    await db.commit()


# ---------------------------------------------------------------------------
# Post
# ---------------------------------------------------------------------------

async def _put_on_account(db: AsyncSession, w: dict, m: dict, actor: str, before: dict) -> int:
    """w's payment, or its share m["share"], on the customer ID m["customer_id"]. Does not commit."""
    p = await post_payment(
        db=db, esiid=m["esi_id"], account_number=m["customer_id"], customer_name=m["name"] or w["customer_name"],
        amount=float(m["share"]), payment_date=w["payment_date"], received_date=w["received_date"], method=w["method"],
        source=PaymentSource(w["source"]), entered_by=actor[:100], applied_to=AppliedTo(w["applied_to"]),
        applied_to_etf=float(w["applied_to_etf"] or 0), reference_number=w["reference_number"],
        import_id=w["import_id"], notes=w["notes"])
    # Same row the ledger's own payment sync would write, but under the approved
    # customer ID (the sync guesses it from the ESI ID).
    entry = await ledger.insert_entry(
        db, esi_id=m["esi_id"], account_number=m["customer_id"], entry_type="payment", amount=-ledger.money(m["share"]),
        entry_date=w["payment_date"], posted_date=w["received_date"], status="posted", payment_id=p.id,
        reference=f"Payment {w['method']}", description=w["reference_number"],
        entry_source="manual" if w["source"] == "MANUAL" else "system", entered_by=actor[:100])
    await add_history(db, "posted", actor, waiting_id=w["id"], payment_id=p.id, ledger_entry_id=entry["id"],
                      before=before, after=payment_values(p))
    return p.id


async def post_one(db: AsyncSession, waiting_id: int, customer_id: Optional[str], actor: str,
                   daily: bool = False, shares: Optional[list[dict]] = None, admin: bool = False) -> int:
    """Post to the customer ID the person approved, or across the meters of a master
    account. All in one save, or nothing. daily=True is the scheduled run: what needs
    a person is refused. shares: what a person approved for each meter."""
    from controllers import payments_split as split

    w = await _lock_waiting(db, waiting_id)
    if daily and (why := (await person_only(db, [w])).get(waiting_id)):
        raise PaymentRefused(why)
    before = {k: w[k] for k in _KEPT}
    cust = _clean_id(customer_id)
    if not cust:
        raise PaymentRefused("No customer ID approved")
    if w["customer_id"] and w["customer_id"] != cust:
        raise PaymentRefused("The customer ID was changed since this list was loaded; refresh and check it")
    [c] = await check(db, [{**w, "customer_id": cust}], lock=True)
    if c["flags"]:
        raise PaymentRefused("; ".join(c["flags"]))
    if c["split"]:
        parts = split.approved(w, c["split"], shares, admin)
        await split.move_credits(db, waiting_id, c["split"], actor)
    elif shares is not None:
        raise PaymentRefused("This customer is not a master account any more; refresh and check it")
    else:
        parts = [{**c["home"], "share": w["amount"]}]

    ids = [await _put_on_account(db, w, m, actor, before) for m in parts]
    if len(parts) > 1 or (c["split"] and c["split"]["credits"]):
        for pid, m in zip(ids, parts):
            await split.keep_part(db, waiting_id, pid, m)
    await _set(db, waiting_id, {"status": "posted", "customer_id": cust, "payment_id": ids[0]})
    await db.commit()
    return ids[0]


async def post_many(db: AsyncSession, items: list[dict], actor: str, daily: bool = False,
                    admin: bool = False) -> dict:
    """Each payment is its own save: one that is refused does not stop the rest."""
    posted, skipped = [], []
    for it in items:
        for attempt in range(3):
            try:
                posted.append({"id": it["id"], "payment_id":
                               await post_one(db, it["id"], it.get("customer_id"), actor, daily,
                                              it.get("shares"), admin)})
            except (PaymentRefused, ledger.LedgerError) as e:
                await db.rollback()
                skipped.append({"id": it["id"], "reason": str(e)})
            except IntegrityError:          # someone else took the same ledger entry number
                await db.rollback()
                if attempt < 2:
                    continue
                skipped.append({"id": it["id"], "reason": "Could not be saved just now; try again"})
            break
    return {"posted": posted, "skipped": skipped}


# ---------------------------------------------------------------------------
# Unpost and reverse
# ---------------------------------------------------------------------------

async def _bill_no(db: AsyncSession, invoice_id: int) -> str:
    return (await db.execute(text("SELECT invoice_number FROM invoices WHERE id = :i"),
                             {"i": invoice_id})).scalar() or str(invoice_id)


def _note(account, actor: str, subject: str, reason: str, payment) -> CollectionsTimeline:
    return CollectionsTimeline(
        account_id=account.id, actor_type="HUMAN", actor_name=actor[:100], event_type=EventType.NOTE_ADDED,
        subject=subject, body=f"Reason: {reason}. Balance is now ${account.total_due:,.2f}.",
        event_metadata={"payment_id": payment.id, "amount": float(payment.amount)})


async def _whole(db: AsyncSession, payment_id: int, what: str) -> tuple[Optional[dict], list[tuple], list[dict]]:
    """(the split it belongs to or None; every payment with its ledger row; the credits moved with it), all locked."""
    from controllers import payments_split as split

    g = await split.group(db, payment_id)
    pays = []
    for i in g["payment_ids"] if g else [payment_id]:
        p = await locked_posted_payment(db, i, what)
        pays.append((p, await ledger_row(db, i)))
    return g, pays, await split.credit_rows(db, g) if g else []


async def unpost(db: AsyncSession, payment_id: int, reason: str, actor: str) -> int:
    """Take a posted payment off the account and back to the waiting list. One
    shared across a master's meters comes off all of them."""
    from controllers import payments_split as split

    g, pays, credits = await _whole(db, payment_id, "unposted")
    billed = next((e["billed_invoice_id"] for e in [*(e for _, e in pays), *credits] if e and e["billed_invoice_id"]), None)
    if billed:
        raise PaymentRefused(f"{'Part of this' if g else 'This'} payment is already on posted bill "
                             f"{await _bill_no(db, billed)}. "
                             "Reverse it instead: a correcting entry goes on the next bill")
    if g:
        wid = g["waiting_id"]
        await _set(db, wid, {"status": "waiting", "payment_id": None})
    else:
        r = await db.execute(text("SELECT id FROM payments_waiting WHERE payment_id = :p FOR UPDATE"), {"p": payment_id})
        wid = r.scalar()
        if wid:
            await _set(db, wid, {"status": "waiting", "payment_id": None})
        else:                               # posted before the waiting list existed
            p = pays[0][0]
            wid = await _insert(db, {
                **dict.fromkeys(_KEPT), "customer_id": p.account_number or None, "esi_id": p.esiid or None,
                "customer_name": p.customer_name, "amount": p.amount, "payment_date": p.payment_date,
                "received_date": p.received_date, "method": _plain(p.method), "reference_number": p.reference_number,
                "applied_to": _plain(p.applied_to), "source": _plain(p.source), "import_id": p.import_id,
                "applied_to_etf": p.applied_to_etf if _plain(p.applied_to) == "BOTH" else 0,
                "notes": p.notes, "entered_by": p.entered_by})
    for p, entry in pays:
        before = payment_values(p)
        account = await put_back_on_account(db, p, taken_back=True)
        if account:
            db.add(_note(account, actor, f"Payment unposted — ${p.amount:,.2f}", reason, p))
        if entry:
            await db.execute(text("DELETE FROM account_ledger WHERE id = :i"), {"i": entry["id"]})
        await add_history(db, "unposted", actor, waiting_id=wid, payment_id=p.id,
                          ledger_entry_id=entry["id"] if entry else None, reason=reason,
                          before={"payment": before, "ledger": entry}, after={"status": "waiting"})
        await db.flush()
        await db.execute(text("DELETE FROM payments WHERE id = :p"), {"p": p.id})
        db.expunge(p)
    if g:
        await split.remove_credits(db, credits, reason, actor)
        await split.forget(db, wid)
    await db.commit()
    return wid


async def reverse(db: AsyncSession, payment_id: int, reason: str, actor: str) -> str:
    """A payment entered by mistake that a posted bill already shows: the bill is
    not touched, a correcting entry goes on the next one. One shared across a
    master's meters is corrected on all of them. Returns the correcting entries."""
    from controllers import payments_split as split

    g, pays, credits = await _whole(db, payment_id, "reversed")
    if not any(e and e["billed_invoice_id"] for e in [*(e for _, e in pays), *credits]):
        raise PaymentRefused("This payment is not on a posted bill yet. Unpost it instead")
    made = []
    for p, entry in pays:
        before = payment_values(p)
        # The description prints on the bill; the reason stays in the history.
        fix = await ledger.correct_entry(db, entry["id"], entered_by=actor[:100], description="Payment reversed",
                                         post_now=True)
        p.status = PaymentStatus.REVERSED
        account = await put_back_on_account(db, p, taken_back=True)
        if account:
            db.add(_note(account, actor, f"Payment reversed — ${p.amount:,.2f}", reason, p))
        await add_history(db, "reversed", actor, payment_id=p.id, ledger_entry_id=fix["id"], reason=reason,
                          before=before, after=payment_values(p))
        made.append(fix["entry_no"])
    made += await split.correct_credits(db, credits, reason, actor)
    await db.commit()
    return ", ".join(made)


async def bounce(db: AsyncSession, payment_id: int, reason: str, actor: str, notes: Optional[str] = None) -> Payment:
    """The bank returned it: owed again on every account it was posted to."""
    from controllers import payments_split as split

    _, pays, credits = await _whole(db, payment_id, "bounced")
    for p, _ in pays:
        await mark_bounced(db, p.id, reason, actor, notes, commit=False)
    await split.correct_credits(db, credits, reason, actor)
    await db.commit()
    payment = next(p for p, _ in pays if p.id == payment_id)
    await db.refresh(payment)
    return payment


async def history(db: AsyncSession, *, waiting_id: Optional[int] = None,
                  payment_id: Optional[int] = None) -> list[dict]:
    """Everything that happened to one payment, also under an earlier payment number."""
    if waiting_id is None:
        waiting_id = (await db.execute(text(
            "SELECT waiting_id FROM payments_history WHERE payment_id = :p AND waiting_id IS NOT NULL"
            " ORDER BY id LIMIT 1"), {"p": payment_id})).scalar()
    r = await db.execute(text("""
        SELECT * FROM payments_history
        WHERE waiting_id = :w OR payment_id = :p
           OR payment_id IN (SELECT payment_id FROM payments_history WHERE waiting_id = :w AND payment_id IS NOT NULL)
        ORDER BY id"""), {"w": waiting_id, "p": payment_id})
    return [dict(x) for x in r.mappings().all()]
