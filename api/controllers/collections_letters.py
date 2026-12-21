"""
Collections agent, step 2: drafted letters and the local outbox.

draft()     renders the template for an account's current step (or a chosen
            situation letter), runs the compliance checks and keeps it in
            collections_outbox. A template set to AUTO whose checks all pass
            is released straight away; everything else waits for a person.
release()   a person (a manager, for manager letters) releases a draft. It is
            marked SENT_LOCAL and recorded on the timeline; if it was the
            account's current playbook step, that step is completed.
            NOTHING IS EMAILED: there is no mail connection yet.
issue_dnp_notice()  called when a DNP review is approved: the disconnection
            notice is rendered with the earliest disconnection date.

Templates and checks live in utils/collections_letters.py.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.collections import (
    CollectionsConflict,
    CollectionsNotFound,
    CollectionsRuleViolation,
    _write_timeline,
    latest_promises,
)
from controllers.collections_agent import complete_step, redecide
from models.collections import ActorType, EventType
from utils import collections_letters as lt
from utils import collections_playbook as pb
from utils import tester_access

NEEDS_REVIEW = "NEEDS_REVIEW"
SENT_LOCAL = "SENT_LOCAL"
DISCARDED = "DISCARDED"


def is_admin(role) -> bool:
    return str(role) in ("1", "admin")


def is_manager(role) -> bool:
    """Testers play the manager too: their login only works while every account is DEMO."""
    return is_admin(role) or tester_access.is_tester(role)


# =============================================================================
# SETTINGS
# =============================================================================


async def get_modes(db: AsyncSession) -> dict[str, str]:
    rows = (await db.execute(text("SELECT template_key, mode FROM collections_letter_modes"))).all()
    return {k: m for k, m in rows}


async def set_mode(db: AsyncSession, template_key: str, mode: str, actor: str, role) -> dict:
    t = lt.template(template_key)
    if t is None:
        raise CollectionsNotFound(f"No template {template_key}")
    mode = (mode or "").upper()
    if mode not in lt.MODES:
        raise CollectionsRuleViolation("Mode must be REVIEW or AUTO.")
    if mode == lt.AUTO and not lt.can_auto(t):
        raise CollectionsRuleViolation(
            "This template always needs review (placeholder wording, a manager letter, or a call script)."
        )
    if not is_admin(role):
        raise CollectionsRuleViolation("Only a manager can change how letters are sent.")
    await db.execute(text(
        "INSERT INTO collections_letter_modes (template_key, mode, updated_by) VALUES (:k, :m, :u) "
        "ON DUPLICATE KEY UPDATE mode = VALUES(mode), updated_by = VALUES(updated_by)"
    ), {"k": template_key, "m": mode, "u": actor[:100]})
    await db.commit()
    return {"template_key": template_key, "mode": mode}


async def list_templates(db: AsyncSession) -> dict:
    settings = lt.company_settings()
    return {
        "version": lt.TEMPLATES_VERSION,
        "templates": lt.describe_templates(await get_modes(db)),
        "company": settings,
        "company_missing": [k for k, v in settings.items() if not v],
        "states": {code: {"verified": s.verified} for code, s in lt.STATE_TEXT.items()},
    }


# =============================================================================
# FIELDS FOR ONE ACCOUNT
# =============================================================================


def _fmt_date(d) -> str:
    if not d:
        return ""
    if isinstance(d, datetime):
        d = d.date()
    return d.strftime("%m/%d/%Y")


async def _account(db: AsyncSession, account_id: int) -> dict:
    row = (await db.execute(text("""
        SELECT a.*, n.step_key AS current_step, n.facts AS facts,
               (SELECT b.broker_email FROM broker b
                 WHERE a.broker_name IS NOT NULL AND b.broker_name = a.broker_name LIMIT 1) AS broker_email
        FROM collections_accounts a
        LEFT JOIN collections_next_actions n ON n.account_id = a.id
        WHERE a.id = :a
    """), {"a": account_id})).mappings().first()
    if row is None:
        raise CollectionsNotFound(f"Account {account_id} not found")
    p = (await latest_promises(db, [account_id])).get(account_id)
    return {**row, "promise": p, "promise_open": bool(p) and p["on"] >= date.today()
            and p["status"] in pb.PROMISE_HOLDS_DNP}


def _plan_terms(a: dict) -> str:
    """The installment lines of a payment plan, or a bracket that a person has to fill in."""
    p = a.get("promise")
    if not p or p["status"] not in (pb.PROMISE_PLAN_OFFERED, pb.PROMISE_PLAN_PAID):
        return "[Installment amounts and dates]"
    owed = float(a.get("total_due") or 0)
    if p["status"] == pb.PROMISE_PLAN_PAID:
        return f"First payment: ${lt.money(p['pay_now'])}, received\nRemaining balance: due on or before {_fmt_date(p['on'])}"
    return (f"First payment: ${lt.money(p['pay_now'])}, due {_fmt_date(p['made_on'])}\n"
            f"Remaining balance: ${lt.money(owed - p['pay_now'])}, due on or before {_fmt_date(p['on'])}")


def _as_date(v) -> Optional[date]:
    return v.date() if isinstance(v, datetime) else v


def _pay_by_line(a: dict, facts: dict, today: date) -> str:
    """What an answer to a customer asks for: the same last day that a promise has to beat."""
    if a.get("track") != "ACTIVE":
        return "Please pay the full balance, or reply with the date you will pay it."
    dnp = pb.dnp_date(a["track"], a.get("state_code"), int(facts.get("days_late") or a.get("days_overdue") or 0), today,
                      today, _as_date(a.get("dnp_notice_sent_at")), _as_date(a.get("dnp_eligible_after")))
    return (f"Please pay the full balance before {_fmt_date(dnp)}." if dnp and dnp > today
            else "Please pay the full balance now.")


def _fields(a: dict, today: date) -> dict[str, str]:
    facts = json.loads(a.get("facts") or "{}")
    profile = pb.profile_for(a.get("state_code"))
    st = lt.state_text(a.get("state_code"))
    earliest = a.get("dnp_eligible_after") or (
        lt.earliest_disconnect(today, profile.dnp_notice_days) if profile.dnp_allowed else None
    )
    f = dict(lt.company_settings())
    f.update({
        "customer_name": a.get("customer_name") or "",
        "attention_name": a.get("customer_name") or "",
        "account_number": a.get("account_number") or "",
        "esiid": a.get("esiid") or "",
        "service_address": a.get("premise_address") or "",
        "amount_due": lt.money(a.get("total_due")),
        "due_date": _fmt_date(a.get("due_date")),
        "days_late": str(facts.get("days_late") or a.get("days_overdue") or ""),
        "today": _fmt_date(today),
        "broker_name": a.get("broker_name") or "",
        "usage_balance": lt.money(a.get("usage_balance")),
        "etf_amount": lt.money(a.get("etf_amount")),
        "promise_date": _fmt_date(a["promise"]["on"]) if a.get("promise") else "",
        "plan_terms": _plan_terms(a),
        "earliest_disconnect_date": _fmt_date(earliest),
        "state_complaint": st.complaint if st else "",
        "deposit_amount": "",
        "pay_by_line": _pay_by_line(a, facts, today),
        "final_notice_date": _fmt_date(today + timedelta(days=lt.FINAL_NOTICE_DAYS)),
    })
    return f


def _acct_state(a: dict, t: lt.Template) -> lt.AccountState:
    return lt.AccountState(
        state_code=a.get("state_code") or "TX",
        is_paid=bool(a.get("is_paid")),
        is_disputed=bool(a.get("is_disputed")),
        is_legal=bool(a.get("is_legal")),
        legal_claim=a.get("current_step") == "HOLD_LAWYER",
        is_payment_plan=bool(a.get("is_payment_plan")),
        promise_open=bool(a.get("promise_open")),
        promise_status=(a.get("promise") or {}).get("status") or pb.PROMISE_OPEN,
        recipient=(a.get("broker_email") if t.audience == lt.BROKER else a.get("customer_email")) or "",
    )


def _render(t: lt.Template, a: dict, today: date) -> dict:
    fields = _fields(a, today)
    subject, _ = lt.render(t.subject, fields)
    body, _ = lt.render(t.body, fields)
    found = lt.checks(t, subject, body, _acct_state(a, t))
    to = _acct_state(a, t).recipient
    return {"subject": subject, "body": body, "checks": [c.as_dict() for c in found],
            "blocked": lt.blocked(found), "to_address": to}


def _pick(a: dict, template_key: Optional[str]) -> tuple[lt.Template, Optional[str]]:
    """The template to use and the playbook step it completes (if any)."""
    step = a.get("current_step")
    if template_key:
        t = lt.template(template_key)
        if t is None:
            raise CollectionsNotFound(f"No template {template_key}")
        default = lt.template_for_step(step or "", has_etf=float(a.get("etf_amount") or 0) > 0)
        same_step = default is not None and (t.key == default.key or step in t.steps)
        return t, (step if same_step else None)
    t = lt.template_for_step(step or "", has_etf=float(a.get("etf_amount") or 0) > 0)
    if t is None:
        raise CollectionsRuleViolation("The account's current step has no letter. Pick one.")
    return t, step


async def preview(db: AsyncSession, account_id: int, template_key: Optional[str] = None,
                  today: Optional[date] = None) -> dict:
    """Render without saving — used for call scripts and to look before drafting."""
    today = today or date.today()
    a = await _account(db, account_id)
    t, step = _pick(a, template_key)
    out = _render(t, a, today)
    profile = pb.profile_for(a.get("state_code"))
    out.update({"template_key": t.key, "name": t.name, "channel": t.channel, "audience": t.audience,
                "source": t.source, "step_key": step, "manager": t.manager,
                "contact_hours": profile.contact_hours})
    return out


# =============================================================================
# OUTBOX
# =============================================================================


def _row_out(r) -> dict:
    d = dict(r)
    d["checks"] = json.loads(d.get("checks") or "[]")
    d["needs_manager"] = bool(d.get("needs_manager"))
    d["edited"] = bool(d.get("edited"))
    for k in ("created_at", "reviewed_at", "sent_at"):
        if d.get(k):
            d[k] = d[k].isoformat()
    t = lt.template(d["template_key"])
    d["template_name"] = t.name if t else d["template_key"]
    d["source"] = t.source if t else None
    d["blocked"] = any(c["level"] == lt.BLOCK for c in d["checks"])
    return d


_SELECT = """
    SELECT o.*, a.customer_name, a.account_number, a.track, a.total_due
    FROM collections_outbox o JOIN collections_accounts a ON a.id = o.account_id
