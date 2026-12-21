"""
Collections agent, step 1: the daily decision run and the work queue.

run_playbook()  gathers facts for every open account (account row, latest AR
                line, billing sheet autopay/contact, bounced payments, approval
                queue, steps already done) and stores one decision per account
                in collections_next_actions. It sends nothing.
get_queue()     the stored decisions, grouped into today / upcoming / waiting.
complete_step() a person records that they did (or skipped) the current step;
                it is written to collections_timeline and the account is re-decided.
record_promise() the customer promised to pay, on any step.

The rules themselves live in utils/collections_playbook.py.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, time, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.collections import (
    PROMISE_APPROVAL,
    CollectionsConflict,
    CollectionsRuleViolation,
    _write_timeline,
    latest_promises,
)
from models.collections import (
    ActorType,
    ApprovalActionType,
    CollectionsApprovalQueue,
    DelinquencyTier,
    EventType,
)
from utils import collections_playbook as pb
from utils.customer_segment import classify

STALE_AFTER_DAYS = 14   # an AR sheet older than this freezes "days late" at the sheet's value
EPISODE_GRACE_DAYS = 3  # steps done shortly before the account went late still count

_OPEN = "a.is_paid = 0 AND a.stage NOT IN ('RESOLVED','WRITTEN_OFF')"


# Autopay codes in the billing sheet's auto_pay_type column. They differ by
# company, so they come from the environment; the default was
# (confirmed 2026-12-18): 6 = ACH bank draft, C = credit card, blank = no autopay.
# Format: COLLECTIONS_AUTOPAY_CODES="6=ACH,C=CARD"
def autopay_codes() -> dict[str, str]:
    raw = os.getenv("COLLECTIONS_AUTOPAY_CODES", "6=ACH,C=CARD")
    out = {}
    for part in raw.split(","):
        code, _, method = part.partition("=")
        if code.strip() and method.strip():
            out[code.strip().upper()] = method.strip().upper()[:12]
    return out


def autopay_method(code: Optional[str], codes: dict[str, str]) -> str:
    """Billing code -> stored value: ACH / CARD / NONE, or UNKNOWN:<code>."""
    c = (code or "").strip().upper()
    if not c:
        return "NONE"
    return codes.get(c) or f"UNKNOWN:{c}"[:20]


def autopay_flag(stored: Optional[str]) -> Optional[bool]:
    """True = on autopay, False = not, None = never seen or code not known."""
    if stored is None or stored.startswith("UNKNOWN:"):
        return None
    return stored != "NONE"


def _d(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


# =============================================================================
# BILLING SYNC — keep autopay + first contact, since the billing table is wiped
# on every billing upload
# =============================================================================


async def sync_from_billing(db: AsyncSession) -> dict:
    rows = (await db.execute(text(
        "SELECT cust_id, auto_pay_type, cust_email, bill_date FROM billing_extract_raw "
        "WHERE cust_id IS NOT NULL AND cust_id <> ''"
    ))).all()
    autopay = emails = 0
    codes = autopay_codes()
    unknown: dict[str, int] = {}
    for cust_id, ap, email, bill_date in rows:
        code = autopay_method(ap, codes)
        if code.startswith("UNKNOWN:"):
            unknown[code[8:]] = unknown.get(code[8:], 0) + 1
        seen = _d(bill_date)
        r = await db.execute(text(
            "UPDATE collections_accounts SET autopay_type = :c, autopay_seen_on = :s "
            "WHERE account_number = :id AND (autopay_seen_on IS NULL OR autopay_seen_on <= :s)"
        ), {"c": code, "s": seen, "id": cust_id})
        autopay += r.rowcount or 0
        email = (email or "").strip()
        if "@" in email:
            r = await db.execute(text(
                "UPDATE collections_accounts SET customer_email = :e "
                "WHERE account_number = :id AND (customer_email IS NULL OR customer_email = '')"
            ), {"e": email[:255], "id": cust_id})
            emails += r.rowcount or 0
    return {"billing_rows": len(rows), "autopay_updated": autopay, "emails_added": emails,
            "unknown_autopay_codes": unknown}


# =============================================================================
# FACTS
# =============================================================================


async def _data_as_of(db: AsyncSession) -> Optional[date]:
    return _d((await db.execute(text("SELECT MAX(as_of) FROM collections_ar_imports"))).scalar())


async def _gather(db: AsyncSession, today: date, account_id: Optional[int] = None) -> tuple[list[pb.Facts], dict]:
    as_of = await _data_as_of(db)
    age = (today - as_of).days if as_of else None
    stale = age is None or age > STALE_AFTER_DAYS
    one = " AND a.id = :aid" if account_id else ""
    p = {"aid": account_id} if account_id else {}

    accts = (await db.execute(text(f"""
        SELECT a.id, a.track, a.customer_name, a.total_due, a.days_overdue, a.broker_name,
               a.customer_email, a.customer_phone, a.autopay_type, a.state_code,
               a.is_disputed, a.is_payment_plan, a.is_legal, a.is_dnp_active,
               a.dnp_notice_sent_at, a.dnp_eligible_after, a.last_payment_date, a.account_number
        FROM collections_accounts a WHERE {_OPEN}{one}
    """), p)).mappings().all()
    if not accts:
        return [], {"as_of": as_of, "stale": stale, "age_days": age}

    ids = [a["id"] for a in accts]
    idlist = ",".join(str(int(i)) for i in ids)

    snap = {r["account_id"]: r for r in (await db.execute(text(f"""
        SELECT s.account_id, s.segment, s.aging_61_90, s.aging_90_plus, i.as_of
        FROM collections_ar_snapshot s
        JOIN collections_ar_imports i ON i.id = s.import_id
        JOIN (SELECT s2.account_id, MAX(i2.as_of) AS as_of
              FROM collections_ar_snapshot s2 JOIN collections_ar_imports i2 ON i2.id = s2.import_id
              WHERE s2.account_id IN ({idlist}) GROUP BY s2.account_id) m
          ON m.account_id = s.account_id AND m.as_of = i.as_of
    """))).mappings().all()}

    # the account's lines on its latest sheet, added up: what is not late yet, and net adjustments
    sheet_sums = {r["account_id"]: r for r in (await db.execute(text(f"""
        SELECT s.account_id, SUM(COALESCE(s.current_due, 0)) AS current_due,
               SUM(COALESCE(s.debit_adj, 0)) - SUM(COALESCE(s.credit_adj, 0)) AS net_adj
        FROM collections_ar_snapshot s
        JOIN collections_ar_imports i ON i.id = s.import_id
        JOIN (SELECT s2.account_id, MAX(i2.as_of) AS as_of
              FROM collections_ar_snapshot s2 JOIN collections_ar_imports i2 ON i2.id = s2.import_id
              WHERE s2.account_id IN ({idlist}) GROUP BY s2.account_id) m
          ON m.account_id = s.account_id AND m.as_of = i.as_of
        GROUP BY s.account_id
    """))).mappings().all()}

    bounces: dict[int, date] = {}
    for aid, d in (await db.execute(text(f"""
        SELECT a.id, MAX(COALESCE(DATE(p.bounced_at), p.payment_date))
        FROM collections_accounts a
        JOIN payments p ON (p.collections_account_id = a.id
                            OR (p.account_number = a.account_number AND p.account_number <> ''))
        WHERE a.id IN ({idlist}) AND (p.is_bounced = 1 OR p.status = 'BOUNCED')
        GROUP BY a.id
    """))).all():
        bounces[aid] = _d(d)
    for aid, d in (await db.execute(text(f"""
        SELECT account_id, MAX(created_at) FROM collections_timeline
        WHERE account_id IN ({idlist}) AND event_type = 'PAYMENT_BOUNCED' GROUP BY account_id
    """))).all():
        d = _d(d)
        if d and (aid not in bounces or bounces[aid] is None or d > bounces[aid]):
            bounces[aid] = d

    pending = {aid: at for aid, at in (await db.execute(text(f"""
        SELECT account_id, MIN(action_type) FROM collections_approval_queue
        WHERE account_id IN ({idlist}) AND status = 'PENDING' AND expires_at > UTC_TIMESTAMP()
          AND case_data NOT LIKE '%{PROMISE_APPROVAL}%'   -- asking for more time pauses nothing
        GROUP BY account_id
    """))).all()}

    steps: dict[int, list[tuple[date, dict]]] = {}
    for aid, meta, created in (await db.execute(text(f"""
        SELECT account_id, event_metadata, created_at FROM collections_timeline
        WHERE account_id IN ({idlist}) AND event_metadata LIKE '%playbook_step%'
        ORDER BY created_at
    """))).all():
        m = meta if isinstance(meta, dict) else json.loads(meta or "{}")
        steps.setdefault(aid, []).append((_d(created), m))

    promises = await latest_promises(db, ids)
    said = (await db.execute(text(f"""
        SELECT account_id, handoff_kind, handled_at FROM collections_calls
        WHERE account_id IN ({idlist}) AND record_result = 1 AND handoff_kind IN ('LEGAL', 'STOP_CALLS')
        UNION ALL
        SELECT account_id, 'LEGAL', handled_at FROM collections_replies
        WHERE account_id IN ({idlist}) AND handoff_kind = 'LEGAL'
        UNION ALL
        SELECT account_id, 'STOP_CALLS', handled_at FROM collections_replies
        WHERE account_id IN ({idlist}) AND stop_calls = 1
        UNION ALL
        SELECT account_id, 'STOP_EMAILS', handled_at FROM collections_replies
        WHERE account_id IN ({idlist}) AND stop_emails = 1
    """))).all()
    legal_claims = {i for i, kind, handled in said if kind == "LEGAL" and not handled}
    no_calls = {i for i, kind, _ in said if kind == "STOP_CALLS"}
    no_written = {i for i, kind, _ in said if kind == "STOP_EMAILS"}

    facts = []
    for a in accts:
        days = int(a["days_overdue"] or 0)
        if not stale and days > 0:
            days += age
        s = snap.get(a["id"])
        segment = (s and s["segment"]) or classify(a["customer_name"]).segment
        aging61 = float((s and s["aging_61_90"]) or 0) + float((s and s["aging_90_plus"]) or 0)
        ap = a["autopay_type"]

        episode_start = date.fromordinal(today.toordinal() - days - EPISODE_GRACE_DAYS)
        done: dict[str, date] = {}
        skipped: set[str] = set()
        for when, m in steps.get(a["id"], []):
            if not when or when < episode_start:
                continue
            key = m["playbook_step"]
            done[key] = when
            (skipped.add if m.get("outcome") == "SKIPPED" else skipped.discard)(key)

        promise = promises.get(a["id"])
        if promise and promise["made_on"] < episode_start:
            promise = None

        facts.append(pb.Facts(
            account_id=a["id"],
            track=str(a["track"]),
            segment=segment,
            total_due=float(a["total_due"] or 0),
            days_late=days,
            state_code=a["state_code"] or "TX",
            aging_61_plus=aging61,
            has_broker=bool((a["broker_name"] or "").strip()),
            has_email=bool((a["customer_email"] or "").strip()),
            has_phone=bool((a["customer_phone"] or "").strip()),
            autopay=autopay_flag(ap),
            last_bounce_on=bounces.get(a["id"]),
            last_payment_on=_d(a["last_payment_date"]),
            is_disputed=bool(a["is_disputed"]),
            is_payment_plan=bool(a["is_payment_plan"]),
            is_legal=bool(a["is_legal"]),
            is_dnp_active=bool(a["is_dnp_active"]),
            dnp_notice_sent_on=_d(a["dnp_notice_sent_at"]),
            dnp_eligible_after=_d(a["dnp_eligible_after"]),
            pending_approval=pending.get(a["id"]),
            promise_to_pay_on=promise["on"] if promise else None,
            promise_status=promise["status"] if promise else pb.PROMISE_OPEN,
            promise_pay_now=promise["pay_now"] if promise else 0.0,
            promise_made_on=promise["made_on"] if promise else None,
            legal_claim=a["id"] in legal_claims,
            no_calls=a["id"] in no_calls,
            no_written=a["id"] in no_written,
            current_due=float((sheet_sums.get(a["id"]) or {}).get("current_due") or 0),
            adjustments_due=max(0.0, float((sheet_sums.get(a["id"]) or {}).get("net_adj") or 0)),
            off_sheet=bool(s and as_of and _d(s["as_of"]) < as_of),
            steps_done=done,
            steps_skipped=tuple(sorted(skipped)),
        ))
    return facts, {"as_of": as_of, "stale": stale, "age_days": age}


def _facts_json(f: pb.Facts) -> str:
    d = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in vars(f).items()
         if k != "steps_done"}
    d["steps_done"] = {k: v.isoformat() for k, v in f.steps_done.items()}
    return json.dumps(d)


async def _store(db: AsyncSession, f: pb.Facts, dec: Optional[pb.Decision]) -> None:
    if dec is None:
        await db.execute(text("DELETE FROM collections_next_actions WHERE account_id = :a"),
                         {"a": f.account_id})
        return
    await db.execute(text("""
        INSERT INTO collections_next_actions
          (account_id, step_key, step_label, channel, recipient, due_on, priority_score,
           red_flag, reasons, holds, facts, state_code, playbook_version, decided_at)
        VALUES (:a, :k, :l, :c, :r, :due, :p, :rf, :rs, :h, :f, :st, :v, NOW())
        ON DUPLICATE KEY UPDATE step_key=VALUES(step_key), step_label=VALUES(step_label),
          channel=VALUES(channel), recipient=VALUES(recipient), due_on=VALUES(due_on),
          priority_score=VALUES(priority_score), red_flag=VALUES(red_flag),
          reasons=VALUES(reasons), holds=VALUES(holds), facts=VALUES(facts),
          state_code=VALUES(state_code), playbook_version=VALUES(playbook_version),
          decided_at=NOW()
    """), {
        "a": f.account_id, "k": dec.step_key, "l": dec.step_label[:200], "c": dec.channel,
        "r": dec.recipient, "due": dec.due_on, "p": dec.priority_score, "rf": int(dec.red_flag),
        "rs": json.dumps(dec.reasons), "h": json.dumps(dec.holds), "f": _facts_json(f),
        "st": f.state_code[:2], "v": pb.PLAYBOOK_VERSION,
    })


# =============================================================================
# RUN / QUEUE / COMPLETE
# =============================================================================


async def run_playbook(db: AsyncSession, today: Optional[date] = None) -> dict:
    today = today or date.today()
    billing = await sync_from_billing(db)
    facts, data = await _gather(db, today)
    from controllers.collections_rules import tuning      # the company's approved rules
    tune = await tuning(db)
    counts: dict[str, int] = {}
    for f in facts:
        dec = pb.decide(f, today, tune)
        await _store(db, f, dec)
        if dec:
            counts[dec.step_key] = counts.get(dec.step_key, 0) + 1
    # accounts that closed since the last run
    await db.execute(text(f"""
        DELETE n FROM collections_next_actions n JOIN collections_accounts a ON a.id = n.account_id
        WHERE NOT ({_OPEN})
    """))
    await db.commit()
    return {
        "decided": sum(counts.values()), "by_step": counts, "billing": billing,
        "data_as_of": data["as_of"].isoformat() if data["as_of"] else None,
        "stale": data["stale"], "playbook_version": pb.PLAYBOOK_VERSION,
    }


_ACTIONABLE_WAITS = {"FIND_CONTACT", "HOLD_DATA", "HOLD_LAWYER", "AFTER_DNP"}


def _bucket(row: dict, today: date) -> str:
    actionable = row["channel"] != pb.NONE or row["step_key"] in _ACTIONABLE_WAITS
    if not actionable:
        return "waiting"
    due = row["due_on"]
    return "today" if (due is None or due <= today) else "upcoming"


def episode_start(days_late: int, today: date) -> date:
    """Letters and steps from before this day belong to an earlier past-due bill."""
    return today - timedelta(days=days_late + EPISODE_GRACE_DAYS)


def _need(d: dict, facts: dict, today: date) -> tuple[str, str]:
    """Why an account on today's list needs a person: (kind, one line for staff)."""
    step, channel = d["step_key"], d["channel"]
    start = episode_start(int(facts.get("days_late") or 0), today)
    letter = d["draft_status"] if d["drafted_on"] and d["drafted_on"] >= start else None
    if letter == "NEEDS_REVIEW":
        return "REVIEW", "Draft waiting for a manager" if d["draft_manager"] else "Draft waiting for review"
    if step == "FIND_CONTACT":
        return "CONTACT", "No email or phone on file"
    if channel == pb.EMAIL and d["recipient"] == pb.BROKER and "@" not in (d["broker_email"] or ""):
        return "CONTACT", "No email on file for the broker"
    if channel == pb.EMAIL and d["recipient"] == pb.CUSTOMER and not facts.get("has_email"):
        return "CONTACT", "No email on file: call instead, or add one"
    if step in ("A5_DNP_REVIEW", "A6_DISCONNECT_REVIEW", "AFTER_DNP"):
        return "DNP", {"A5_DNP_REVIEW": "Ready for DNP review", "A6_DISCONNECT_REVIEW": "Ready for disconnect review",
                       "AFTER_DNP": "Disconnected, still owes"}[step]
    if channel == pb.CALL:
        return "CALL", "Call the customer"
    if channel == pb.EMAIL:
        if letter == "DISCARDED":
            return "LETTER", "The draft was discarded: draft again or send it outside this app"
        if letter == "SENT_LOCAL":
            return "LETTER", "The letter was released but the step was not recorded: mark it done"
        return "LETTER", "Letter due: run the day to draft it"
    return "MANAGER", "Needs a manager's decision"


