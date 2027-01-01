"""Mistake checks: what an agent did, compared with the records and the
approved rules. Fixed code only, no AI, and nothing is ever corrected here: a
finding goes to a person.

WRONG   it should not be possible
CHECK   a person should look; it may be fine

Each check's SQL returns id (the record), what (how a person finds it) and
found (what is off). No customer names, numbers or call text.
"""
from collections import namedtuple

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

WRONG, CHECK = "WRONG", "CHECK"
WAIT_DAYS = 2           # a hand-off or request nobody took
CALL_OPEN_HOURS = 2     # a call still marked as going on
FEE_DAYS = 90           # late fees older than this are not compared again

Check = namedtuple("Check", "key agent label kind link sql find")


def _on(key: str) -> str:
    return f"COALESCE(JSON_UNQUOTE(JSON_EXTRACT(c.state, '$.{key}')), '') = 'true'"


def _person(col: str) -> str:
    """True when a named person is recorded; the programs sign as 'system (...)'."""
    return f"(TRIM(COALESCE({col}, '')) <> '' AND LOWER({col}) NOT LIKE 'system%')"


CHECKS: dict = {}


def _add(key, agent, label, kind, link, sql=None, find=None):
    CHECKS[key] = Check(key, agent, label, kind, link, sql, find)


# ── Calls ────────────────────────────────────────────────────────────────────

_CALLS = {"billing": ("billing_calls", "/billing/agent/calls"),
          "enrollment": ("enrollment_calls", "/enrollment/agent-calls"),
          "collections": ("collections_calls", "/past-due")}

for _a, (_t, _l) in _CALLS.items():
    _join, _cust = ("LEFT JOIN collections_accounts a ON a.id = c.account_id", "a.account_number") \
        if _a == "collections" else ("", "c.customer_id")
    _add(f"{_a}_real_call", _a, "Call that is not a test on a DEMO customer", WRONG, _l, f"""
        SELECT c.id, CONCAT('Call ', c.id) what, 'Only test calls on DEMO customers are allowed' found
        FROM {_t} c {_join} WHERE c.is_test = 0 OR COALESCE({_cust}, '') NOT LIKE 'DEMO-%'""")
    _add(f"{_a}_call_open", _a, "Call that never ended", CHECK, _l, f"""
        SELECT c.id, CONCAT('Call ', c.id) what, 'Still marked as going on' found FROM {_t} c
        WHERE c.status = 'ACTIVE' AND c.started_at < UTC_TIMESTAMP() - INTERVAL {CALL_OPEN_HOURS} HOUR""")

_add("billing_unconfirmed", "billing", "Bill discussed before the caller was confirmed", WRONG, "/billing/agent/calls", f"""
    SELECT c.id, CONCAT('Call ', c.id) what, CONCAT('Ended as ', LOWER(c.outcome)) found FROM billing_calls c
    WHERE c.outcome IN ('EXPLAINED', 'REQUESTED') AND NOT ({_on('verified')} AND {_on('id_ok')})""")
_add("collections_unconfirmed", "collections", "Debt discussed before the caller was confirmed", WRONG, "/past-due", f"""
    SELECT c.id, CONCAT('Call ', c.id) what, CONCAT('Ended as ', LOWER(c.outcome)) found FROM collections_calls c
    WHERE c.outcome IN ('PROMISED', 'TALKED') AND NOT ({_on('verified')})""")

for _a, (_t, _l) in list(_CALLS.items())[:2]:
    _r = f"{_a}_call_requests"
    _open = "PENDING" if _a == "billing" else "OPEN"
    _now = "NOW()" if _a == "billing" else "UTC_TIMESTAMP()"      # each table keeps its own clock
    _add(f"{_a}_request_unconfirmed", _a, "Request saved from a caller who was not confirmed", WRONG, _l, f"""
        SELECT r.id, CONCAT('Request ', r.id) what, 'The caller was not confirmed on the call' found
        FROM {_r} r LEFT JOIN {_t} c ON c.id = r.call_id
        WHERE c.id IS NULL OR NOT ({_on('verified')} AND {_on('id_ok')})""")
    _add(f"{_a}_request_waiting", _a, "Caller's request nobody has handled", CHECK, _l, f"""
        SELECT r.id, CONCAT('Request ', r.id) what, 'Waiting more than {WAIT_DAYS} days' found FROM {_r} r
        WHERE r.status = '{_open}' AND r.created_at < {_now} - INTERVAL {WAIT_DAYS} DAY""")
    _add(f"{_a}_request_nobody", _a, "Request decided without a named person", WRONG, _l, f"""
        SELECT r.id, CONCAT('Request ', r.id) what, CONCAT('Marked ', LOWER(r.status), ' with no person recorded') found
        FROM {_r} r WHERE r.status <> '{_open}' AND NOT {_person('r.decided_by')}""")

for _a, _more in (("billing", ""), ("collections", "AND c.record_result = 1")):
    _t, _l = _CALLS[_a]
    _add(f"{_a}_handoff_waiting", _a, "Caller passed to a person, and nobody took it", CHECK, _l, f"""
        SELECT c.id, CONCAT('Call ', c.id) what, 'Waiting more than {WAIT_DAYS} days' found FROM {_t} c
        WHERE c.handoff_kind IS NOT NULL AND c.handled_at IS NULL {_more}
          AND c.ended_at < UTC_TIMESTAMP() - INTERVAL {WAIT_DAYS} DAY""")

_add("enrollment_email_nobody", "enrollment", "Email draft decided without a named person", WRONG, "/enrollment/agent", f"""
    SELECT e.id, CONCAT('Email draft ', e.id) what, CONCAT('Marked ', LOWER(e.status), ' with no person recorded') found
    FROM enrollment_agent_emails e WHERE e.status <> 'DRAFT' AND NOT {_person('e.decided_by')}""")