"""


async def _live(db: AsyncSession, item: dict) -> dict:
    """A waiting letter with its checks as of now: a hold can start or end after it was drafted."""
    t = lt.template(item["template_key"])
    if item["status"] != NEEDS_REVIEW or t is None:
        return item
    found = lt.checks(t, item["subject"], item["body"], _acct_state(await _account(db, item["account_id"]), t))
    return {**item, "checks": [c.as_dict() for c in found], "blocked": bool(lt.blocked(found))}


async def get_item(db: AsyncSession, outbox_id: int) -> dict:
    r = (await db.execute(text(_SELECT + " WHERE o.id = :i"), {"i": outbox_id})).mappings().first()
    if r is None:
        raise CollectionsNotFound(f"Outbox item {outbox_id} not found")
    return await _live(db, _row_out(r))


async def list_outbox(db: AsyncSession, status: Optional[str] = None, account_id: Optional[int] = None,
                      limit: int = 200) -> dict:
    where, params = [], {"l": max(1, min(limit, 500))}
    if status:
        where.append("o.status = :s")
        params["s"] = status.upper()
    if account_id:
        where.append("o.account_id = :a")
        params["a"] = account_id
    sql = _SELECT + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY o.id DESC LIMIT :l"
    rows = (await db.execute(text(sql), params)).mappings().all()
    counts = dict((await db.execute(text(
        "SELECT status, COUNT(*) FROM collections_outbox GROUP BY status"))).all())
    return {"rows": [await _live(db, _row_out(r)) for r in rows], "counts": counts}


async def _insert(db: AsyncSession, account_id: int, t: lt.Template, step: Optional[str],
                  r: dict, status: str, actor: str, approval_id: Optional[int] = None,
                  reviewed_by: Optional[str] = None) -> int:
    res = await db.execute(text("""
        INSERT INTO collections_outbox
          (account_id, template_key, templates_version, step_key, approval_id, channel, audience,
           to_address, subject, body, status, needs_manager, checks, created_by,
           created_at, reviewed_by, reviewed_at, sent_at)
        VALUES (:a, :k, :v, :s, :ap, :c, :au, :to, :sub, :b, :st, :m, :ch, :by,
                UTC_TIMESTAMP(), :rb, IF(:rb IS NULL, NULL, UTC_TIMESTAMP()), IF(:st = 'SENT_LOCAL', UTC_TIMESTAMP(), NULL))
    """), {"a": account_id, "k": t.key, "v": lt.TEMPLATES_VERSION, "s": step, "ap": approval_id,
           "c": t.channel, "au": t.audience, "to": (r["to_address"] or None),
           "sub": r["subject"][:300], "b": r["body"], "st": status, "m": int(t.manager),
           "ch": json.dumps(r["checks"]), "by": actor[:100], "rb": reviewed_by})
    return res.lastrowid


async def draft(db: AsyncSession, account_id: int, actor: str, template_key: Optional[str] = None,
                today: Optional[date] = None, allow_auto: bool = True) -> dict:
    today = today or date.today()
    a = await _account(db, account_id)
    t, step = _pick(a, template_key)
    if t.channel == lt.CALL:
        raise CollectionsRuleViolation("Call scripts are read on the call, not drafted.")
    if t.via_dnp_review:
        raise CollectionsRuleViolation(
            "The disconnection notice is issued when the DNP review is approved. Use 'Send to DNP review'."
        )
    existing = (await db.execute(text(
        "SELECT id FROM collections_outbox WHERE account_id = :a AND template_key = :k AND status = :s"
    ), {"a": account_id, "k": t.key, "s": NEEDS_REVIEW})).scalar()
    if existing:
        raise CollectionsConflict(f"A draft of this letter is already waiting for review (#{existing}).")

    r = _render(t, a, today)
    new_id = await _insert(db, account_id, t, step, r, NEEDS_REVIEW, actor)
    await db.commit()
    item = await get_item(db, new_id)
    if allow_auto and await may_release(db, item):
        return await release(db, new_id, "automatic", role="system", today=today, _auto=True)
    return item


async def may_release(db: AsyncSession, item: dict) -> bool:
    """True when a draft can go without a person: set to AUTO, allowed for it, and every check passed."""
    t = lt.template(item["template_key"])
    return (t is not None and lt.can_auto(t) and not item["checks"]
            and (await get_modes(db)).get(t.key) == lt.AUTO)


async def refresh_draft(db: AsyncSession, outbox_id: int, today: Optional[date] = None) -> dict:
    """Render an unedited waiting draft again, so its amount and dates are today's."""
    item = await get_item(db, outbox_id)
    r = _render(lt.template(item["template_key"]), await _account(db, item["account_id"]), today or date.today())
    await db.execute(text(
        "UPDATE collections_outbox SET subject = :s, body = :b, to_address = :t, checks = :c, templates_version = :v "
        "WHERE id = :i AND status = 'NEEDS_REVIEW' AND edited = 0"
    ), {"s": r["subject"][:300], "b": r["body"], "t": r["to_address"] or None, "c": json.dumps(r["checks"]),
        "v": lt.TEMPLATES_VERSION, "i": outbox_id})
    await db.commit()
    return await get_item(db, outbox_id)