async def get_queue(db: AsyncSession, today: Optional[date] = None) -> dict:
    today = today or date.today()
    rows = (await db.execute(text(f"""
        SELECT n.account_id, n.step_key, n.step_label, n.channel, n.recipient, n.due_on,
               n.priority_score, n.red_flag, n.reasons, n.holds, n.facts, n.state_code,
               n.playbook_version, n.decided_at,
               a.customer_name, a.account_number, a.track, a.total_due, a.days_overdue,
               a.broker_name, a.delinquency_tier, a.autopay_type AS autopay_method,
               a.broker_notified_at, o.id AS draft_id, o.status AS draft_status, o.needs_manager AS draft_manager,
               DATE(o.created_at) AS drafted_on,
               (SELECT b.broker_email FROM broker b
                 WHERE b.broker_name = a.broker_name LIMIT 1) AS broker_email
        FROM collections_next_actions n
        JOIN collections_accounts a ON a.id = n.account_id
        LEFT JOIN collections_outbox o ON o.id = (
          SELECT MAX(x.id) FROM collections_outbox x WHERE x.account_id = a.id
            AND x.step_key = n.step_key COLLATE utf8mb4_unicode_ci)  -- 061 uses the server default
        WHERE {_OPEN}
        ORDER BY n.red_flag DESC, n.priority_score DESC, a.total_due DESC
    """))).mappings().all()

    out = []
    for r in rows:
        d = dict(r)
        facts = json.loads(d.pop("facts") or "{}")
        d["segment"] = facts.get("segment")
        d["autopay"] = facts.get("autopay")
        d["days_late"] = facts.get("days_late")
        before = pb.dnp_date(
            str(d["track"]), d["state_code"], int(facts.get("days_late") or 0), _d(d["decided_at"]) or today,
            today, _d(facts.get("dnp_notice_sent_on")), _d(facts.get("dnp_eligible_after")))
        d["dnp_date"] = before.isoformat() if before else None
        d["reasons"] = json.loads(d["reasons"] or "[]")
        d["holds"] = json.loads(d["holds"] or "[]")
        d["red_flag"] = bool(d["red_flag"])
        d["total_due"] = float(d["total_due"] or 0)
        d["track"] = str(d["track"])
        d["delinquency_tier"] = str(d["delinquency_tier"])
        step = pb.step_by_key(d["step_key"])
        d["required"] = step.required if step else True
        d["bucket"] = _bucket(d, today)
        d["need"], d["need_text"] = _need(d, facts, today) if d["bucket"] == "today" else (None, None)
        for k in ("broker_email", "broker_notified_at", "draft_manager", "drafted_on"):
            d.pop(k)
        if d.pop("draft_status") != "NEEDS_REVIEW":
            d["draft_id"] = None
        d["due_on"] = d["due_on"].isoformat() if d["due_on"] else None
        d["decided_at"] = d["decided_at"].isoformat() if d["decided_at"] else None
        out.append(d)

    last_run = (await db.execute(text("SELECT MAX(decided_at) FROM collections_next_actions"))).scalar()
    as_of = await _data_as_of(db)
    latest_import = (await db.execute(text("SELECT MAX(created_at) FROM collections_ar_imports"))).scalar()
    counts = {b: sum(1 for x in out if x["bucket"] == b) for b in ("today", "upcoming", "waiting")}
    return {
        "today": today.isoformat(),
        "last_run": last_run.astimezone().isoformat() if last_run else None,   # NOW() is local time
        "needs_run": last_run is None or last_run.date() < today
                     or (latest_import is not None and latest_import > last_run),
        "data_as_of": as_of.isoformat() if as_of else None,
        "stale": as_of is None or (today - as_of).days > STALE_AFTER_DAYS,
        "counts": counts,
        "red_flags": sum(1 for x in out if x["red_flag"] and x["bucket"] == "today"),
        "rows": out,
    }


