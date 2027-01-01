"""
Adjustments, transfers, late fee waivers and charge differences from cancel/rebill.

Every one is an account_ledger row, made with the ledger's own functions. This file
adds who may be adjusted, where it came from, the history and the collections
balance. Staff enter (pending); an admin posts. Nothing here posts on its own.

The ledger description is printed on the customer's bill, so a person's reason is
kept in the history only.
"""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import bindparam, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger, cancel_rebill
from controllers.payment import (_calc_delinquency_score, _customer_account, _score_to_tier, _word, add_history,
                                 reopen_account)
from controllers.payments_waiting import _NOT_LIVE, PaymentRefused, _bill_no, _clean_id, _home, _rows, read_amount
from models.collections import CollectionsAccount, CollectionsTimeline, CollectionStage, EventType

DIRECTIONS = ("charge", "credit", "either")
SUMMARY_GROUPS = ("Credit card", "Disconnect/Reconnect", "Miscellaneous")
RETURNED_FEE = "RETURNED_PAYMENT"
WAIVER, FROM_REBILL = "Late Fee Credit", "Cancel/Rebill"
REBILL_BY = "system (cancel/rebill)"
ZERO = Decimal("0.00")


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

async def list_types(db: AsyncSession) -> list[dict]:
    r = await db.execute(text("SELECT id, name, direction, usual_amount, active, summary_group, fee_for FROM adjustment_types"
                              " ORDER BY active DESC, name"))
    return [dict(x) for x in r.mappings().all()]


def _type_values(name, direction, usual_amount, summary_group) -> dict:
    name = " ".join((name or "").split())
    if not name or len(name) > 100:
        raise PaymentRefused("A type needs a name of up to 100 characters")
    if direction not in DIRECTIONS:
        raise PaymentRefused("A type is a charge, a credit or either")
    usual = None
    if usual_amount not in (None, ""):
        usual = _positive(usual_amount, "The usual amount")
    if summary_group not in SUMMARY_GROUPS:
        raise PaymentRefused("Choose a group for the audit summary")
    return {"name": name, "direction": direction, "usual_amount": usual, "grp": summary_group}


async def save_type(db: AsyncSession, actor: str, *, type_id: Optional[int] = None, name, direction,
                    usual_amount=None, active: bool = True, summary_group: str = SUMMARY_GROUPS[-1],
                    returned_fee: bool = False) -> int:
    """Add a type, or change one. Entries already made keep the name they had.
    returned_fee: the agent suggests this type after a payment is returned; one type at a time."""
    v = {**_type_values(name, direction, usual_amount, summary_group), "active": bool(active), "by": actor[:100]}
    if returned_fee and (direction != "charge" or not active):
        raise PaymentRefused("The returned payment fee has to be a charge that is in use")
    try:
        if type_id is None:
            type_id = (await db.execute(text(
                "INSERT INTO adjustment_types (name, direction, usual_amount, active, summary_group, created_by)"
                " VALUES (:name, :direction, :usual_amount, :active, :grp, :by)"), v)).lastrowid
        else:
            await _type(db, type_id)
            await db.execute(text(
                "UPDATE adjustment_types SET name = :name, direction = :direction, usual_amount = :usual_amount,"
                " active = :active, summary_group = :grp, updated_by = :by WHERE id = :id"), {**v, "id": type_id})
        await db.execute(text("UPDATE adjustment_types SET fee_for = NULL, fee_since = NULL WHERE fee_for = :f"
                              " AND (id <> :id) = :on"), {"f": RETURNED_FEE, "id": type_id, "on": returned_fee})
        if returned_fee:
            await db.execute(text("UPDATE adjustment_types SET fee_since = COALESCE(fee_since, UTC_TIMESTAMP()),"
                                  " fee_for = :f WHERE id = :id"), {"f": RETURNED_FEE, "id": type_id})
    except IntegrityError:
        raise PaymentRefused(f"There is already a type named {v['name']}")
    await db.commit()
    return type_id


async def _type(db: AsyncSession, type_id: Optional[int]) -> dict:
    r = await db.execute(text("SELECT * FROM adjustment_types WHERE id = :i"), {"i": type_id})
    t = r.mappings().first()
    if not t:
        raise PaymentRefused("Choose a type")
    return dict(t)


# ---------------------------------------------------------------------------
# Whose account
# ---------------------------------------------------------------------------

