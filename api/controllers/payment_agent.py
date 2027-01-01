"""
The payment agent's daily work: what is waiting at each step today, returned
payments matched to the payment they belong to, and the fee for them.

It never posts, returns or charges anything by itself. A person confirms each
suggestion; the change is then made by the same code the screens use. A fee
becomes a pending adjustment that an admin still posts.
"""

import csv
import hashlib
import io
from collections import Counter
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import adjustments, payment_audit, payment_files, payments_daily, payments_waiting as waiting
from controllers.payments_waiting import PaymentRefused, _clean_id, _rows, clean, read_amount, read_date

BY = "system (payment agent)"
MAX_LINES = 500
STEPS = (("waiting", "Payments to post"), ("returned", "Returned payments"), ("adjust", "Adjustments"),
         ("history", "Old history"), ("audit", "Audit"))


# ---------------------------------------------------------------------------
# Today
# ---------------------------------------------------------------------------

def _batch(key: str, step: str, label: str, count: int, link: str, kind: str, why: Optional[str] = None) -> dict:
    """kind: DO = a person can do it now; FIX = needs looking at first; WAIT = nothing to do yet."""
    return {"key": key, "step": step, "label": label, "count": count, "link": link, "kind": kind, "why": why}


async def today(db: AsyncSession) -> dict:
    out: list[dict] = []
    run = await payments_daily.last_run(db)
    if run and run["problem"]:
        out.append(_batch("posting", "waiting", "Daily posting", 1, "/payments/waiting", "FIX", run["problem"] + "."))
    n = (await waiting.list_waiting(db, limit=1))["counts"]
    if n["ready"]:
        out.append(_batch("ready", "waiting", "Payments with a customer ID, ready to post", n["ready"], "/payments/waiting", "DO"))
    if n["needs_check"]:
        out.append(_batch("check", "waiting", "Payments a person has to look at", n["needs_check"], "/payments/waiting", "FIX",
                          "The customer ID, the amount or the date is not certain."))

    await suggest_fees(db)
    s = Counter(dict((await db.execute(text(
        "SELECT kind, COUNT(*) FROM payment_agent_suggestions WHERE status = 'PENDING' GROUP BY kind"))).all()))
    if s["RETURNED"]:
        out.append(_batch("returned", "returned", "Returned payments to confirm", s["RETURNED"], "/payments/agent/returned", "DO",
                          "Nothing changes for the customer until a person confirms."))
    if s["FEE"]:
        out.append(_batch("fees", "returned", "Returned payment fees to decide", s["FEE"], "/payments/agent/returned", "DO"))

    pending = (await adjustments.list_entries(db, "pending", limit=1))["counts"]["pending"]
    if pending:
        out.append(_batch("pending", "adjust", "Adjustments to post or void", pending, "/payments/adjustments", "DO"))
    rebills = [x for x in await adjustments._rebill_items(db) if x["why"]]
    if rebills:
        out.append(_batch("rebills", "adjust", "Cancel/rebill items that need a person", len(rebills), "/payments/adjustments", "FIX"))
    old = len(await payment_files.history_waiting(db))
    if old:
        out.append(_batch("history", "history", "Old customers to match", old, "/payments/old-history", "FIX"))
    for c in (await payment_audit.checks(db))["checks"]:
        if c["open"]:
            out.append(_batch(f"audit:{c['key']}", "audit", c["label"], c["open"], f"/payments/audit?check={c['key']}", "FIX"))
    return {"batches": out, "steps": [{"key": k, "label": v} for k, v in STEPS]}


# ---------------------------------------------------------------------------
# Returned payments: a person gives the bank's list, the agent finds the payments
# ---------------------------------------------------------------------------

_COLUMNS = ("item_date", "amount", "reference", "customer_id", "reason")