async def update_draft(db: AsyncSession, outbox_id: int, subject: str, body: str,
                       today: Optional[date] = None) -> dict:
    item = await get_item(db, outbox_id)
    if item["status"] != NEEDS_REVIEW:
        raise CollectionsConflict(f"This letter is already {item['status']}.")
    t = lt.template(item["template_key"])
    a = await _account(db, item["account_id"])
    subject, body = (subject or "").strip(), (body or "").strip()
    if not subject or not body:
        raise CollectionsRuleViolation("Subject and body cannot be empty.")
    found = lt.checks(t, subject, body, _acct_state(a, t))
    await db.execute(text(
        "UPDATE collections_outbox SET subject = :s, body = :b, checks = :c, edited = 1 WHERE id = :i"
    ), {"s": subject[:300], "b": body, "c": json.dumps([c.as_dict() for c in found]), "i": outbox_id})
    await db.commit()
    return await get_item(db, outbox_id)


async def discard(db: AsyncSession, outbox_id: int, actor: str, reason: Optional[str]) -> dict:
    item = await get_item(db, outbox_id)
    if item["status"] != NEEDS_REVIEW:
        raise CollectionsConflict(f"This letter is already {item['status']}.")
    await db.execute(text(
        "UPDATE collections_outbox SET status = :s, reviewed_by = :u, reviewed_at = UTC_TIMESTAMP() "
        "WHERE id = :i"), {"s": DISCARDED, "u": actor[:100], "i": outbox_id})
    await _write_timeline(
        db=db, account_id=item["account_id"], actor_type=ActorType.HUMAN, actor_name=actor,
        event_type=EventType.NOTE_ADDED, subject=f"Draft discarded: {item['template_name']}",
        body=reason or None, metadata={"outbox_id": outbox_id, "template_key": item["template_key"]},
    )
    await db.commit()
    return await get_item(db, outbox_id)