async def find_homes(db: AsyncSession, q: str) -> list[dict]:
    """The homes a customer ID or an ESI ID points at. More than one: a person chooses."""
    q = _clean_id(q)
    if not q:
        return []
    homes = await _rows(db, """
        SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name, cust_last_name
        FROM enrollment_masterroll
        WHERE customer_id IS NOT NULL AND customer_id <> '' AND (customer_id = :q OR esi_id = :q) ORDER BY id""",
        {}, q=q)
    homes = [h for h in homes if h["status"] not in _NOT_LIVE] or homes
    return [_home(h) for h in {(h["customer_id"], h["esi_id"]): h for h in homes}.values()]


async def _customer_home(db: AsyncSession, customer_id: str) -> dict:
    cid = _clean_id(customer_id)
    if not cid:
        raise PaymentRefused("Choose a customer ID")
    homes = [h for h in await find_homes(db, cid) if h["customer_id"] == cid]
    if not homes:
        raise PaymentRefused("Customer ID not found")
    if len(homes) > 1:
        raise PaymentRefused("Customer ID is on more than one ESI ID")
    return homes[0]


# ---------------------------------------------------------------------------
# Enter (always pending)
# ---------------------------------------------------------------------------

def _typed(v, what: str) -> Optional[Decimal]:
    """An amount a person typed: plain digits with at most two decimals. read_amount
    alone takes 1e3 as 1,000.00 and cuts 5.005 to 5.00."""
    d = read_amount(v)
    if d is not None:
        s = re.sub(r"[$,\s]", "", str(v))
        if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", s) or Decimal(s) != d:
            raise PaymentRefused(f"{what} must be plain dollars and cents, such as 25.00")
    return d


def _positive(v, what: str = "The amount") -> Decimal:
    d = _typed(v, what)
    if d is None or d <= 0:
        raise PaymentRefused(f"{what} must be more than zero")
    return d


def _tax(v) -> Decimal:
    d = ZERO if v in (None, "") else _typed(v, "The tax amount")
    if d is None or d < 0:
        raise PaymentRefused("The tax amount cannot be read or is below zero")
    return d


def _signed(direction: str, amount, tax, allowed: str = "either") -> tuple[Decimal, Decimal]:
    if direction not in ("charge", "credit"):
        raise PaymentRefused("Say whether it is a charge or a credit")
    if allowed not in ("either", direction):
        raise PaymentRefused(f"This type is always a {allowed}")
    sign = 1 if direction == "charge" else -1
    return sign * _positive(amount), sign * _tax(tax)


async def _saved(db: AsyncSession, make):
    """Run make() and save. Two people saving at once can take the same ledger entry number: try again."""
    for attempt in range(3):
        try:
            result = await make()
            await db.commit()
            return result
        except IntegrityError:
            await db.rollback()
    raise PaymentRefused("Could not be saved just now; try again")


async def _keep(db: AsyncSession, entry_id: int, source: str, actor: str, reason: Optional[str], *,
                type_id: Optional[int] = None, cancel_rebill_id: Optional[int] = None,
                action: str = "adjustment added") -> None:
    await db.execute(text("INSERT INTO adjustment_details (ledger_entry_id, type_id, source, cancel_rebill_id)"
                          " VALUES (:e, :t, :s, :q)"),
                     {"e": entry_id, "t": type_id, "s": source, "q": cancel_rebill_id})
    await add_history(db, action, actor, ledger_entry_id=entry_id, reason=reason,
                      after=_values(await ledger.get_entry(db, entry_id)))


_SHOWN = ("entry_no", "account_number", "esi_id", "entry_type", "amount", "tax_amount", "reference", "description",
          "entry_date", "posted_date", "status", "corrects_entry_id")


def _values(e: dict) -> dict:
    return {k: e[k] for k in _SHOWN}