def read_returned(words: str) -> list[dict]:
    """One line per returned item: date, amount, check or reference number, customer
    ID, reason. Tabs (copied from a sheet) or commas."""
    lines = [x for x in (words or "").splitlines() if x.strip()]
    if not lines:
        raise PaymentRefused("Enter at least one returned payment")
    if len(lines) > MAX_LINES:
        raise PaymentRefused(f"Up to {MAX_LINES} lines at a time")
    out, wrong = [], []
    for i, line in enumerate(lines, 1):
        cells = [clean(c) for c in next(csv.reader(io.StringIO(line), delimiter="\t" if "\t" in line else ","))]
        cells = (cells + [None] * 5)[:4] + [", ".join(c for c in cells[4:] if c) or None]
        r = dict(zip(_COLUMNS, cells))
        amount, on = read_amount(r["amount"]), read_date(r["item_date"])
        if i == 1 and amount is None and on is None and len(lines) > 1:
            continue                                     # the headings of the sheet
        if amount is None or amount == 0 or on is None:
            wrong.append(f"line {i}: the {'date' if on is None else 'amount'} can't be read")
            continue
        r.update(amount=abs(amount), item_date=on, reference=_clean_id(r["reference"]), customer_id=_clean_id(r["customer_id"]))
        if not r["reference"] and not r["customer_id"]:
            wrong.append(f"line {i}: a check number or a customer ID is needed")
        elif not r["reason"]:
            wrong.append(f"line {i}: the bank's reason is needed")
        elif len(r["reference"] or "") > 100 or len(r["customer_id"] or "") > 50 or len(r["reason"]) > 255:
            wrong.append(f"line {i}: a value is too long")
        else:
            out.append(r)
    if wrong:
        raise PaymentRefused("Nothing was saved. " + "; ".join(wrong[:10]) + (f"; and {len(wrong) - 10} more" if len(wrong) > 10 else ""))
    return out


async def add_returned(db: AsyncSession, words: str, actor: str) -> dict:
    """The same line entered again is the same returned item."""
    rows, made, seen = read_returned(words), 0, Counter()
    for r in rows:
        facts = "|".join(str(r[k] or "").lower() for k in ("item_date", "amount", "reference", "customer_id"))
        seen[facts] += 1                                 # two equal lines in one list are two items
        key = "returned:" + hashlib.sha256(f"{facts}|{seen[facts]}".encode()).hexdigest()
        got = await db.execute(text("""
            INSERT IGNORE INTO payment_agent_suggestions
                (kind, source_key, customer_id, amount, item_date, reference, reason, created_by)
            VALUES ('RETURNED', :k, :customer_id, :amount, :item_date, :reference, :reason, :by)"""),
            {**r, "k": key, "by": actor[:100]})
        made += got.rowcount
    await db.commit()
    return {"added": made, "known": len(rows) - made}


async def _candidates(db: AsyncSession, items: list[dict]) -> dict[int, list[dict]]:
    """{suggestion: posted payments it can be}. The amount has to be the same, and the
    reference or the customer ID. One payment shared over a master's meters is offered
    once, with its whole amount."""
    amounts = {x["amount"] for x in items}
    pays = await _rows(db, """
        SELECT p.id, p.account_number customer_id, p.customer_name, p.amount, p.payment_date, p.reference_number, p.method
        FROM payments p LEFT JOIN payment_split_parts s ON s.payment_id = p.id
        WHERE p.status = 'POSTED' AND s.id IS NULL AND p.amount IN :a
        UNION ALL
        SELECT MIN(p.id), w.customer_id, w.customer_name, w.amount, w.payment_date, w.reference_number, w.method
        FROM payment_split_parts s JOIN payments p ON p.id = s.payment_id JOIN payments_waiting w ON w.id = s.waiting_id
        WHERE w.amount IN :a AND p.status = 'POSTED'
        GROUP BY w.id, w.customer_id, w.customer_name, w.amount, w.payment_date, w.reference_number, w.method""", {"a": amounts})
    low = lambda v: (_clean_id(v) or "").lower()  # noqa: E731
    out = {}
    for x in items:
        ref, cust, found = low(x["reference"]), low(x["customer_id"]), []
        for p in pays:
            if p["amount"] != x["amount"] or (p["payment_date"] and p["payment_date"] > x["item_date"]):
                continue
            same_ref, same_cust = bool(ref) and ref == low(p["reference_number"]), bool(cust) and cust == low(p["customer_id"])
            if same_ref or same_cust:
                found.append({**p, "amount": float(p["amount"]), "same_reference": same_ref, "same_customer": same_cust})
        found.sort(key=lambda p: (p["same_reference"] + p["same_customer"], p["payment_date"] or x["item_date"], p["id"]), reverse=True)
        out[x["id"]] = found
    return out


# ---------------------------------------------------------------------------
# The fee for a returned payment
# ---------------------------------------------------------------------------

async def suggest_fees(db: AsyncSession) -> None:
    """One fee suggestion for each payment returned since an admin chose the fee type.
    A payment shared over a master's meters is one returned payment."""
    await db.execute(text("""
        INSERT IGNORE INTO payment_agent_suggestions
            (kind, source_key, payment_id, customer_id, amount, item_date, reference, reason, created_by)
        SELECT 'FEE', CONCAT('fee:', MIN(p.id)), MIN(p.id), COALESCE(w.customer_id, MIN(p.account_number)), t.usual_amount,
               DATE(MIN(p.bounced_at)), MIN(p.reference_number), MIN(p.bounce_reason), :by
        FROM payments p JOIN adjustment_types t ON t.fee_for = :f AND t.active = 1
        LEFT JOIN payment_split_parts s ON s.payment_id = p.id LEFT JOIN payments_waiting w ON w.id = s.waiting_id
        WHERE p.status = 'BOUNCED' AND p.bounced_at >= t.fee_since AND COALESCE(p.account_number, '') <> ''
        GROUP BY COALESCE(CONCAT('w', w.id), CONCAT('p', p.id)), w.customer_id, t.usual_amount"""),
        {"by": BY, "f": adjustments.RETURNED_FEE})
    await db.commit()