async def release(db: AsyncSession, outbox_id: int, actor: str, role, today: Optional[date] = None,
                  _auto: bool = False) -> dict:
    """Release a draft to the local outbox. Nothing is emailed."""
    today = today or date.today()
    item = await get_item(db, outbox_id)
    if item["status"] != NEEDS_REVIEW:
        raise CollectionsConflict(f"This letter is already {item['status']}.")
    if item["needs_manager"] and not is_manager(role):
        raise CollectionsRuleViolation("A manager has to approve this letter.")
    t = lt.template(item["template_key"])
    a = await _account(db, item["account_id"])
    found = lt.checks(t, item["subject"], item["body"], _acct_state(a, t))
    if lt.blocked(found):
        await db.execute(text("UPDATE collections_outbox SET checks = :c WHERE id = :i"),
                         {"c": json.dumps([c.as_dict() for c in found]), "i": outbox_id})
        await db.commit()
        raise CollectionsRuleViolation("Fix these first: " + " ".join(c.message for c in found if c.level == lt.BLOCK))

    await db.execute(text(
        "UPDATE collections_outbox SET status = :s, reviewed_by = :u, reviewed_at = UTC_TIMESTAMP(), "
        "sent_at = UTC_TIMESTAMP(), checks = :c WHERE id = :i"
    ), {"s": SENT_LOCAL, "u": actor[:100], "c": json.dumps([c.as_dict() for c in found]), "i": outbox_id})

    if t.key.startswith("DEMAND_LETTER"):
        await db.execute(text(
            "UPDATE collections_accounts SET demand_letter_type = :ty, demand_letter_sent_at = UTC_TIMESTAMP(), "
            "demand_letter_sent_by = :u WHERE id = :a"
        ), {"ty": "WITH_ETF" if t.key.endswith("ETF") else "WITHOUT_ETF", "u": actor[:100], "a": a["id"]})
        cover = lt.template(t.attachment) if t.attachment else None
        if cover is not None:
            r = _render(cover, a, today)
            # The cover email goes with the letter; if it cannot (no email), the letter is mailed only.
            await _insert(db, a["id"], cover, None, r, SENT_LOCAL if not r["blocked"] else NEEDS_REVIEW,
                          actor, reviewed_by=None if r["blocked"] else actor)

    note = f"Letter #{outbox_id} ({t.name}) released to the local outbox — not emailed."
    if _auto:
        note += " Released automatically: all checks passed."
    actor_type = ActorType.SYSTEM if _auto else ActorType.HUMAN

    if item["step_key"] and item["step_key"] == a.get("current_step"):
        await db.commit()
        await complete_step(db, a["id"], item["step_key"], "DONE", actor, note=note, today=today,
                            actor_type=actor_type)
    else:
        event = {lt.BROKER: EventType.BROKER_NOTIFIED}.get(t.audience, EventType.EMAIL_SENT)
        if t.key.startswith("DEMAND_LETTER"):
            event = EventType.DEMAND_LETTER_SENT
        await _write_timeline(
            db=db, account_id=a["id"], actor_type=actor_type, actor_name=actor, event_type=event,
            subject=t.name, body=note,
            metadata={"outbox_id": outbox_id, "template_key": t.key, "templates_version": lt.TEMPLATES_VERSION},
        )
        await db.commit()
        await redecide(db, a["id"], today)
    return await get_item(db, outbox_id)


async def issue_dnp_notice(db: AsyncSession, account_id: int, approval_id: int, actor: str,
                           today: Optional[date] = None) -> dict:
    """The DNP review was approved: render the disconnection notice (manager-approved by the review)."""
    today = today or date.today()
    t = lt.template("DNP_NOTICE")
    a = await _account(db, account_id)
    r = _render(t, a, today)
    status = NEEDS_REVIEW if r["blocked"] else SENT_LOCAL
    new_id = await _insert(db, account_id, t, "A5_DNP_REVIEW", r, status, actor,
                           approval_id=approval_id, reviewed_by=None if r["blocked"] else actor)
    await _write_timeline(
        db=db, account_id=account_id, actor_type=ActorType.HUMAN, actor_name=actor,
        event_type=EventType.NOTE_ADDED,
        subject="Disconnection notice " + ("needs fixing before it can go" if r["blocked"]
                                           else "released to the local outbox — not emailed"),
        body=None, metadata={"outbox_id": new_id, "template_key": t.key, "approval_id": approval_id},
    )
    await db.commit()
    return await get_item(db, new_id)