_HANDOFF_ELSEWHERE = {
    "A5_DNP_REVIEW": "Use 'Send to DNP review': it goes through the approval queue.",
    "A6_DISCONNECT_REVIEW": "Disconnects are recorded from the account's DNP section.",
}
OUTCOMES = {"DONE", "NO_ANSWER", "SKIPPED"}   # a promise goes through record_promise()


async def complete_step(
    db: AsyncSession,
    account_id: int,
    step_key: str,
    outcome: str,
    actor: str,
    note: Optional[str] = None,
    contact_email: Optional[str] = None,
    contact_phone: Optional[str] = None,
    today: Optional[date] = None,
    actor_type: ActorType = ActorType.HUMAN,
) -> dict:
    today = today or date.today()
    outcome = (outcome or "").upper()
    if outcome not in OUTCOMES:
        raise CollectionsRuleViolation(f"Unknown outcome '{outcome}'.")

    current = (await db.execute(text(
        "SELECT step_key FROM collections_next_actions WHERE account_id = :a"
    ), {"a": account_id})).scalar()
    if current is None:
        raise CollectionsConflict("This account has no open step. Refresh the queue.")
    if current != step_key:
        raise CollectionsConflict(
            f"The account's step changed to {current} since this page loaded. Refresh the queue."
        )
    if step_key in _HANDOFF_ELSEWHERE:
        raise CollectionsRuleViolation(_HANDOFF_ELSEWHERE[step_key])

    step = pb.step_by_key(step_key)
    if step is None:
        raise CollectionsRuleViolation("This item is a hold or a wait, not a step to complete.")
    if outcome == "SKIPPED" and step.required:
        raise CollectionsRuleViolation("This step is required by the protocol and cannot be skipped.")
    if outcome == "SKIPPED" and not (note or "").strip():
        raise CollectionsRuleViolation("Say why the step is skipped.")
    if outcome == "NO_ANSWER" and step.channel != pb.CALL:
        raise CollectionsRuleViolation(f"'{outcome}' only applies to calls.")

    meta = {"playbook_step": step_key, "outcome": outcome, "playbook_version": pb.PLAYBOOK_VERSION}

    if step_key == "FIND_CONTACT":
        email = (contact_email or "").strip()
        phone = (contact_phone or "").strip()
        if not email and not phone:
            raise CollectionsRuleViolation("Enter the email or phone you found.")
        if email and "@" not in email:
            raise CollectionsRuleViolation("That email address does not look right.")
        await db.execute(text(
            "UPDATE collections_accounts SET "
            "customer_email = COALESCE(NULLIF(:e, ''), customer_email), "
            "customer_phone = COALESCE(NULLIF(:p, ''), customer_phone) WHERE id = :a"
        ), {"e": email[:255], "p": phone[:50], "a": account_id})
        event, subject = EventType.NOTE_ADDED, "Contact found"
    elif outcome == "SKIPPED":
        event, subject = EventType.NOTE_ADDED, f"Skipped: {step.label}"
    elif step.channel == pb.CALL:
        event = EventType.CALL_ATTEMPTED if outcome == "NO_ANSWER" else EventType.CALL_MADE
        subject = f"{step.label}: no answer" if outcome == "NO_ANSWER" else step.label
    elif step.recipient == pb.BROKER:
        event, subject = EventType.BROKER_NOTIFIED, step.label
        await db.execute(text(
            "UPDATE collections_accounts SET broker_notified_at = UTC_TIMESTAMP(), "
            "broker_last_contact = UTC_TIMESTAMP() WHERE id = :a"), {"a": account_id})
    elif step.channel == pb.HANDOFF:
        event, subject = EventType.AGENT_ESCALATION, f"{step.label}: reviewed"
    else:
        event, subject = EventType.EMAIL_SENT, step.label

    await _write_timeline(
        db=db, account_id=account_id, actor_type=actor_type, actor_name=actor,
        event_type=event, subject=subject, body=(note or None), metadata=meta,
    )
    await db.flush()
    return await redecide(db, account_id, today)