async def add(db: AsyncSession, actor: str, *, customer_id: str, direction: str, amount, reason: str,
              type_id: Optional[int] = None, tax_amount=0, entry_date: Optional[date] = None,
              cancel_rebill_id: Optional[int] = None) -> int:
    """One pending adjustment. With cancel_rebill_id it settles that cancel/rebill item."""
    home = await _customer_home(db, customer_id)
    if cancel_rebill_id is None:
        t = await _type(db, type_id)
        if not t["active"]:
            raise PaymentRefused("This type is no longer used")
        name, allowed, note = t["name"], t["direction"], None
    else:
        item = next((x for x in await _rebill_items(db) if x["id"] == cancel_rebill_id), None)
        if not item:
            raise PaymentRefused("This cancel/rebill item is already settled; refresh the page")
        if item["esi_id"] != home["esi_id"]:
            raise PaymentRefused("This customer ID does not belong to the ESI ID of the cancel/rebill item")
        type_id, name, allowed, note = None, FROM_REBILL, "either", _service(item)
    amt, tax = _signed(direction, amount, tax_amount, allowed)

    async def make():
        e = await ledger.add_adjustment(
            db, esi_id=home["esi_id"], account_number=home["customer_id"], amount=amt, tax_amount=tax,
            entry_date=entry_date or date.today(), entered_by=actor[:100], reference=name, description=note)
        await _keep(db, e["id"], "cancel_rebill" if cancel_rebill_id else "manual", actor, reason,
                    type_id=type_id, cancel_rebill_id=cancel_rebill_id)
        return e["id"]
    return await _saved(db, make)


async def add_transfer(db: AsyncSession, actor: str, *, from_customer_id: str, to_customer_id: str, amount,
                       reason: str, entry_date: Optional[date] = None) -> dict:
    """Move what is owed from one customer to another: the first goes down, the second up."""
    a, b = await _customer_home(db, from_customer_id), await _customer_home(db, to_customer_id)
    if a["customer_id"] == b["customer_id"]:
        raise PaymentRefused("A transfer needs two different customers")
    amt = _positive(amount)

    async def make():
        t = await ledger.add_transfer(
            db, from_esi=a["esi_id"], from_account=a["customer_id"], to_esi=b["esi_id"], to_account=b["customer_id"],
            amount=amt, entry_date=entry_date or date.today(), entered_by=actor[:100])
        for i in (t["from_id"], t["to_id"]):
            await _keep(db, i, "transfer", actor, reason)
        return t
    return await _saved(db, make)


# ---------------------------------------------------------------------------
# Late fees
# ---------------------------------------------------------------------------

def _left_of_fee(fee: dict, rows: list[dict]) -> Decimal:
    """The fee, less its credits that are not void. A credit that was itself corrected no longer counts."""
    left, chain = ledger.row_total(fee), {fee["id"]}
    for r in sorted(rows, key=lambda x: x["id"]):
        if r["corrects_entry_id"] in chain and r["status"] != "void":
            chain.add(r["id"])
            left += ledger.row_total(r)
    return left


async def late_fees(db: AsyncSession, customer_id: str) -> list[dict]:
    home = await _customer_home(db, customer_id)
    rows = await ledger.account_rows(db, home["esi_id"], home["customer_id"])
    out = []
    for f in rows:
        if f["entry_type"] == "late_fee" and f["status"] == "posted":
            out.append({"id": f["id"], "entry_no": f["entry_no"], "bill": f["reference"], "date": f["posted_date"],
                        "amount": ledger.row_total(f), "left": _left_of_fee(f, rows)})
    return out[::-1]


async def waive_late_fee(db: AsyncSession, actor: str, *, fee_entry_id: int, amount, reason: str) -> int:
    """A credit for all or part of a late fee. The fee row stays: without it the
    daily late fee run would charge the same bill again."""
    amt = _positive(amount)

    async def make():
        fee = await _locked(db, [fee_entry_id])
        if not fee or fee[0]["entry_type"] != "late_fee" or fee[0]["status"] != "posted":
            raise PaymentRefused("Choose a posted late fee")
        fee = fee[0]
        await _room_on_fee(db, fee, amt)
        e = await ledger.insert_entry(
            db, esi_id=fee["esi_id"], account_number=fee["account_number"], entry_type="adjustment", amount=-amt,
            entry_date=date.today(), entered_by=actor[:100], reference=WAIVER, corrects_entry_id=fee["id"],
            description=f"Late fee on bill {fee['reference']}" if fee["reference"] else None, entry_source="manual")
        await _keep(db, e["id"], "waiver", actor, reason)
        return e["id"]
    return await _saved(db, make)


