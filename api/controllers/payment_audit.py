"""
The payment audit: does every payment and adjustment agree with the ledger, and is
anything left lying.

It reads the payment tables and the ledger and changes neither. A finding a person
looked at is marked with a note; the mark is on the facts at that moment, so it
opens again when they change. The day and dollar limits come from the agent's
approved rules (payment_agent_rules).
"""

import hashlib
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import payment_agent_rules as rules, payments_daily
from controllers.payments_waiting import PaymentRefused, _rows

ZERO = Decimal("0.00")

# key: (label, how bad, where a person handles it, SQL, facts).
# WRONG = the numbers do not agree; CHECK = a person has to look.
# Every SQL gives id, customer_id, amount, on_date, what, expected, found.
CHECKS: dict[str, tuple[str, str, str, str]] = {
    "no_ledger": ("Posted payment that is not in the ledger", "WRONG", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id) what,
               'A payment entry in the ledger' expected, 'None' found
        FROM payments p LEFT JOIN account_ledger l ON l.payment_id = p.id AND l.entry_type = 'payment' AND l.status = 'posted'
        WHERE p.status IN ('POSTED', 'BOUNCED') AND l.id IS NULL AND COALESCE(p.account_number, '') <> ''"""),
    "no_customer": ("Payment without a customer ID", "CHECK", "/payments", """
        SELECT p.id, NULL customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id) what,
               'A customer ID' expected, 'None' found
        FROM payments p WHERE p.status <> 'REVERSED' AND COALESCE(p.account_number, '') = ''"""),
    "amount_differs": ("Payment amount differs from the ledger", "WRONG", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id, ', ', l.entry_no) what,
               CONCAT('$', p.amount) expected, CONCAT('$', -l.amount) found
        FROM payments p JOIN account_ledger l ON l.payment_id = p.id AND l.entry_type = 'payment' AND l.status = 'posted'
        WHERE l.amount + p.amount <> 0"""),
    "customer_differs": ("Payment is on another customer in the ledger", "WRONG", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id, ', ', l.entry_no) what,
               p.account_number expected, COALESCE(l.account_number, 'None') found
        FROM payments p JOIN account_ledger l ON l.payment_id = p.id AND l.entry_type = 'payment' AND l.status = 'posted'
        WHERE COALESCE(p.account_number, '') <> '' AND p.account_number <> COALESCE(l.account_number, '')"""),
    "bounce_not_charged": ("Returned payment that is not owed again", "WRONG", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, DATE(p.bounced_at) on_date, CONCAT('Payment ', p.id) what,
               CONCAT('$', p.amount, ' owed again') expected, CONCAT('$', COALESCE(SUM(r.amount), 0)) found
        FROM payments p
        JOIN account_ledger l ON l.payment_id = p.id AND l.entry_type = 'payment' AND l.status = 'posted'
        LEFT JOIN account_ledger r ON r.payment_id = p.id AND r.entry_type = 'returned_payment' AND r.status = 'posted'
        WHERE p.status = 'BOUNCED' GROUP BY p.id, p.account_number, p.amount, p.bounced_at
        HAVING COALESCE(SUM(r.amount), 0) <> p.amount"""),
    "charged_not_bounced": ("Owed again, but the payment is not marked returned", "WRONG", "/payments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, l.entry_no what,
               'Returned' expected, COALESCE(LOWER(p.status), 'No such payment') found
        FROM account_ledger l LEFT JOIN payments p ON p.id = l.payment_id
        WHERE l.entry_type = 'returned_payment' AND l.status = 'posted' AND COALESCE(p.status, '') <> 'BOUNCED'"""),
    "reversed_not_corrected": ("Reversed payment without its correction", "WRONG", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id, ', ', l.entry_no) what,
               CONCAT('A correction of $', p.amount) expected, CONCAT('$', COALESCE(SUM(c.amount), 0)) found
        FROM payments p
        JOIN account_ledger l ON l.payment_id = p.id AND l.entry_type = 'payment' AND l.status = 'posted'
        LEFT JOIN account_ledger c ON c.corrects_entry_id = l.id AND c.status = 'posted'
        WHERE p.status = 'REVERSED' GROUP BY p.id, p.account_number, p.amount, p.payment_date, l.entry_no
        HAVING COALESCE(SUM(c.amount), 0) <> p.amount"""),
    "under_review": ("Payment under review", "CHECK", "/payments", """
        SELECT p.id, p.account_number customer_id, p.amount, p.payment_date on_date, CONCAT('Payment ', p.id) what,
               'Posted, returned or reversed' expected, 'Under review' found
        FROM payments p WHERE p.status = 'UNDER_REVIEW'"""),
    "payment_gone": ("Ledger payment whose payment is gone", "WRONG", "/payments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, l.entry_no what,
               CONCAT('Payment ', COALESCE(l.payment_id, 'number')) expected, 'No such payment' found
        FROM account_ledger l LEFT JOIN payments p ON p.id = l.payment_id
        WHERE l.entry_type = 'payment' AND l.status = 'posted' AND p.id IS NULL"""),
    "split_total": ("Shares of a master payment do not add up", "WRONG", "/payments", """
        SELECT w.id, w.customer_id, w.amount, w.payment_date on_date, CONCAT('Master payment ', w.id) what,
               CONCAT('$', w.amount) expected, CONCAT('$', SUM(s.amount)) found
        FROM payment_split_parts s JOIN payments_waiting w ON w.id = s.waiting_id
        GROUP BY w.id, w.customer_id, w.amount, w.payment_date HAVING SUM(s.amount) <> w.amount"""),
    "transfer_total": ("Transfer that does not come to zero", "WRONG", "/payments/adjustments", """
        SELECT MIN(l.id) id, MIN(l.account_number) customer_id, SUM(l.amount + l.tax_amount) amount, MIN(l.entry_date) on_date,
               l.transfer_group what, '$0.00' expected, CONCAT('$', SUM(l.amount + l.tax_amount)) found
        FROM account_ledger l WHERE l.transfer_group IS NOT NULL AND l.status = 'posted'
        GROUP BY l.transfer_group HAVING SUM(l.amount + l.tax_amount) <> 0"""),
    "same_payment": ("Same payment posted twice", "CHECK", "/payments", """
        SELECT MAX(p.id) id, p.account_number customer_id, p.amount, p.payment_date on_date,
               CONCAT('Payments ', GROUP_CONCAT(p.id ORDER BY p.id SEPARATOR ', ')) what,
               'One' expected, CONCAT(COUNT(*), ' with the same customer, amount, date and reference') found
        FROM payments p WHERE p.status = 'POSTED' AND COALESCE(p.account_number, '') <> ''
        GROUP BY p.account_number, p.amount, p.payment_date, COALESCE(p.reference_number, '') HAVING COUNT(*) > 1"""),
    "same_adjustment": ("Same adjustment made more than once", "CHECK", "/payments/adjustments", """
        SELECT b.id, b.account_number customer_id, b.amount, b.entry_date on_date, CONCAT(a.entry_no, ', ', b.entry_no) what,
               CONCAT('One ', b.reference) expected, CONCAT('Again after ', DATEDIFF(b.entry_date, a.entry_date), ' days') found
        FROM account_ledger b JOIN account_ledger a ON a.account_number = b.account_number AND a.reference = b.reference
             AND a.amount = b.amount AND a.id < b.id AND a.entry_type = 'adjustment' AND a.status IN ('pending', 'posted')
             AND ABS(DATEDIFF(b.entry_date, a.entry_date)) <= :repeat_days
        WHERE b.entry_type = 'adjustment' AND b.status IN ('pending', 'posted')
          AND a.corrects_entry_id IS NULL AND b.corrects_entry_id IS NULL
          AND NOT EXISTS (SELECT 1 FROM account_ledger c WHERE c.corrects_entry_id IN (a.id, b.id) AND c.status = 'posted')"""),
    "no_reason": ("Adjustment by a person without a reason", "CHECK", "/payments/adjustments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, l.entry_no what,
               'A reason' expected, CONCAT('None, entered by ', COALESCE(l.entered_by, 'unknown')) found
        FROM account_ledger l WHERE l.entry_type IN ('adjustment', 'transfer') AND l.status IN ('pending', 'posted')
          AND l.entry_source = 'manual' AND NOT EXISTS (
              SELECT 1 FROM payments_history h WHERE h.ledger_entry_id = l.id AND h.reason IS NOT NULL)
          AND NOT EXISTS (SELECT 1 FROM payment_split_credits s WHERE l.id IN (s.credit_entry_id, s.owed_entry_id))"""),
    "large_adjustment": ("Adjustment above the limit", "CHECK", "/payments/adjustments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, CONCAT(l.entry_no, ' ', COALESCE(l.reference, '')) what,
               CONCAT('Up to $', :large) expected, CONCAT('$', ABS(l.amount + l.tax_amount)) found
        FROM account_ledger l WHERE l.entry_type = 'adjustment' AND l.status IN ('pending', 'posted')
          AND ABS(l.amount + l.tax_amount) > :large"""),
    "same_person": ("Adjustment entered and posted by the same person", "CHECK", "/payments/adjustments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, CONCAT(l.entry_no, ' ', COALESCE(l.reference, '')) what,
               'Two people' expected, l.entered_by found
        FROM account_ledger l WHERE l.entry_type = 'adjustment' AND l.status = 'posted' AND l.entry_source = 'manual'
          AND EXISTS (SELECT 1 FROM payments_history h WHERE h.ledger_entry_id = l.id AND h.action = 'adjustment posted'
                      AND h.actor = l.entered_by)"""),
    "waiting_long": ("Payment waiting too long", "CHECK", "/payments/waiting", """
        SELECT w.id, w.customer_id, w.amount, w.payment_date on_date, CONCAT('Waiting payment ', w.id) what,
               CONCAT('Posted within ', :waiting_days, ' days') expected, CONCAT('Waiting since ', DATE_FORMAT(w.created_at, '%m/%d/%Y')) found
        FROM payments_waiting w WHERE w.status = 'waiting' AND w.created_at < :waiting_before"""),
    "pending_long": ("Adjustment pending too long", "CHECK", "/payments/adjustments", """
        SELECT l.id, l.account_number customer_id, l.amount, l.entry_date on_date, CONCAT(l.entry_no, ' ', COALESCE(l.reference, '')) what,
               CONCAT('Posted or voided within ', :pending_days, ' days') expected,
               CONCAT('Pending since ', DATE_FORMAT(l.created_at, '%m/%d/%Y')) found
        FROM account_ledger l WHERE l.entry_type IN ('adjustment', 'transfer') AND l.status = 'pending'
          AND l.created_at < :pending_before"""),
    "file_total": ("Loaded file whose rows changed", "WRONG", "/payments/old-history", """
        SELECT f.id, NULL customer_id, f.total_amount amount, DATE(f.created_at) on_date, f.filename what,
               CONCAT(f.rows_loaded, ' rows, $', f.total_amount) expected,
               CONCAT(COUNT(h.id), ' rows, $', COALESCE(SUM(h.amount), 0)) found
        FROM loaded_files f LEFT JOIN account_history h ON h.file_id = f.id WHERE f.file_type = 'HISTORY_SHEET'
        GROUP BY f.id, f.total_amount, f.created_at, f.filename, f.rows_loaded
        HAVING COUNT(h.id) <> f.rows_loaded OR COALESCE(SUM(h.amount), 0) <> f.total_amount"""),
}