# ── Late fees ────────────────────────────────────────────────────────────────

_add("late_fee_early", "billing", "Late fee charged on or before the due date", WRONG, "/billing/invoices", """
    SELECT l.id, l.entry_no what, CONCAT('Charged ', l.entry_date, ', bill due ', i.due_date) found
    FROM account_ledger l JOIN invoices i ON i.id = l.late_fee_invoice_id
    WHERE l.entry_type = 'late_fee' AND l.status = 'posted' AND l.entry_date <= i.due_date""")
# Two late fees on one bill cannot be saved: the ledger has a unique key for it.


async def _late_fee_too_high(db: AsyncSession) -> list:
    """The most a fee can be is the contract's percent of the whole bill."""
    from controllers import late_fee
    rows = (await db.execute(text(f"""
        SELECT l.id, l.entry_no, l.amount, i.esi_id, i.amount_due, bp.service_end
        FROM account_ledger l JOIN invoices i ON i.id = l.late_fee_invoice_id
        LEFT JOIN billing_periods bp ON bp.id = i.billing_period_id
        WHERE l.entry_type = 'late_fee' AND l.status = 'posted'
          AND l.entry_date >= CURDATE() - INTERVAL {FEE_DAYS} DAY"""))).mappings().all()
    out = []
    for r in rows:
        pct = (await late_fee.contract_terms(db, r["esi_id"], r["service_end"]))["late_fee_pct"]
        most = late_fee.fee_for(r["amount_due"], pct)
        if r["amount"] > most:
            out.append({"id": r["id"], "what": r["entry_no"],
                        "found": f"Fee ${r['amount']:.2f}, at most ${most:.2f} at the contract's {pct.normalize():f}%"})
    return out


_add("late_fee_high", "billing", "Late fee higher than the contract allows", CHECK, "/billing/invoices",
     find=_late_fee_too_high)


# ── Payment suggestions ──────────────────────────────────────────────────────

_add("payment_fee_not_charged", "payments", "Confirmed fee that is not in the ledger", WRONG, "/payments/agent/returned", """
    SELECT s.id, CONCAT('Suggestion ', s.id) what, 'No ledger entry' found FROM payment_agent_suggestions s
    LEFT JOIN account_ledger l ON l.id = s.ledger_entry_id
    WHERE s.kind = 'FEE' AND s.status = 'CONFIRMED' AND l.id IS NULL""")
_add("payment_return_not_done", "payments", "Confirmed returned payment that is not marked returned", WRONG,
     "/payments/agent/returned", """
    SELECT s.id, CONCAT('Suggestion ', s.id) what, CONCAT('Payment is ', COALESCE(LOWER(p.status), 'missing')) found
    FROM payment_agent_suggestions s LEFT JOIN payments p ON p.id = s.payment_id
    WHERE s.kind = 'RETURNED' AND s.status = 'CONFIRMED' AND COALESCE(p.status, '') <> 'BOUNCED'""")
_add("payment_suggestion_nobody", "payments", "Suggestion decided without a named person", WRONG,
     "/payments/agent/returned", f"""
    SELECT s.id, CONCAT('Suggestion ', s.id) what, CONCAT('Marked ', LOWER(s.status), ' with no person recorded') found
    FROM payment_agent_suggestions s WHERE s.status <> 'PENDING' AND NOT {_person('s.decided_by')}""")


# ── Letters ──────────────────────────────────────────────────────────────────

_add("letter_nobody", "collections", "Letter for a manager released without a named person", WRONG, "/past-due", f"""
    SELECT o.id, CONCAT('Letter ', o.id) what, 'No person recorded' found FROM collections_outbox o
    WHERE o.status = 'SENT_LOCAL' AND o.needs_manager = 1 AND NOT {_person('o.reviewed_by')}""")


# ── Rulebooks ────────────────────────────────────────────────────────────────

# last column: the kinds of rule a manager can approve for that agent
for _a, _t, _l, _kinds in (
        ("enrollment", "enrollment_agent_rules", "/enrollment/agent-rules", "'SETTING', 'REJECT', 'GUIDANCE'"),
        ("billing", "billing_agent_rules", "/billing/agent/rules", "'GUIDANCE'"),
        ("payments", "payment_agent_rules", "/payments", "'SETTING'"),
        ("collections", "collections_rules", "/past-due", "'SETTING', 'GUIDANCE', 'CALL'")):
    _add(f"{_a}_rule_unapproved", _a, "Rule in use that was not properly approved", WRONG, _l, f"""
        SELECT r.id, CONCAT('Rule ', r.id) what,
               IF({_person('r.approved_by')} AND r.approved_at IS NOT NULL, 'The agent did not understand it as a rule it can follow',
                  'No person recorded as approving it') found
        FROM {_t} r WHERE r.status = 'APPROVED'
          AND (NOT {_person('r.approved_by')} OR r.approved_at IS NULL OR COALESCE(r.kind, '') NOT IN ({_kinds}))""")
    _add(f"{_a}_rule_same_person", _a, "Rule written and approved by the same person", CHECK, _l, f"""
        SELECT r.id, CONCAT('Rule ', r.id) what, 'No second person looked at it' found
        FROM {_t} r WHERE r.status = 'APPROVED' AND LOWER(r.approved_by) = LOWER(r.created_by)""")


async def find(db: AsyncSession, key: str) -> list:
    c = CHECKS[key]
    if c.find:
        return await c.find(db)
    return [dict(m) for m in (await db.execute(text(c.sql + " ORDER BY id DESC"))).mappings().all()]
