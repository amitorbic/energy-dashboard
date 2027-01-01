"""
One payment for a master account, shared across the meters on the master's bill.

Every share is posted as its own payment on its own customer ID, all in one save.
They stay one payment: unposted, bounced and reversed together
(controllers/payments_waiting.py does that and calls in here).

Who gets what (user, 2026-12-26): the meters on the master's latest posted bill,
also one that has left since. The exact amount pays each meter what it owes; less is
shared in proportion; more stays as a credit on the master's own meter. A meter's
credit is moved to the meters that owe, which only an admin may post. Only an exact
payment with no credit to move posts without a person looking at the shares.
"""

import re
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import and_, bindparam, column, or_, select, table, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger, adjustments as adj
from controllers.payment import add_history
from controllers.payments_waiting import _NOT_LIVE, PaymentRefused, _bill_no, _home, _rows
from models.payment import Payment

ZERO, CENT = Decimal("0.00"), Decimal("0.01")
_SERVING = ("active", "going_final")
_POSTED_BILL = "('posted', 'sent', 'paid')"
_JOINED = re.compile(r"^Billed under master account (\S+)")
_LEFT = re.compile(r"\(was under ([^\s)]+)\)")


# ---------------------------------------------------------------------------
# Who gets what (no database)
# ---------------------------------------------------------------------------