def _ref(check: str, row: dict) -> str:
    return f"{check}:{row['id']}"


def _fingerprint(row: dict) -> str:
    facts = "|".join(str(row[k]) for k in ("customer_id", "amount", "what", "expected", "found"))
    return hashlib.sha256(facts.encode()).hexdigest()


async def _find(db: AsyncSession, check: str, limits: dict) -> list[dict]:
    if check == "large_adjustment" and limits["large"] is None:
        return []                                        # no limit was ever set
    sql = CHECKS[check][3]
    args = {k: v for k, v in limits.items() if f":{k}" in sql}
    return [dict(r) for r in (await db.execute(text(sql + " ORDER BY 1 DESC"), args)).mappings().all()]


async def _limits(db: AsyncSession) -> dict:
    s = await rules.settings(db)
    return {"large": s["LARGE_ADJUSTMENT"], "repeat_days": int(s["REPEAT_DAYS"]),
            "waiting_days": int(s["WAITING_DAYS"]), "waiting_before": date.today() - timedelta(days=int(s["WAITING_DAYS"])),
            "pending_days": int(s["PENDING_DAYS"]), "pending_before": date.today() - timedelta(days=int(s["PENDING_DAYS"]))}


async def _marks(db: AsyncSession) -> dict[str, dict]:
    r = await db.execute(text("SELECT ref, fingerprint, note, done_by, done_at FROM payment_audit_marks"))
    return {x["ref"]: dict(x) for x in r.mappings().all()}


