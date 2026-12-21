"""
Collections agent: reads a customer's email reply, acts on the account and drafts
the answer.

There is no mailbox yet: a reply is pasted on the Replies page, for DEMO accounts
only, because its text goes to OpenAI. The answer waits in the local outbox for a
person. NOTHING IS EMAILED.

The rules (what counts as a promise, what goes to a person) are in
utils/collections_reply.py; the AI only describes the email.
"""

from __future__ import annotations

import json
import re
import logging
import os
from datetime import date, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import collections_agent as agent
from controllers import collections_calls as calls
from controllers import collections_letters as letters
from controllers.collections import (
    CollectionsConflict,
    CollectionsNotFound,
    CollectionsRuleViolation,
    _write_timeline,
)
from models.collections import ActorType, EventType
from utils import collections_call as cc
from utils import collections_letters as lt
from utils import collections_playbook as pb
from utils import collections_reply as rp
from utils import ai_provider, tester_access
from controllers import collections_rules as rulebook

logger = logging.getLogger(__name__)

AGENT_NAME = "Email agent"
MAX_BODY = 8000


def _model() -> str:
    return os.getenv("COLLECTIONS_REPLY_MODEL", "").strip() or calls.DEFAULT_MODEL


async def understand(words: str, f: cc.CallFacts, ai: Optional[dict] = None,
                     guidance: tuple[str, ...] = ()) -> dict:
    """The AI's reading of the email, as the fixed form.

    ai: the company's choice (local model or OpenAI). guidance: its approved
    rulebook rules about reading emails, added to the instructions.
    """
    ai = ai or {"provider": ai_provider.OPENAI, "model": _model()}
    return await ai_provider.chat_json(ai, rp.system_prompt(f, guidance), rp.prompt_email(words), rp.SCHEMA)


def same_address(sender: Optional[str], on_record: Optional[str]) -> Optional[bool]:
    """Is the sender one of the account's email addresses? None when the sender is not given."""
    sender = (sender or "").strip().strip("<>").lower()
    if not sender:
        return None
    return sender in {e.strip().strip("<>").lower() for e in re.split(r"[;,\s]+", on_record or "") if e.strip()}


async def read(db: AsyncSession, account_id: int, body: str, entered_by: str, today: Optional[date] = None,
               from_email: Optional[str] = None) -> dict:
    """Read one reply and do what it asks for, within the rules.

    from_email is who sent it. It is never shown to the AI; it is only compared with
    the account's email, because only the customer on record can ask us to stop writing.
    """
    today = today or date.today()
    from_email = (from_email or "").strip()[:255] or None
    words = rp.own_words(body)
    if not words:
        raise CollectionsRuleViolation("There is no text from the customer in this email.")
    if len(words) > MAX_BODY:
        raise CollectionsRuleViolation("This email is too long to read here.")
    f, _ = await calls._facts(db, account_id, today)
    full = await tester_access.limit_reached(db, "reply", entered_by)
    if full:
        raise CollectionsRuleViolation(full)
    ai = await ai_provider.current(db)
    if ai["provider"] == ai_provider.OPENAI:
        ai["model"] = _model()
    guidance = await rulebook.guidance(db)
    await db.rollback()                         # do not hold the database while the AI reads
    try:
        form = await understand(words, f, ai, guidance)
    except Exception as e:
        logger.error("Reading a reply failed: %s", e)
        raise calls.CallProviderError("The AI could not read the email. Nothing was changed; try again.") from e
    on_record = (await db.execute(text("SELECT customer_email FROM collections_accounts WHERE id = :a"),
                                  {"a": account_id})).scalar()
    d = rp.decide(form, words, f, from_record=same_address(from_email, on_record))
    got, _ = await agent._gather(db, today, account_id=account_id)
    if got and pb.with_manager(got[0]) and d.template:
        # past the third letter only the manager writes to this customer
        d.template = None
        if d.outcome != "HANDOFF":
            d.outcome = "MANAGER"
        d.summary += " The manager has this account now (demand letter stage), so the agent drafts no answer."

    reply_id = (await db.execute(text("""
        INSERT INTO collections_replies
          (account_id, from_address, body, language, understood, outcome, summary, handoff_kind, stop_calls,
           stop_emails, entered_by, created_at)
        VALUES (:a, :fr, :b, :l, :u, :o, :s, :h, :c, :se, :by, UTC_TIMESTAMP())
    """), {"a": account_id, "fr": from_email, "b": words, "l": form.get("language") or "other", "u": json.dumps(form),
           "o": d.outcome, "s": d.summary, "h": d.handoff, "c": int(d.stop_calls), "se": int(d.stop_emails),
           "by": entered_by[:100]})).lastrowid
    await _write_timeline(
        db=db, account_id=account_id, actor_type=ActorType.LLM_AGENT, actor_name=AGENT_NAME,
        event_type=EventType.AGENT_ESCALATION if d.handoff else EventType.AGENT_NOTE,
        subject="Read the customer's email", body=f"Test reply. {d.summary}",
        metadata={"reply_id": reply_id, "outcome": d.outcome},
    )
    await db.commit()                           # kept even if a later step fails

    if d.promise:
        p = d.promise
        try:
            await agent.record_promise(
                db, account_id, date.fromisoformat(p["date"]), AGENT_NAME, route=p["route"], pay_now=p["pay_now"],
                note=p["reason"] or None, today=today, actor_type=ActorType.LLM_AGENT, by_email=True)
        except (CollectionsRuleViolation, CollectionsConflict) as e:
            await db.rollback()
            d.outcome, d.handoff, d.template = "HANDOFF", "UNSURE", None
            d.summary += f" It could not be saved: {e}"
            await db.execute(text("UPDATE collections_replies SET outcome = :o, handoff_kind = :h, summary = :s "
                                  "WHERE id = :i"), {"o": d.outcome, "h": d.handoff, "s": d.summary, "i": reply_id})
            await db.commit()

    if d.template:
        try:
            outbox_id = await _answer(db, account_id, d.template, today)
            await db.execute(text("UPDATE collections_replies SET outbox_id = :o WHERE id = :i"),
                             {"o": outbox_id, "i": reply_id})
        except (CollectionsRuleViolation, CollectionsConflict) as e:
            # what was agreed stays saved; a person has to write the answer
            await db.rollback()
            await db.execute(text("UPDATE collections_replies SET handoff_kind = COALESCE(handoff_kind, 'UNSURE'), "
                                  "summary = CONCAT(summary, :s) WHERE id = :i"),
                             {"s": f" The answer could not be drafted: {e}", "i": reply_id})
        await db.commit()
    await agent.redecide(db, account_id, today)
    return await get_reply(db, reply_id)