async def _room_on_fee(db: AsyncSession, fee: dict, amt: Decimal, leave_out: Optional[int] = None) -> None:
    # Locked, so two people cannot waive the same fee twice at the same moment.
    rows = [dict(x) for x in (await db.execute(text(
        "SELECT * FROM account_ledger WHERE esi_id = :e AND corrects_entry_id IS NOT NULL FOR UPDATE"),
        {"e": fee["esi_id"]})).mappings().all()]
    left = _left_of_fee(fee, [r for r in rows if r["id"] != leave_out])
    if amt > left:
        raise PaymentRefused(f"Only ${left:,.2f} of this late fee is left to waive" if left > 0
                             else "This late fee is already waived in full")


# ---------------------------------------------------------------------------
# Cancel/rebill items sent to adjustments
# ---------------------------------------------------------------------------

def _service(q: dict) -> Optional[str]:
    if not q["service_start"] or not q["service_end"]:
        return None
    return f"Service {q['service_start']:%m/%d/%Y} - {q['service_end']:%m/%d/%Y}"


async def _rebill_items(db: AsyncSession) -> list[dict]:
    """Items billing sent to adjustments that have no adjustment yet, each with its
    amount when it is certain, or why a person has to enter it."""
    items: dict[int, dict] = {}
    for x in await cancel_rebill.list_queue(db, status="to_adjustment", limit=5000):
        if x["id"] not in items or (x["bucket"] == "billed" and items[x["id"]]["bucket"] != "billed"):
            items[x["id"]] = x
    done = {x["cancel_rebill_id"]: x["status"] for x in await _rows(
        db, "SELECT d.cancel_rebill_id, l.status FROM adjustment_details d"
            " JOIN account_ledger l ON l.id = d.ledger_entry_id WHERE d.cancel_rebill_id IN :q", {"q": items.keys()})}
    closed = {x["cancel_rebill_id"] for x in await _rows(
        db, "SELECT cancel_rebill_id FROM cancel_rebill_closed WHERE cancel_rebill_id IN :q", {"q": items.keys()})}
    groups: dict[int, list] = {}
    for x in items.values():
        if x["edi_type"] == "810" and x["target_billing_period_id"]:
            groups.setdefault(x["target_billing_period_id"], []).append(x)

    acct = {x["id"]: x["account_number"] for x in await _rows(
        db, "SELECT id, account_number FROM invoices WHERE id IN :i",
        {"i": {x["invoice_id"] for x in items.values() if x["invoice_id"]}})}
    out = []
    for x in items.values():
        if x["id"] in done or x["id"] in closed:
            continue
        same = [y for y in groups.get(x["target_billing_period_id"], []) if y["id"] != x["id"]]
        amount, why = x["adjustment_amount"], None
        if x["edi_type"] == "867":
            amount, why = None, "Usage only: it has no dollar amount"
        elif amount is None:
            why = "The amount could not be worked out"
        elif ledger.money(amount) == 0:
            continue                                     # the charges did not change
        elif same:
            # A replacement's difference already takes the old charges off, so a cancel
            # of the same charges next to it would credit them twice.
            replaced = [y for y in same if y["kind"] == "replace" and y["adjustment_amount"] is not None]
            if x["kind"] == "cancel" and len(replaced) == 1 and len(same) == 1:
                if done.get(replaced[0]["id"]) != "void":
                    continue                             # settled by the replacement
                why = "The replacement for the same charges was voided"
            elif not (len(same) == 1 and same[0]["kind"] == "cancel" and same[0]["id"] not in done):
                # The difference may already be partly on the account, so it is not offered.
                amount, why = None, "Another cancel or rebill of the same charges was also sent here"
        customer = acct.get(x["invoice_id"])
        if not customer:
            homes = await find_homes(db, x["esi_id"])
            customer = homes[0]["customer_id"] if len(homes) == 1 else None
            if not customer:
                why = why or ("This ESI ID has more than one customer" if homes else "No customer found")
        out.append({k: x[k] for k in ("id", "edi_type", "kind", "esi_id", "service_start", "service_end",
                                      "invoice_number", "kwh_before", "kwh_after")}
                   | {"customer_id": customer, "amount": None if amount is None else ledger.money(amount), "why": why})
    return out