async def checks(db: AsyncSession) -> dict:
    """Every check with how many findings are open, how many were looked at, and the open amount."""
    limits, marks = await _limits(db), await _marks(db)
    out = []
    for key, (label, kind, link, _) in CHECKS.items():
        rows = await _find(db, key, limits)
        open_ = [r for r in rows if (marks.get(_ref(key, r)) or {}).get("fingerprint") != _fingerprint(r)]
        out.append({"key": key, "label": label, "kind": kind, "link": link, "open": len(open_),
                    "looked_at": len(rows) - len(open_), "amount": float(sum((abs(r["amount"] or 0) for r in open_), ZERO)),
                    "off": key == "large_adjustment" and limits["large"] is None})
    run = await payments_daily.last_run(db)
    return {"checks": out, "wrong": sum(c["open"] for c in out if c["kind"] == "WRONG"),
            "to_check": sum(c["open"] for c in out if c["kind"] == "CHECK"), "posting_problem": run and run["problem"]}


async def findings(db: AsyncSession, check: str, show: str = "open", limit: int = 200, offset: int = 0) -> dict:
    if check not in CHECKS:
        raise LookupError("No such check")
    marks, rows = await _marks(db), []
    for r in await _find(db, check, await _limits(db)):
        m = marks.get(_ref(check, r))
        same = bool(m) and m["fingerprint"] == _fingerprint(r)
        if same == (show == "looked_at"):
            rows.append({**r, "ref": _ref(check, r), "fingerprint": _fingerprint(r),
                         "amount": None if r["amount"] is None else float(r["amount"]),
                         "note": m["note"] if same else None, "done_by": m["done_by"] if same else None,
                         "done_at": m["done_at"] if same else None, "changed_since": bool(m) and not same})
    return {"total": len(rows), "results": rows[offset:offset + limit]}