def in_proportion(amount: Decimal, owed: list[Decimal]) -> list[Decimal]:
    """amount shared by what each owes, to the cent; the cents left over go to the largest remainders."""
    total = sum(owed)
    exact = [amount * o / total for o in owed]
    out = [(x // CENT) * CENT for x in exact]
    left = int((amount - sum(out)) / CENT)
    for i in sorted(range(len(owed)), key=lambda i: exact[i] - out[i], reverse=True)[:left]:
        out[i] += CENT
    return out


def _move_credits(meters: list[dict]) -> tuple[list[dict], list[Decimal]]:
    """(credits to move, what each meter owes after them). The largest debts first, so few entries are made."""
    left = [max(m["owed"], ZERO) for m in meters]
    moves = []
    for c in meters:
        have = max(-c["owed"], ZERO)
        for i in sorted(range(len(meters)), key=lambda i: left[i], reverse=True):
            amt = min(have, left[i])
            if amt <= 0:
                break
            moves.append({"from_customer_id": c["customer_id"], "to_customer_id": meters[i]["customer_id"], "amount": amt})
            left[i] -= amt
            have -= amt
    return moves, left


def share_out(amount: Decimal, meters: list[dict], problem: Optional[str] = None) -> dict:
    """The suggested shares. meters: the master's own first, each with owed and late_fees
    (charged since its last bill). reason: why a person has to look first, or None."""
    owed, fees = [m["owed"] for m in meters], [m["late_fees"] for m in meters]
    credits, reason = [], problem
    if problem:
        shares = [amount] + [ZERO] * (len(meters) - 1)
    else:
        credits, left = _move_credits(meters)
        due = sum(left)
        if amount >= due:
            shares = left
            shares[0] += amount - due
            if amount > due:
                reason = "More than the meters owe: the extra stays on the master's own meter"
        elif not credits and amount == due - sum(fees) and all(o >= f for o, f in zip(owed, fees)):
            shares = [max(o, ZERO) - f for o, f in zip(owed, fees)]
        else:
            shares = in_proportion(amount, left)
            reason = "Less than the meters owe: shared in proportion"
        if credits:
            reason = "A meter has a credit to move: an admin posts it"
    return {"meters": [{**m, "share": s} for m, s in zip(meters, shares)], "credits": credits,
            "total_owed": sum(owed), "reason": reason, "needs_admin": bool(credits)}


# ---------------------------------------------------------------------------
# The meters on the master's bill
# ---------------------------------------------------------------------------

async def _masters(db: AsyncSession, ids: set) -> set:
    """What the home says counts; the contract only when the home says nothing."""
    kind = {x["c"]: x["t"] for x in await _rows(
        db, "SELECT cust_id AS c, cust_type AS t FROM contract_renewal WHERE cust_id IN :i AND status = 'active'"
            " AND cust_type <> '' ORDER BY contract_start_date, serial", {"i": ids})}
    kind |= {x["c"]: x["t"] for x in await _rows(
        db, "SELECT customer_id AS c, cust_type AS t FROM enrollment_masterroll WHERE customer_id IN :i"
            f" AND cust_type <> '' AND status NOT IN {_NOT_LIVE} ORDER BY id", {"i": ids})}
    return {c for c, t in kind.items() if t.lower() == "master"}


async def _link_changes(db: AsyncSession, since: date) -> list[dict]:
    """Meters put under a master, or moved from one to another, since a date."""
    out = []
    for x in await _rows(db, "SELECT customer_id, note, done_at FROM enrollment_history WHERE event = 'master_set'"
                             " AND done_at >= :d ORDER BY id", {}, d=since):
        joined, left = _JOINED.search(x["note"] or ""), _LEFT.search(x["note"] or "")
        out.append({"customer_id": x["customer_id"], "on": x["done_at"].date(),
                    "joined": joined and joined.group(1), "left": left and left.group(1)})
    return out


async def add_plans(db: AsyncSession, rows: list[dict], lock: bool = False) -> None:
    """Set row["split"] on each checked waiting row whose customer is a master.
    lock=True while posting: what the meters owe cannot change until the save."""
    todo = [w for w in rows if not w["flags"] and w["home"]]
    masters = await _masters(db, {w["home"]["customer_id"] for w in todo}) if todo else set()
    todo = [w for w in todo if w["home"]["customer_id"] in masters]
    if not todo:
        return
    if lock:                                 # two payments of one master post one after the other
        await _rows(db, "SELECT id FROM enrollment_masterroll WHERE customer_id IN :m ORDER BY id FOR UPDATE",
                    {"m": masters})
    homes = {w["home"]["customer_id"]: w["home"] for w in todo}

    bill_day: dict = {}
    for b in await _rows(db, "SELECT esi_id, account_number, invoice_date FROM invoices WHERE esi_id IN :e"
                             f" AND status IN {_POSTED_BILL} ORDER BY invoice_date, id",
                         {"e": {h["esi_id"] for h in homes.values()}}):
        for c, h in homes.items():
            if h["esi_id"] == b["esi_id"] and (b["account_number"] or c) == c:
                bill_day[c] = b["invoice_date"]

    # Everyone linked now, on the home or the contract, and everyone moved away since the bill.
    linked: dict[str, set] = {m: set() for m in masters}
    no_id: set = set()
    for x in await _rows(db, "SELECT cust_id AS c, status AS s, master_customer_id AS m, bill_to_id AS b"
                             " FROM contract_renewal WHERE cust_type = 'Sub' AND (master_customer_id IN :m OR bill_to_id IN :m)"
                             " UNION SELECT customer_id, status, master_customer_id, bill_to_id"
                             " FROM enrollment_masterroll WHERE master_customer_id IN :m OR bill_to_id IN :m", {"m": masters}):
        m = x["m"] or x["b"]
        if m in linked:
            if x["c"]:
                linked[m].add(x["c"])
            elif x["s"] in _SERVING:
                no_id.add(m)
    changes = await _link_changes(db, min(bill_day.values())) if bill_day else []
    joined_late: dict[str, set] = {m: set() for m in masters}
    for x in changes:
        if x["left"] in masters and x["left"] in bill_day and x["on"] >= bill_day[x["left"]]:
            linked[x["left"]].add(x["customer_id"])
        if x["joined"] in masters and x["joined"] in bill_day and x["on"] > bill_day[x["joined"]]:
            joined_late[x["joined"]].add(x["customer_id"])

    subs: dict[str, dict] = {}
    for h in await _rows(db, "SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name,"
                             f" cust_last_name FROM enrollment_masterroll WHERE customer_id IN :c AND status NOT IN {_NOT_LIVE}"
                             " ORDER BY id", {"c": set().union(*linked.values())}):
        subs[h["customer_id"]] = _home(h)
    billed = {(b["esi_id"], b["invoice_date"], b["account_number"] or None) for b in await _rows(
        db, "SELECT esi_id, invoice_date, account_number FROM invoices WHERE esi_id IN :e AND invoice_date IN :d"
            f" AND status IN {_POSTED_BILL}", {"e": {h["esi_id"] for h in subs.values()}, "d": set(bill_day.values())})}

    meters: dict[str, list] = {}
    problem: dict[str, Optional[str]] = {}
    for m in masters:
        day, mine, missing, unknown = bill_day.get(m), [], 0, m in no_id
        for c in sorted(linked[m] - {m}):
            h = subs.get(c)
            if not h:
                unknown = True
            elif day and {(h["esi_id"], day, c), (h["esi_id"], day, None)} & billed:
                mine.append(h)
            elif h["status"] in _SERVING and not (day and h["service_start"] and h["service_start"] > day):
                missing += 1
                mine.append(h)
        meters[m] = [homes[m], *mine]
        problem[m] = ("The master account has no posted bill" if not day
                      else "No meters are linked to this master account" if not mine and not unknown
                      else "A meter linked to this master has no home with a customer ID" if unknown
                      else f"{missing} of the meters under this master have no posted bill for its last bill date" if missing
                      else "A meter was put under this master after its last bill"
                      if joined_late[m] & {h["customer_id"] for h in mine} else None)

    book: dict[tuple, list] = {}
    for x in await _rows(db, "SELECT * FROM account_ledger WHERE account_number IN :c AND status = 'posted' ORDER BY id"
                             + (" FOR UPDATE" if lock else ""),
                         {"c": {h["customer_id"] for ms in meters.values() for h in ms}}):
        book.setdefault((x["account_number"], x["esi_id"]), []).append(x)

    for w in todo:
        m = w["home"]["customer_id"]
        etf = w["applied_to"] != "USAGE"
        with_owed = []
        for h in meters[m]:
            mine = book.get((h["customer_id"], h["esi_id"]), [])
            fees = [adj._left_of_fee(f, mine) for f in mine
                    if f["entry_type"] == "late_fee" and f["billed_invoice_id"] is None]
            with_owed.append({"customer_id": h["customer_id"], "esi_id": h["esi_id"], "name": h["name"],
                              "status": h["status"], "owed": ledger.balance(mine), "late_fees": sum(fees, ZERO)})
        w["split"] = {**share_out(w["amount"], with_owed, "It is marked for an early termination fee: choose the meter"
                                  if etf else problem[m]), "one_meter": etf, "bill_date": bill_day.get(m)}


# ---------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------

def approved(w: dict, plan: dict, shares: Optional[list[dict]], admin: bool) -> list[dict]:
    """The meters with the share each one gets. shares None: nobody looked at them,
    so only an exact payment goes through."""
    if shares is None:
        if plan["reason"]:
            raise PaymentRefused(f"{plan['reason']}. Open Split to check the shares and post it")
        got = {m["customer_id"]: m["share"] for m in plan["meters"]}
    else:
        got = {s["customer_id"]: ledger.money(s["amount"]) for s in shares}
        seen = {s["customer_id"]: ledger.money(s["owed"]) for s in shares}
        if len(got) != len(shares) or seen != {m["customer_id"]: m["owed"] for m in plan["meters"]}:
            raise PaymentRefused("The meters or what they owe changed since Split was opened; open it again")
        if any(a < 0 for a in got.values()):
            raise PaymentRefused("A share cannot be below zero")
        if sum(got.values()) != w["amount"]:
            raise PaymentRefused(f"The shares add up to ${sum(got.values()):,.2f}, but the payment is ${w['amount']:,.2f}")
        if plan["one_meter"] and sum(a > 0 for a in got.values()) != 1:
            raise PaymentRefused("A payment for an early termination fee goes on one meter")
    if plan["credits"] and not admin:
        raise PaymentRefused("An admin has to post this one: it moves a credit from one meter to another")
    return [{**m, "share": got[m["customer_id"]]} for m in plan["meters"] if got[m["customer_id"]] > 0]


async def move_credits(db: AsyncSession, waiting_id: int, plan: dict, actor: str) -> None:
    esi = {m["customer_id"]: m["esi_id"] for m in plan["meters"]}
    for c in plan["credits"]:
        has, owes = c["from_customer_id"], c["to_customer_id"]
        # The ledger moves what is owed: down on the meter that owes, up on the one with the credit.
        t = await ledger.add_transfer(db, from_esi=esi[owes], from_account=owes, to_esi=esi[has], to_account=has,
                                      amount=c["amount"], entry_date=date.today(), entered_by=actor[:100], post_now=True)
        for i in (t["from_id"], t["to_id"]):
            await adj._keep(db, i, "transfer", actor, None, action="posted with a payment")
            e = await ledger.get_entry(db, i)
            await adj._change_collections(db, e, ledger.row_total(e), actor, "Credit moved with a payment")
        await db.execute(text("INSERT INTO payment_split_credits (waiting_id, credit_entry_id, owed_entry_id)"
                              " VALUES (:w, :c, :o)"), {"w": waiting_id, "c": t["to_id"], "o": t["from_id"]})
        await add_history(db, "credit moved", actor, waiting_id=waiting_id, after=c)


async def keep_part(db: AsyncSession, waiting_id: int, payment_id: int, m: dict) -> None:
    await db.execute(text("INSERT INTO payment_split_parts (waiting_id, payment_id, customer_id, esi_id, owed, amount)"
                          " VALUES (:w, :p, :c, :e, :o, :a)"),
                     {"w": waiting_id, "p": payment_id, "c": m["customer_id"], "e": m["esi_id"], "o": m["owed"],
                      "a": m["share"]})


# ---------------------------------------------------------------------------
# Taking it back: always the whole payment
# ---------------------------------------------------------------------------

async def group(db: AsyncSession, payment_id: int) -> Optional[dict]:
    """The whole payment that payment_id is a share of; None for an ordinary payment."""
    wid = (await db.execute(text("SELECT waiting_id FROM payment_split_parts WHERE payment_id = :p"),
                            {"p": payment_id})).scalar()
    if wid is None:
        return None
    parts = await _rows(db, "SELECT payment_id FROM payment_split_parts WHERE waiting_id = :w ORDER BY payment_id", {}, w=wid)
    moves = await _rows(db, "SELECT credit_entry_id AS c, owed_entry_id AS o FROM payment_split_credits"
                            " WHERE waiting_id = :w", {}, w=wid)
    return {"waiting_id": wid, "payment_ids": [x["payment_id"] for x in parts],
            "entry_ids": [i for x in moves for i in (x["c"], x["o"])]}


async def credit_rows(db: AsyncSession, g: dict) -> list[dict]:
    """The ledger rows of the credits moved with the payment, locked."""
    rows = await adj._locked(db, g["entry_ids"])
    fixed = await adj._corrected_by(db, g["entry_ids"])
    for x in rows:
        if x["id"] in fixed:
            raise PaymentRefused(f"Entry {x['entry_no']} is already corrected by {fixed[x['id']]}")
    return rows


async def remove_credits(db: AsyncSession, rows: list[dict], reason: str, actor: str) -> None:
    """Unposted: no bill shows them, so they are voided."""
    known = await adj._details(db, [x["id"] for x in rows])
    for x in rows:
        await adj._give_back(db, x, known.get(x["id"]), x["id"], actor, "Credit move taken back")
        await add_history(db, "voided with a payment", actor, ledger_entry_id=x["id"], reason=reason,
                          before=adj._values(x), after={"status": "void"})
    if rows:
        await db.execute(text("UPDATE account_ledger SET status = 'void', modified_by = :by, modified_at = NOW()"
                              " WHERE id IN :i").bindparams(bindparam("i", expanding=True)),
                         {"by": actor[:100], "i": [x["id"] for x in rows]})


async def correct_credits(db: AsyncSession, rows: list[dict], reason: str, actor: str) -> list[str]:
    """Bounced or reversed: an entry of the opposite amount for each."""
    known = await adj._details(db, [x["id"] for x in rows])
    made = []
    for x in rows:
        fix = await ledger.correct_entry(db, x["id"], entered_by=actor[:100], post_now=True)
        await adj._keep(db, fix["id"], "correction", actor, reason, action="corrected with a payment")
        await adj._give_back(db, x, known.get(x["id"]), fix["id"], actor, "Credit move taken back")
        made.append(fix["entry_no"])
    return made


async def forget(db: AsyncSession, waiting_id: int) -> None:
    for t in ("payment_split_parts", "payment_split_credits"):
        await db.execute(text(f"DELETE FROM {t} WHERE waiting_id = :w"), {"w": waiting_id})


# ---------------------------------------------------------------------------
# Shown as one payment
# ---------------------------------------------------------------------------

async def shown(db: AsyncSession, payment_ids: list[int]) -> dict[int, dict]:
    """{payment id: the whole payment it is a share of, with its parts}."""
    parts = await _rows(db, """
        SELECT s.waiting_id, s.payment_id, s.customer_id, s.esi_id, s.amount, p.customer_name, p.balance_after,
               p.usage_balance_after, p.etf_balance_after, p.triggered_etf_flag, w.customer_id AS master, w.amount AS total
        FROM payment_split_parts s JOIN payments p ON p.id = s.payment_id JOIN payments_waiting w ON w.id = s.waiting_id
        WHERE s.waiting_id IN (SELECT x.waiting_id FROM payment_split_parts x WHERE x.payment_id IN :p)
        ORDER BY s.payment_id""", {"p": payment_ids})
    wids = {x["waiting_id"] for x in parts}
    credits = await _rows(db, """
        SELECT s.waiting_id, c.account_number AS from_customer_id, o.account_number AS to_customer_id, c.amount
        FROM payment_split_credits s JOIN account_ledger c ON c.id = s.credit_entry_id
        JOIN account_ledger o ON o.id = s.owed_entry_id WHERE s.waiting_id IN :w ORDER BY s.id""", {"w": wids})
    names = {h["customer_id"]: _home(h) for h in await _rows(
        db, "SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name, cust_last_name"
            " FROM enrollment_masterroll WHERE customer_id IN :c ORDER BY id", {"c": {x["master"] for x in parts}})}
    out: dict[int, dict] = {}
    for wid in wids:
        mine = [x for x in parts if x["waiting_id"] == wid]
        home = names.get(mine[0]["master"]) or {}
        whole = {
            "account_number": mine[0]["master"], "amount": float(mine[0]["total"]),
            "esiid": home.get("esi_id") or mine[0]["esi_id"],
            "customer_name": home.get("name") or mine[0]["customer_name"],
            **{k: round(sum(float(x[k] or 0) for x in mine), 2)
               for k in ("balance_after", "usage_balance_after", "etf_balance_after")},
            "triggered_etf_flag": any(x["triggered_etf_flag"] for x in mine),
            "parts": [{"payment_id": x["payment_id"], "customer_id": x["customer_id"], "esi_id": x["esi_id"],
                       "name": x["customer_name"], "amount": float(x["amount"])} for x in mine],
            "credits": [{"from_customer_id": x["from_customer_id"], "to_customer_id": x["to_customer_id"],
                         "amount": float(x["amount"])} for x in credits if x["waiting_id"] == wid]}
        out |= {x["payment_id"]: whole for x in mine}
    return out


_part = table("payment_split_parts", column("waiting_id"), column("payment_id"))
_waiting = table("payments_waiting", column("id"), column("customer_id"))


def later_shares():
    """SELECT of the payment ids that are shares after the first one: a split counts and is listed once."""
    first = _part.alias()
    return select(_part.c.payment_id).join(first, and_(first.c.waiting_id == _part.c.waiting_id,
                                                       first.c.payment_id < _part.c.payment_id))


async def master_ids(db: AsyncSession, esi_id: Optional[str] = None, name: Optional[str] = None) -> list[str]:
    """The master accounts with a split payment whose home has this ESI ID, or this in its name."""
    ids = await _rows(db, "SELECT DISTINCT w.customer_id AS c FROM payments_waiting w"
                          " JOIN payment_split_parts s ON s.waiting_id = w.id", {})
    homes = [_home(h) for h in await _rows(
        db, "SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name, cust_last_name"
            " FROM enrollment_masterroll WHERE customer_id IN :c", {"c": {x["c"] for x in ids}})]
    return [h["customer_id"] for h in homes
            if (esi_id and h["esi_id"] == esi_id) or (name and name.lower() in (h["name"] or "").lower())]


def paid_to(customer_ids):
    """SELECT of the payment ids that are shares of a payment to one of these master accounts."""
    return select(_part.c.payment_id).join(_waiting, _waiting.c.id == _part.c.waiting_id).where(
        _waiting.c.customer_id.in_(customer_ids))


def list_once(where):
    """A filter on Payment that lists a split once, by its first share, when any of its shares match."""
    hit = select(_part.c.waiting_id).join(Payment, Payment.id == _part.c.payment_id).where(where)
    return and_(Payment.id.not_in(later_shares()),
                or_(where, Payment.id.in_(select(_part.c.payment_id).where(_part.c.waiting_id.in_(hit)))))