async def close_rebill(db: AsyncSession, item_id: int, reason: str, actor: str) -> None:
    """A person looked at the item and no money has to move."""
    item = next((x for x in await _rebill_items(db) if x["id"] == item_id), None)
    if not item:
        raise PaymentRefused("This cancel/rebill item is already settled; refresh the page")
    if not item["why"]:
        raise PaymentRefused("This item has a certain amount; it becomes an adjustment by itself")
    try:
        await db.execute(text("INSERT INTO cancel_rebill_closed (cancel_rebill_id, reason, closed_by)"
                              " VALUES (:i, :r, :by)"), {"i": item_id, "r": reason[:500], "by": actor[:100]})
    except IntegrityError:
        raise PaymentRefused("This item was closed by someone else just now")
    await db.commit()


async def bring_in_rebills(db: AsyncSession) -> dict:
    """Charge differences become pending adjustments; the rest are returned for a
    person. An item gets one adjustment only, also when that one was voided."""
    made = 0
    left = []
    for x in await _rebill_items(db):
        if x["why"]:
            left.append(x)
            continue
        try:
            e = await ledger.add_adjustment(
                db, esi_id=x["esi_id"], account_number=x["customer_id"], amount=x["amount"], entry_date=date.today(),
                entered_by=REBILL_BY, reference=FROM_REBILL, description=_service(x), entry_source="system")
            await _keep(db, e["id"], "cancel_rebill", REBILL_BY, None, cancel_rebill_id=x["id"])
            await db.commit()
            made += 1
        except IntegrityError:                           # someone else opened the page at the same moment
            await db.rollback()
    return {"made": made, "need_amount": left}


# ---------------------------------------------------------------------------
# Edit, void, post, unpost, correct
# ---------------------------------------------------------------------------

async def _locked(db: AsyncSession, ids: list[int]) -> list[dict]:
    return await _rows(db, "SELECT * FROM account_ledger WHERE id IN :ids ORDER BY id FOR UPDATE", {"ids": ids})


async def _entry(db: AsyncSession, entry_id: int, status: str, what: str) -> list[dict]:
    """The entry (both rows of a transfer), locked, in the status the change needs."""
    e = await ledger.get_entry(db, entry_id)
    if e["entry_type"] not in ("adjustment", "transfer"):
        raise PaymentRefused("Only an adjustment or a transfer is changed here")
    rows = await _locked(db, await ledger._group_ids(db, e))
    for x in rows:
        if x["status"] != status:
            raise PaymentRefused(f"Entry {x['entry_no']} is {x['status']}; only a {status} one can be {what}")
    if await _with_payment(db, rows):
        raise PaymentRefused("This credit was moved together with a master account's payment. "
                             "Unpost or reverse that payment on the Posted list instead")
    return rows


async def _with_payment(db: AsyncSession, rows: list[dict]) -> set[int]:
    """The entries posted with a master account's payment, or correcting one: they are undone only with it."""
    own = {x["id"]: x["corrects_entry_id"] or x["id"] for x in rows}
    found = await _rows(db, "SELECT credit_entry_id AS a, owed_entry_id AS b FROM payment_split_credits"
                            " WHERE credit_entry_id IN :i OR owed_entry_id IN :i", {"i": set(own.values())})
    split = {i for x in found for i in (x["a"], x["b"])}
    return {i for i, first in own.items() if first in split}


async def _details(db: AsyncSession, ids: list[int]) -> dict[int, dict]:
    return {x["ledger_entry_id"]: x for x in await _rows(
        db, "SELECT * FROM adjustment_details WHERE ledger_entry_id IN :ids", {"ids": ids})}


async def edit(db: AsyncSession, entry_id: int, actor: str, *, direction: str, amount, reason: str,
               type_id: Optional[int] = None, tax_amount=0, entry_date: Optional[date] = None) -> None:
    """Change a pending adjustment. The customer cannot change: void it and enter it again."""
    [e, *more] = await _entry(db, entry_id, "pending", "edited")
    if more:
        raise PaymentRefused("A transfer is edited by voiding it and entering it again")
    d = (await _details(db, [entry_id])).get(entry_id)
    source = d["source"] if d else "manual"
    allowed, changes = "either", {}
    if source == "manual" and type_id is not None:
        t = await _type(db, type_id)
        if not t["active"] and not (d and d["type_id"] == type_id):
            raise PaymentRefused("This type is no longer used")
        allowed, changes["reference"] = t["direction"], t["name"]
        if d:
            await db.execute(text("UPDATE adjustment_details SET type_id = :t WHERE ledger_entry_id = :e"),
                             {"t": type_id, "e": entry_id})
    if source == "waiver":
        if tax_amount not in (None, "") and _tax(tax_amount) != 0:
            raise PaymentRefused("A late fee credit has no tax amount")
        allowed = "credit"
    amt, tax = _signed(direction, amount, tax_amount, allowed)
    if source == "waiver":
        [fee] = await _locked(db, [e["corrects_entry_id"]])
        await _room_on_fee(db, fee, -amt, leave_out=entry_id)
    changes |= {"amount": amt, "tax_amount": tax}
    if entry_date:
        changes["entry_date"] = entry_date
    after = await ledger.edit_pending(db, entry_id, changes, actor[:100])
    await add_history(db, "adjustment edited", actor, ledger_entry_id=entry_id, reason=reason,
                      before=_values(e), after=_values(after))
    await db.commit()