async def mark(db: AsyncSession, ref: str, fingerprint: str, note: str, actor: str) -> None:
    """The person looked at the facts they saw; other facts by now are refused."""
    check = ref.split(":")[0]
    if check not in CHECKS:
        raise LookupError("No such check")
    row = next((r for r in await _find(db, check, await _limits(db)) if _ref(check, r) == ref), None)
    if not row or _fingerprint(row) != fingerprint:
        raise PaymentRefused("This finding changed since you opened it. Refresh the page")
    await db.execute(text("""
        INSERT INTO payment_audit_marks (ref, fingerprint, note, done_by) VALUES (:r, :f, :n, :by)
        ON DUPLICATE KEY UPDATE fingerprint = :f, note = :n, done_by = :by, done_at = NOW()"""),
        {"r": ref, "f": fingerprint, "n": note[:500], "by": actor[:100]})
    await db.commit()


async def unmark(db: AsyncSession, ref: str) -> None:
    await db.execute(text("DELETE FROM payment_audit_marks WHERE ref = :r"), {"r": ref})
    await db.commit()


# ---------------------------------------------------------------------------
# What was posted in a period, by kind
# ---------------------------------------------------------------------------

# Ledger entries that are not adjustments by type. "Payments" is what came in.
_GROUPS = {"payment": "Payments", "returned_payment": "Returned payments", "late_fee": "Late fees", "rebill": "Rebills",
           "transfer": "Account transfers"}