async def record_promise(
    db: AsyncSession,
    account_id: int,
    promise_date: date,
    actor: str,
    route: Optional[str] = None,
    pay_now: Optional[float] = None,
    note: Optional[str] = None,
    today: Optional[date] = None,
    actor_type: ActorType = ActorType.HUMAN,
    by_email: bool = False,
) -> dict:
    """
    The customer promised to pay by a date. INACTIVE: any date. ACTIVE: before the
    DNP date; a later date needs route="PLAN" (pay_now today, the rest by the date)
    or route="APPROVAL" (a manager decides). Nothing here moves the due date.
    """
    today = today or date.today()
    if promise_date < today:
        raise CollectionsRuleViolation("A promise to pay needs a date from today on.")
    facts, _ = await _gather(db, today, account_id=account_id)
    if not facts:
        raise CollectionsConflict("This account has nothing open to promise on.")
    f = facts[0]
    if f.is_legal:
        raise CollectionsRuleViolation("The account is with legal: promises go through them.")

    dnp_on = pb.dnp_date(f.track, f.state_code, f.days_late, today, today,
                         f.dnp_notice_sent_on, f.dnp_eligible_after)
    kind, by = "IN_TIME", f"{promise_date:%b %d, %Y}"
    subject, approval_id = f"Promised to pay by {by}", None
    if pb.promise_is_late(promise_date, dnp_on, today):
        if route not in ("PLAN", "APPROVAL"):
            raise CollectionsRuleViolation(
                f"The DNP date is {dnp_on:%b %d}, so {promise_date:%b %d} is too late for a plain promise. "
                "Offer a payment plan with a payment now, or ask a manager to approve the date.")
        kind = route
    meta = {"promise_to_pay": promise_date.isoformat(), "promise_kind": kind, "made_on": today.isoformat(),
            "playbook_version": pb.PLAYBOOK_VERSION}

    if kind == "PLAN":
        pay_now = round(float(pay_now or 0), 2)
        if not 0 < pay_now < f.total_due:
            raise CollectionsRuleViolation(
                f"Enter the payment to collect now: more than $0 and less than the ${f.total_due:,.2f} owed.")
        meta["pay_now"] = pay_now
        subject = f"Payment plan: ${pay_now:,.2f} now, the rest by {by}"

    # a new promise replaces a request that is still waiting
    await db.execute(text(f"""
        UPDATE collections_approval_queue SET status = 'EXPIRED'
        WHERE account_id = :a AND status = 'PENDING' AND case_data LIKE '%{PROMISE_APPROVAL}%'
    """), {"a": account_id})

    if kind == "APPROVAL":
        if not (note or "").strip():
            raise CollectionsRuleViolation("Tell the manager why the customer needs the later date.")
        name, number = (await db.execute(text(
            "SELECT customer_name, account_number FROM collections_accounts WHERE id = :a"), {"a": account_id})).one()
        approval = CollectionsApprovalQueue(
            account_id=account_id,
            action_type=ApprovalActionType.OVERRIDE_ESCALATION_RULE,
            case_summary=(f"{name} ({number}) owes ${f.total_due:,.2f}, {f.days_late} days late, and promises to pay "
                          f"by {by}. The DNP date is {dnp_on:%b %d, %Y}. Reason: {note.strip()}"),
            case_data={"kind": PROMISE_APPROVAL, "promise_date": promise_date.isoformat(),
                       "dnp_date": dnp_on.isoformat()},
            recommended_action=("Offer a payment plan with a payment now instead. Approving makes the DNP wait "
                                f"until {promise_date:%b %d} has passed; denying lets it go ahead."),
            risk_level=DelinquencyTier.MEDIUM,
            expires_at=datetime.combine(promise_date + timedelta(days=1), time()),
            created_by=actor,
        )
        db.add(approval)
        await db.flush()
        approval_id = approval.id
        subject = f"Promised to pay by {by}, after the DNP date: sent for approval"

    # a promise completes the playbook's call: made on it, or by email before it was placed
    current = (await db.execute(text(
        "SELECT step_key FROM collections_next_actions WHERE account_id = :a"), {"a": account_id})).scalar()
    step = pb.step_by_key(current or "")
    is_call = step is not None and step.channel == pb.CALL
    if is_call:
        meta.update(playbook_step=current, outcome="PROMISED")
    event = EventType.PAYMENT_PLAN_OFFERED if kind == "PLAN" else \
        EventType.CALL_MADE if is_call and not by_email else EventType.NOTE_ADDED
    await _write_timeline(
        db=db, account_id=account_id, actor_type=actor_type, actor_name=actor,
        event_type=event, subject=subject, body=(note or None), metadata=meta, approval_queue_id=approval_id,
    )
    await db.flush()
    return await redecide(db, account_id, today)


async def redecide(db: AsyncSession, account_id: int, today: Optional[date] = None) -> dict:
    """Re-run the playbook for one account (after a step, or a DNP request)."""
    today = today or date.today()
    facts, _ = await _gather(db, today, account_id=account_id)
    from controllers.collections_rules import tuning
    dec = pb.decide(facts[0], today, await tuning(db)) if facts else None
    if facts:
        await _store(db, facts[0], dec)
    else:
        await db.execute(text("DELETE FROM collections_next_actions WHERE account_id = :a"),
                         {"a": account_id})
    await db.commit()
    return {"account_id": account_id, "next": dec.as_dict() if dec else None}