async def void(db: AsyncSession, entry_id: int, reason: str, actor: str) -> list[int]:
    rows = await _entry(db, entry_id, "pending", "voided")
    ids = await ledger.void_entry(db, entry_id, actor[:100])
    for x in rows:
        await add_history(db, "adjustment voided", actor, ledger_entry_id=x["id"], reason=reason,
                          before=_values(x), after={"status": "void"})
    await db.commit()
    return ids


async def post(db: AsyncSession, entry_id: int, actor: str) -> list[int]:
    """On the account from today, and on the next bill. The collections balance moves in the same save."""
    rows = await _entry(db, entry_id, "pending", "posted")
    ids = await ledger.post_entry(db, entry_id, actor[:100])
    known = await _details(db, ids)
    for x in rows:
        if x["id"] not in known:                         # entered through billing's own address
            await db.execute(text("INSERT INTO adjustment_details (ledger_entry_id, source) VALUES (:e, :s)"),
                             {"e": x["id"], "s": "transfer" if x["transfer_group"] else "manual"})
        moved = await _change_collections(db, x, ledger.row_total(x), actor, "Adjustment posted")
        await add_history(db, "adjustment posted", actor, ledger_entry_id=x["id"], before=_values(x),
                          after={"status": "posted", "posted_date": date.today(), "collections_change": moved})
    await db.commit()
    return ids


async def unpost(db: AsyncSession, entry_id: int, reason: str, actor: str) -> list[int]:
    """A posted adjustment or transfer that no bill shows yet goes back to pending,
    where it can be edited, voided or posted again. Both rows of a transfer together."""
    rows = await _entry(db, entry_id, "posted", "unposted")
    ids = [x["id"] for x in rows]
    known, fixed = await _details(db, ids), await _corrected_by(db, ids)
    for x in rows:
        if x["billed_invoice_id"]:
            raise PaymentRefused(f"Entry {x['entry_no']} is already on posted bill "
                                 f"{await _bill_no(db, x['billed_invoice_id'])}; it needs a correcting entry instead")
        if x["corrects_entry_id"] and known.get(x["id"], {}).get("source") != "waiver":
            raise PaymentRefused(f"Entry {x['entry_no']} corrects another entry and stays posted")
        if x["id"] in fixed:
            raise PaymentRefused(f"Entry {x['entry_no']} is already corrected by {fixed[x['id']]}")
    await db.execute(text("UPDATE account_ledger SET status = 'pending', posted_date = NULL, modified_by = :by,"
                          " modified_at = :t WHERE id IN :ids").bindparams(bindparam("ids", expanding=True)),
                     {"by": actor[:100], "t": datetime.now(), "ids": ids})
    for x in rows:
        moved = await _give_back(db, x, known.get(x["id"]), x["id"], actor, "Adjustment unposted")
        await add_history(db, "adjustment unposted", actor, ledger_entry_id=x["id"], reason=reason, before=_values(x),
                          after={"status": "pending", "posted_date": None, "collections_change": moved})
    await db.commit()
    return ids