async def _answer(db: AsyncSession, account_id: int, template_key: str, today: date) -> int:
    """Draft the answer. One of the same kind already waiting is brought up to date instead."""
    waiting = (await db.execute(text(
        "SELECT id FROM collections_outbox WHERE account_id = :a AND template_key = :k AND status = 'NEEDS_REVIEW'"
    ), {"a": account_id, "k": template_key})).scalar()
    if waiting:
        return (await letters.refresh_draft(db, waiting, today))["id"]
    return (await letters.draft(db, account_id, AGENT_NAME, template_key, today, allow_auto=False))["id"]


# =============================================================================
# THE LIST
# =============================================================================

_SELECT = """
    SELECT r.*, a.customer_name, a.account_number, o.template_key, o.status AS answer_status
    FROM collections_replies r
    JOIN collections_accounts a ON a.id = r.account_id
    LEFT JOIN collections_outbox o ON o.id = r.outbox_id
"""


def _out(r) -> dict:
    t = lt.template(r["template_key"] or "")
    return {
        "id": r["id"], "account_id": r["account_id"], "customer_name": r["customer_name"],
        "account_number": r["account_number"], "body": r["body"],
        "language": cc.LANGUAGES.get(r["language"], "Another language"), "outcome": r["outcome"], "summary": r["summary"],
        "outbox_id": r["outbox_id"], "answer_name": t.name if t else None, "answer_status": r["answer_status"],
        "handoff": rp.HANDOFFS.get(r["handoff_kind"] or ""),
        "needs_person": bool(r["handoff_kind"] and not r["handled_at"]), "handled_by": r["handled_by"],
        "stop_emails": bool(r.get("stop_emails")),
        "created_at": r["created_at"].replace(tzinfo=timezone.utc).isoformat(),
    }


async def _get(db: AsyncSession, reply_id: int):
    r = (await db.execute(text(_SELECT + " WHERE r.id = :i"), {"i": reply_id})).mappings().first()
    if r is None:
        raise CollectionsNotFound(f"Reply {reply_id} not found")
    return r


async def get_reply(db: AsyncSession, reply_id: int) -> dict:
    return _out(await _get(db, reply_id))


async def list_replies(db: AsyncSession, limit: int = 100) -> dict:
    rows = (await db.execute(text(
        _SELECT + " ORDER BY (r.handoff_kind IS NOT NULL AND r.handled_at IS NULL) DESC, r.id DESC LIMIT :n"
    ), {"n": limit})).mappings().all()
    demo = (await db.execute(text(
        "SELECT id, account_number, customer_name, customer_email, total_due, track FROM collections_accounts "
        "WHERE account_number LIKE 'DEMO-%' AND is_paid = 0 AND total_due > 0 ORDER BY account_number"
    ))).mappings().all()
    return {"rows": [_out(r) for r in rows], "accounts": [{**a, "total_due": float(a["total_due"])} for a in demo]}


async def mark_handled(db: AsyncSession, reply_id: int, actor: str) -> dict:
    r = await _get(db, reply_id)
    if not r["handoff_kind"] or r["handled_at"]:
        raise CollectionsConflict("Nothing is open on this reply.")
    await db.execute(text("UPDATE collections_replies SET handled_at = UTC_TIMESTAMP(), handled_by = :by WHERE id = :i"),
                     {"by": actor[:100], "i": reply_id})
    await _write_timeline(
        db=db, account_id=r["account_id"], actor_type=ActorType.HUMAN, actor_name=actor,
        event_type=EventType.NOTE_ADDED, subject=f"Handled after the email: {rp.HANDOFFS[r['handoff_kind']]}",
        body=None, metadata={"reply_id": reply_id},
    )
    await db.flush()
    return await agent.redecide(db, r["account_id"])