GROUP_ORDER = ("Payments", "Returned payments", "Late fees", "Credit card", "Disconnect/Reconnect", "Account transfers",
               "Cancel/Rebill", "Corrections", "Rebills", "Miscellaneous")


def _group(x: dict) -> str:
    if x["transfer_group"]:
        return "Account transfers"
    if x["corrects_type"] in ("payment", "returned_payment"):
        return _GROUPS[x["corrects_type"]]               # a reversed payment comes off the payments
    if x["reference"] == "Late Fee Credit" or x["corrects_type"] == "late_fee":
        return "Late fees"
    if x["corrects_entry_id"]:
        return "Corrections"
    if x["entry_type"] == "adjustment":
        return "Cancel/Rebill" if x["source"] == "cancel_rebill" else x["summary_group"] or "Miscellaneous"
    return _GROUPS[x["entry_type"]]


async def summary(db: AsyncSession, start: date, end: date) -> dict:
    """Everything posted from start to end except bills and starting balances. The
    groups add up to the total; transfers come to zero."""
    if end < start:
        raise PaymentRefused("The last day is before the first day")
    rows = await _rows(db, """
        SELECT l.entry_type, l.reference, l.amount + l.tax_amount amount, l.transfer_group, l.corrects_entry_id,
               o.entry_type corrects_type, d.source, t.summary_group
        FROM account_ledger l LEFT JOIN account_ledger o ON o.id = l.corrects_entry_id
        LEFT JOIN adjustment_details d ON d.ledger_entry_id = l.id
        LEFT JOIN adjustment_types t ON t.id = d.type_id
        WHERE l.status = 'posted' AND l.entry_type NOT IN ('invoice', 'opening_balance')
          AND l.posted_date BETWEEN :a AND :b""", {}, a=start, b=end)
    n: Counter = Counter()
    debit: dict = {}
    credit: dict = {}
    for x in rows:
        # A payment's reference is its method; every other entry's is its name.
        k = (_group(x), x["reference"] or x["entry_type"].replace("_", " ").capitalize())
        n[k] += 1
        side = debit if x["amount"] > 0 else credit
        side[k] = side.get(k, ZERO) + x["amount"]
    groups = []
    for g in GROUP_ORDER:
        kinds = sorted((k for k in n if k[0] == g), key=lambda k: -n[k])
        if kinds:
            lines = [{"name": k[1], "count": n[k], "debit": float(debit.get(k, ZERO)), "credit": float(credit.get(k, ZERO)),
                      "net": float(debit.get(k, ZERO) + credit.get(k, ZERO))} for k in kinds]
            net = sum((debit.get(k, ZERO) + credit.get(k, ZERO) for k in kinds), ZERO)
            groups.append({"group": g, "count": sum(n[k] for k in kinds), "net": float(net), "kinds": lines})
    return {"start": start, "end": end, "groups": groups, "count": len(rows),
            "debit": float(sum(debit.values(), ZERO)), "credit": float(sum(credit.values(), ZERO)),
            "net": float(sum((x["amount"] for x in rows), ZERO))}


async def people(db: AsyncSession, start: date, end: date) -> list[dict]:
    """Who did what in the period, from the history that is never edited."""
    r = await db.execute(text("""
        SELECT actor, action, COUNT(*) n FROM payments_history WHERE created_at >= :a AND created_at < :b
        GROUP BY actor, action ORDER BY actor, n DESC"""), {"a": start, "b": end + timedelta(days=1)})
    return [dict(x) for x in r.mappings().all()]