async def correct(db: AsyncSession, entry_id: int, reason: str, actor: str) -> list[int]:
    """An adjustment a posted bill already shows: the bill is not touched, an entry
    of the opposite amount goes on the next one. For a transfer, on both customers."""
    async def make():
        rows = await _entry(db, entry_id, "posted", "corrected")
        if not any(x["billed_invoice_id"] for x in rows):
            raise PaymentRefused("No posted bill shows this yet. Unpost it instead")
        known = await _details(db, [x["id"] for x in rows])
        made = []
        for x in rows:
            fix = await ledger.correct_entry(db, x["id"], entered_by=actor[:100], post_now=True)
            await _keep(db, fix["id"], "correction", actor, reason, action="correction added",
                        type_id=known.get(x["id"], {}).get("type_id"))
            moved = await _give_back(db, x, known.get(x["id"]), fix["id"], actor, "Adjustment corrected")
            await add_history(db, "adjustment corrected", actor, ledger_entry_id=x["id"], reason=reason,
                              after={"corrected_by": fix["entry_no"], "collections_change": moved})
            made.append(fix["id"])
        return made
    return await _saved(db, make)


async def _corrected_by(db: AsyncSession, ids: list[int]) -> dict[int, str]:
    return {x["corrects_entry_id"]: x["entry_no"] for x in await _rows(
        db, "SELECT corrects_entry_id, entry_no FROM account_ledger"
            " WHERE corrects_entry_id IN :ids AND status <> 'void'", {"ids": ids})}


# ---------------------------------------------------------------------------
# Collections balance
# ---------------------------------------------------------------------------

async def _change_collections(db: AsyncSession, entry: dict, change: Decimal, actor: str, subject: str) -> Decimal:
    """Posting: a credit lowers the balance (never below zero), a charge raises it.
    An account already paid and closed is not reopened by a new charge: nothing is
    late until the bill it goes on is."""
    account = await _customer_account(db, entry["account_number"], entry["esi_id"])
    if not account or (change > 0 and account.is_paid):
        return ZERO
    moved = await _move(db, account, change, actor, subject, entry)
    await db.execute(text("UPDATE adjustment_details SET collections_account_id = :a, collections_change = :c"
                          " WHERE ledger_entry_id = :e"), {"a": account.id, "c": moved, "e": entry["id"]})
    return moved


