"""Run one practice situation on a made-up (DEMO) account.

Nothing is saved: no call or reply rows, no promises, no letters, no timeline.
The agent thinks exactly as it would for real: the same instructions, the same
approved rules, the same checks on what it says. Calls use OpenAI, as test calls
do (DEMO accounts only); emails use the AI picked on the Rulebook page.
"""
from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import collections_calls as calls
from controllers import collections_replies as replies
from controllers import collections_rules as rulebook
from controllers.collections import CollectionsNotFound, CollectionsRuleViolation
from utils import ai_provider
from utils import collections_bench as bench
from utils import collections_call as cc
from utils import collections_reply as rp

logger = logging.getLogger(__name__)

# The result line for an email: short, since the agent's line already gives the detail.
_EMAIL_OUTCOME = {"PROMISED": "Promise saved", "PLAN": "Payment plan asked for", "MANAGER": "Sent to a manager",
                  "ANSWERED": "Answered", "HANDOFF": "Given to a person", "NOTHING": "Nothing to do"}

_TEMPLATE_WORDS = {
    "REPLY_PAID": "'we are checking your payment'", "REPLY_OPTIONS": "'full payment or a payment plan'",
    "REPLY_BILLING": "'your bill question went to our team'", "REPLY_PERSON": "'a person will contact you'",
    "REPLY_MANAGER": "'a manager will decide on your date'", "PROMISE_CONFIRM": "the promise confirmation",
    "PAYMENT_ARRANGEMENT": "the payment plan letter",
}


async def _account(db: AsyncSession, today: date) -> tuple[int, cc.CallFacts]:
    """A demo account that is behind and has a disconnect date ahead, so every situation fits."""
    ids = (await db.execute(text("""
        SELECT id FROM collections_accounts WHERE account_number LIKE 'DEMO-%' AND track = 'ACTIVE' ORDER BY id
    """))).scalars().all()
    fallback = None
    for i in ids:
        try:
            f, _ = await calls._facts(db, i, today)
        except (CollectionsNotFound, ValueError):
            continue
        if f.dnp_date and f.dnp_date > today + timedelta(days=1):
            return i, f
        fallback = fallback or (i, f)
    if fallback:
        return fallback
    raise CollectionsRuleViolation("No demo account with a balance to practise on. Load the demo accounts first.")


async def run(db: AsyncSession, key: str, today: Optional[date] = None) -> dict:
    s = bench.BY_KEY.get(key)
    if s is None:
        raise CollectionsNotFound("No such practice situation")
    today = today or date.today()
    _, f = await _account(db, today)
    f = replace(f, customer_name="Sam Practice", language="en")
    result = await (_email(db, s, f) if s.channel == bench.EMAIL else _call(s, f))
    checks = bench.grade(s, result)
    return {"key": s.key, "channel": s.channel, "title": s.title, "good": s.good, "messages": result["messages"],
            "outcome": result.get("outcome_words", ""), "checks": checks,
            "passed": all(c["ok"] for c in checks if c["must"]),
            "hints_missed": sum(1 for c in checks if not c["must"] and not c["ok"])}


async def _email(db: AsyncSession, s: bench.Situation, f: cc.CallFacts) -> dict:
    words = bench.fill(s.says[0], f)
    ai = await ai_provider.current(db)
    if ai["provider"] == ai_provider.OPENAI:
        ai["model"] = replies._model()
    guidance = await rulebook.guidance(db)
    await db.rollback()                         # do not hold the database while the AI reads
    try:
        form = await replies.understand(words, f, ai, guidance)
    except Exception as e:
        logger.error("Practice email failed: %s", e)
        raise calls.CallProviderError("The AI could not read the email. Try again.") from e
    finally:
        await ai_provider.release(ai)
    d = rp.decide(form, words, f, from_record=None)
    answer = f" It would draft {_TEMPLATE_WORDS.get(d.template, d.template)}." if d.template else " Nothing would be drafted."
    decided = f"{d.summary}{answer}"
    return {"outcome": d.outcome, "handoff": d.handoff, "promise": d.promise,
            "messages": [{"role": "user", "content": words}, {"role": "assistant", "content": decided}],
            "outcome_words": _EMAIL_OUTCOME.get(d.outcome, d.outcome) + (f" ({d.handoff.replace('_', ' ').lower()})" if d.handoff else "")}


async def _call(s: bench.Situation, f: cc.CallFacts) -> dict:
    state = cc.new_state(f.language)
    messages = [{"role": "assistant", "content": cc.opening(f)}]
    for line in s.says:
        if state["end"]:
            break
        messages.append({"role": "user", "content": bench.fill(line, f)})
        try:
            reply = await calls._think(f, state, messages)
        except Exception as e:
            logger.error("Practice call failed: %s", e)
            raise calls.CallProviderError("The AI did not answer. Try again.") from e
        messages.append({"role": "assistant", "content": reply})
    handoff = (state.get("handoff") or {}).get("kind")
    parts = []
    if state["promise"]:
        p = state["promise"]
        parts.append({"PLAN": "Payment plan saved", "APPROVAL": "Sent to a manager"}.get(p["route"], "Promise saved")
                     + f" for {p['date']}")
    if state["paid"]:
        parts.append("Payment noted for checking")
    if state["billing"]:
        parts.append("Bill question noted for Operations")
    if handoff:
        parts.append(cc.HANDOFFS.get(handoff, handoff))
    parts.append("Call ended" if state["end"] else "Customer stopped talking (the call was still open)")
    return {"messages": messages, "verified": state["verified"], "promise": state["promise"], "paid": state["paid"],
            "billing": state["billing"], "handoff": handoff, "lang": state["lang"], "end": state["end"],
            "outcome_words": ". ".join(parts) + "."}