async def _fee_type(db: AsyncSession) -> Optional[dict]:
    r = await db.execute(text("SELECT id, name, usual_amount FROM adjustment_types WHERE fee_for = :f AND active = 1"),
                         {"f": adjustments.RETURNED_FEE})
    t = r.mappings().first()
    return t and dict(t)


async def list_suggestions(db: AsyncSession, show: str = "pending", limit: int = 200, offset: int = 0) -> dict:
    await suggest_fees(db)
    where = "status = 'PENDING'" if show == "pending" else "status <> 'PENDING'"
    total = (await db.execute(text(f"SELECT COUNT(*) FROM payment_agent_suggestions WHERE {where}"))).scalar()
    r = await db.execute(text(f"SELECT * FROM payment_agent_suggestions WHERE {where}"
                              f" ORDER BY {'id' if show == 'pending' else 'decided_at DESC, id DESC'} LIMIT :l OFFSET :o"),
                         {"l": limit, "o": offset})
    rows = [dict(x) for x in r.mappings().all()]
    found = await _candidates(db, [x for x in rows if x["kind"] == "RETURNED" and x["status"] == "PENDING"])
    for x in rows:
        x["payments"] = found.get(x["id"], [])
        x["amount"] = None if x["amount"] is None else float(x["amount"])
    return {"total": total, "results": rows, "fee_type": await _fee_type(db)}


async def _pending(db: AsyncSession, sid: int) -> dict:
    m = (await db.execute(text("SELECT * FROM payment_agent_suggestions WHERE id = :i FOR UPDATE"), {"i": sid})).mappings().first()
    if not m:
        raise LookupError("No such suggestion")
    if m["status"] != "PENDING":
        raise PaymentRefused("Someone already decided this one. Refresh the page")
    return dict(m)


async def _decide(db: AsyncSession, sid: int, status: str, actor: str, note: Optional[str] = None, **sets) -> None:
    more = "".join(f", {k} = :{k}" for k in sets)
    await db.execute(text(f"UPDATE payment_agent_suggestions SET status = :s, decided_by = :by, decided_at = NOW(),"
                          f" decided_note = :n{more} WHERE id = :i"),
                     {"s": status, "by": actor[:100], "n": (note or "")[:500] or None, "i": sid, **sets})


async def confirm_returned(db: AsyncSession, sid: int, payment_id: int, actor: str) -> int:
    x = await _pending(db, sid)
    if x["kind"] != "RETURNED":
        raise PaymentRefused("This is not a returned payment")
    if payment_id not in {p["id"] for p in (await _candidates(db, [x]))[sid]}:
        raise PaymentRefused("This payment no longer fits. Refresh the page")
    # Saved together with the return itself: bounce() commits both or neither.
    await _decide(db, sid, "CONFIRMED", actor, payment_id=payment_id)
    await waiting.bounce(db, payment_id, x["reason"], actor)
    return payment_id


async def confirm_fee(db: AsyncSession, sid: int, amount, reason: str, actor: str) -> int:
    """A pending adjustment; an admin posts it."""
    x = await _pending(db, sid)
    if x["kind"] != "FEE":
        raise PaymentRefused("This is not a fee")
    t = await _fee_type(db)
    if not t:
        raise PaymentRefused("No adjustment type is chosen as the returned payment fee. An admin sets it under Adjustment types")
    still = (await db.execute(text("SELECT status FROM payments WHERE id = :p"), {"p": x["payment_id"]})).scalar()
    if still != "BOUNCED":
        raise PaymentRefused("This payment is no longer marked returned")
    await _decide(db, sid, "CONFIRMED", actor, reason)
    entry = await adjustments.add(db, actor, customer_id=x["customer_id"], direction="charge", amount=amount, reason=reason,
                                  type_id=t["id"])
    await db.execute(text("UPDATE payment_agent_suggestions SET ledger_entry_id = :e WHERE id = :i"), {"e": entry, "i": sid})
    await db.commit()
    return entry


async def decline(db: AsyncSession, sid: int, reason: str, actor: str) -> None:
    await _pending(db, sid)
    await _decide(db, sid, "DECLINED", actor, reason)
    await db.commit()