async def _give_back(db: AsyncSession, entry: dict, detail: Optional[dict], on_entry: int, actor: str,
                     subject: str) -> Decimal:
    """Undo exactly what posting did to the collections balance, and note it on on_entry:
    the entry itself when unposted, its correcting entry when a bill already shows it."""
    if not detail or not detail["collections_account_id"] or not detail["collections_change"]:
        return ZERO
    account = (await db.execute(
        select(CollectionsAccount).where(CollectionsAccount.id == detail["collections_account_id"])
        .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    moved = await _move(db, account, -detail["collections_change"], actor, subject, entry) if account else ZERO
    same = on_entry == entry["id"]
    await db.execute(text("UPDATE adjustment_details SET collections_account_id = :a, collections_change = :c"
                          " WHERE ledger_entry_id = :e"),
                     {"a": None if same or not account else account.id, "c": ZERO if same else moved, "e": on_entry})
    return moved


async def _move(db: AsyncSession, account: CollectionsAccount, change: Decimal, actor: str, subject: str,
                entry: dict) -> Decimal:
    usage, total, stage = ledger.money(account.usage_balance or 0), account.total_due, _word(account.stage)
    after = max(ZERO, usage + change)
    moved = after - usage
    if moved == 0:
        return ZERO
    account.usage_balance = float(after)
    account.updated_at = datetime.utcnow()
    flagged = closed = False
    if moved < 0:
        flagged = after == 0 and account.total_due > 0 and not account.etf_flag
        if flagged:
            account.etf_flag = True
        closed = account.total_due == 0 and not account.is_paid
        if closed:
            account.is_paid, account.stage, account.resolved_at = True, CollectionStage.RESOLVED, datetime.utcnow()
    else:
        metas = await _posts(db, account.id)
        if any(m.get("ledger_entry_id") == entry["id"] and m.get("etf_flag") for m in metas):
            account.etf_flag = False
        reopen_account(account, next((m for m in metas if m.get("resolved")), {}))
    account.delinquency_score = _calc_delinquency_score(
        days_overdue=account.days_overdue, amount=account.total_due, track=_word(account.track))
    account.delinquency_tier = _score_to_tier(account.delinquency_score)
    db.add(CollectionsTimeline(
        account_id=account.id, actor_type="HUMAN", actor_name=actor[:100], event_type=EventType.NOTE_ADDED,
        subject=f"{subject} — {entry['reference'] or entry['entry_type']}",
        body=f"Balance changed by ${moved:,.2f}. It is now ${account.total_due:,.2f}.",
        event_metadata={"ledger_entry_id": entry["id"], "amount": float(moved), "balance_before": total,
                        "balance_after": account.total_due, "etf_flag": flagged, "resolved": closed,
                        "stage_before": stage}))
    await db.flush()
    return moved


async def _posts(db: AsyncSession, account_id: int) -> list[dict]:
    metas = (await db.execute(select(CollectionsTimeline.event_metadata).where(
        CollectionsTimeline.account_id == account_id).order_by(CollectionsTimeline.id.desc()))).scalars().all()
    return [m for m in metas if m and "balance_before" in m]


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------

async def list_entries(db: AsyncSession, status: str = "pending", search: Optional[str] = None,
                       limit: int = 200, offset: int = 0) -> dict:
    where, p = "l.entry_type IN ('adjustment', 'transfer') AND l.status = :st", {"st": status}
    s = (search or "").strip()
    if s:
        p["s"] = "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where += (" AND (l.account_number LIKE :s OR l.esi_id LIKE :s OR l.entry_no LIKE :s OR l.reference LIKE :s"
                  " OR l.transfer_group LIKE :s)")
    n = {x["status"]: x["n"] for x in (await db.execute(text(
        "SELECT status, COUNT(*) n FROM account_ledger WHERE entry_type IN ('adjustment', 'transfer')"
        " AND status IN ('pending', 'posted') GROUP BY status"))).mappings().all()}
    total = (await db.execute(text(f"SELECT COUNT(*) FROM account_ledger l WHERE {where}"), p)).scalar()
    rows = [dict(x) for x in (await db.execute(text(f"""
        SELECT l.id, l.entry_no, l.account_number, l.esi_id, l.entry_type, l.amount, l.tax_amount, l.reference,
               l.description, l.entry_date, l.posted_date, l.status, l.billed_invoice_id, l.corrects_entry_id,
               l.transfer_group, l.entered_by, i.invoice_number, d.type_id, COALESCE(d.source,
               CASE WHEN l.transfer_group IS NOT NULL THEN 'transfer'
                    WHEN l.corrects_entry_id IS NOT NULL THEN 'correction' ELSE 'manual' END) AS source,
               (SELECT h.reason FROM payments_history h WHERE h.ledger_entry_id = l.id AND h.reason IS NOT NULL
                ORDER BY h.id LIMIT 1) AS reason
        FROM account_ledger l
        LEFT JOIN adjustment_details d ON d.ledger_entry_id = l.id
        LEFT JOIN invoices i ON i.id = l.billed_invoice_id
        WHERE {where} ORDER BY l.id DESC LIMIT :lim OFFSET :off"""),
        {**p, "lim": limit, "off": offset})).mappings().all()]
    fixed = await _corrected_by(db, [r["id"] for r in rows])
    with_payment = await _with_payment(db, rows)
    groups = {r["transfer_group"] for r in rows if r["transfer_group"]}
    billed = {x["transfer_group"] for x in await _rows(
        db, "SELECT transfer_group FROM account_ledger WHERE transfer_group IN :g AND billed_invoice_id IS NOT NULL",
        {"g": groups})}
    names = {x["customer_id"]: _home(x)["name"] for x in await _rows(db, """
        SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name, cust_last_name
        FROM enrollment_masterroll WHERE customer_id IN :c ORDER BY id""",
        {"c": {r["account_number"] for r in rows if r["account_number"]}})}
    for r in rows:
        r["customer_name"] = names.get(r["account_number"])
        r["corrected_by"] = fixed.get(r["id"])
        on_bill = bool(r["billed_invoice_id"]) or r["transfer_group"] in billed
        r["can_unpost"] = (r["status"] == "posted" and not on_bill and not r["corrected_by"]
                           and (not r["corrects_entry_id"] or r["source"] == "waiver"))
        r["can_correct"] = r["status"] == "posted" and on_bill and not r["corrected_by"]
        if r["id"] in with_payment:
            r["can_unpost"] = r["can_correct"] = False
    return {"results": rows, "total": total, "counts": {"pending": n.get("pending", 0), "posted": n.get("posted", 0)}}


async def history(db: AsyncSession, entry_id: int) -> list[dict]:
    r = await db.execute(text("SELECT * FROM payments_history WHERE ledger_entry_id = :e ORDER BY id"), {"e": entry_id})
    return [dict(x) for x in r.mappings().all()]
