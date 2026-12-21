"""
Calls the collections agent makes itself.

For now only test calls in the browser: a person plays the customer, OpenAI
listens and thinks, and Cartesia or OpenAI's cheaper practice voice speaks. No phone is dialed, and only DEMO accounts can be called, because the
conversation goes to those providers. The rules are in utils/collections_call.py.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Optional

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import collections_agent as agent
from controllers.collections import (
    CollectionsConflict, CollectionsNotFound, CollectionsRuleViolation, _write_timeline,
)
from models.collections import ActorType, EventType
from utils import collections_call as cc
from utils import collections_playbook as pb
from utils import tester_access
from utils.collections_letters import company_settings
from utils.voice import cartesia, stt, tts
from controllers import collections_rules as rulebook

logger = logging.getLogger("uvicorn")

AGENT_NAME = "Call agent"
DEFAULT_MODEL = "gpt-4.1"
HEAR_MODEL = "gpt-4o-mini-transcribe"   # half the wait of gpt-4o-transcribe
MAX_ATTEMPTS = 3          # calls without reaching the customer before the step counts as tried
MAX_TURNS = 40            # what the customer says in one call
MAX_WORDS = 2000          # characters in one turn
_LONG_NUMBER = re.compile(r"\d(?:[ .\-]?\d){8,}")     # cards, bank accounts, SSN, phones
_BYE = re.compile(r"\b(goodbye|good-bye|bye|have a (good|great|nice) (day|evening|night|weekend)|"
                  r"adi[oó]s|hasta luego|que (tenga|pase) (un )?(buen|buena|excelente|lind[oa]) (d[ií]a|tarde|noche))\b", re.I)

_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=40,
                      http_client=DefaultAsyncHttpxClient(limits=httpx.Limits(keepalive_expiry=120)))
_background: set = set()

# Test calls say the same sentences again and again; each is only paid for once.
# Only DEMO accounts are called, so no customer data is in here.
_SOUNDS = Path(tempfile.gettempdir()) / "collections_test_call_voice"
_KEEP_SOUNDS = 200


class CallProviderError(Exception):
    """Speech-to-text or the AI failed. Nothing of the turn was saved."""


def voice_name() -> str:
    return "PREMIUM" if cartesia.is_configured() else "STANDARD"   # the page never sees which company speaks


def _saved_sound(words: str, lang: str, use_cartesia: bool, agent: str = cartesia.DEFAULT_AGENT) -> Path:
    who = f"{cartesia.voice_id(lang, agent)}|{cartesia.model()}" if use_cartesia else "openai"
    return _SOUNDS / (hashlib.sha256(f"{who}|{lang}|{words}".encode()).hexdigest() + ".pcm")


def _save_sound(path: Path, sound: bytes) -> None:
    try:
        _SOUNDS.mkdir(exist_ok=True)
        part = path.with_suffix(f".{os.urandom(4).hex()}")
        part.write_bytes(sound)
        part.replace(path)
        for old in sorted(_SOUNDS.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[_KEEP_SOUNDS:]:
            old.unlink(missing_ok=True)
    except OSError as e:
        logger.warning("Call voice could not be kept: %s", e)


async def speech(db: AsyncSession, call_id: int, filler: Optional[int] = None,
                 practice_voice: bool = False) -> AsyncIterator[bytes]:
    """The agent's last words as sound, sent on while the voice is still being made. Or one of cc.FILLERS.

    Only words already checked and stored are spoken. Another voice is never used silently.
    practice_voice saves Cartesia credits: OpenAI speaks instead.
    """
    row = (await db.execute(text("SELECT messages, state FROM collections_calls WHERE id = :i"), {"i": call_id})).first()
    if row is None:
        raise CollectionsNotFound(f"Call {call_id} not found")
    st = json.loads(row.state)
    lang, who = st.get("lang", "en"), _agent(st)
    words = cc.FILLERS[lang][filler] if filler is not None else next(
        m["content"] for m in reversed(json.loads(row.messages)) if m["role"] == "assistant")
    use_cartesia = cartesia.is_configured() and not practice_voice
    saved = _saved_sound(words, lang, use_cartesia, who)
    if saved.is_file():
        async def again():
            yield saved.read_bytes()
        return again()
    sound = cartesia.stream(words, lang, who) if use_cartesia else tts.stream(words)
    try:
        first = await anext(sound)      # an error must show before the answer starts
    except Exception as e:
        logger.error("Call voice failed: %s", e)
        raise CallProviderError((str(e) if isinstance(e, RuntimeError) else "The voice service did not answer.")[:300]) from e

    async def rest():
        got = [first]
        try:
            yield first
            async for chunk in sound:
                got.append(chunk)
                yield chunk
            _save_sound(saved, b"".join(got))       # only when it was heard to the end
        finally:
            await sound.aclose()    # hung up in the middle: give the connection back
    return rest()


async def _warm_up() -> None:
    """Open the connections while the greeting plays, so the first answer is not the slowest."""
    await asyncio.gather(stt.warm_up(), _client.models.retrieve(_model()), return_exceptions=True)


def _model() -> str:
    return os.getenv("COLLECTIONS_CALL_MODEL", "").strip() or DEFAULT_MODEL


# =============================================================================
# FACTS
# =============================================================================


def _agent(state: dict) -> str:
    who = state.get("agent") or cartesia.DEFAULT_AGENT
    return who if who in cartesia.AGENTS else cartesia.DEFAULT_AGENT


def _agent_name(agent: str) -> str:
    if agent != cartesia.DEFAULT_AGENT:
        return cartesia.AGENTS[agent]["name"]
    return os.getenv("COLLECTIONS_AGENT_NAME", "").strip() or cc.CallFacts.agent_name


async def _facts(db: AsyncSession, account_id: int, today: date,
                 speaker: str = cartesia.DEFAULT_AGENT) -> tuple[cc.CallFacts, str]:
    """What the agent may know, and the account's current step."""
    a = (await db.execute(text("""
        SELECT a.account_number, a.customer_name, a.premise_address, a.language, n.step_key
        FROM collections_accounts a LEFT JOIN collections_next_actions n ON n.account_id = a.id
        WHERE a.id = :a
    """), {"a": account_id})).mappings().first()
    if a is None:
        raise CollectionsNotFound(f"Account {account_id} not found")
    if not (a["account_number"] or "").startswith("DEMO-"):
        raise CollectionsRuleViolation("This works on DEMO accounts only for now: what the customer says goes to "
                                       "OpenAI and, on calls, Cartesia.")
    got, _ = await agent._gather(db, today, account_id=account_id)
    if not got:
        raise CollectionsConflict("Nothing is owed on this account.")
    f = got[0]
    co = company_settings()
    return cc.CallFacts(
        company=co["company_name"], customer_name=a["customer_name"] or "the customer", residential=f.residential,
        total_due=f.total_due, days_late=f.days_late, track=f.track, today=today,
        dnp_date=pb.dnp_date(f.track, f.state_code, f.days_late, today, today,
                             f.dnp_notice_sent_on, f.dnp_eligible_after),
        bounced=bool(f.last_bounce_on and (today - f.last_bounce_on).days <= 60), autopay=f.autopay,
        service_address=a["premise_address"] or "", pay_website=co["company_website"].removeprefix("www."),     # read aloud
        pay_phone=co["company_toll_free"] or co["company_phone"], pay_address=co["company_pay_address"],
        agent_name=_agent_name(speaker),
        language=a["language"] or "en",
        rules=await rulebook.guidance(db, calls=True),
    ), (a["step_key"] or "")


# =============================================================================
# THE CALL
# =============================================================================


async def start(db: AsyncSession, account_id: int, started_by: str, record_result: bool = True,
                today: Optional[date] = None, speaker: str = cartesia.DEFAULT_AGENT) -> dict:
    """speaker: who speaks, one of cartesia.AGENTS; the agent says that name."""
    today = today or date.today()
    if speaker not in cartesia.AGENTS:
        raise ValueError(f"Pick one of: {', '.join(cartesia.AGENTS)}")
    # a call whose window was closed: keep what was agreed, forget one nobody answered
    for old_id in (await db.execute(text(
        "SELECT id FROM collections_calls WHERE account_id = :a AND status = 'ACTIVE'"
    ), {"a": account_id})).scalars().all():
        old = await _get(db, old_id)
        if old["status"] != "ACTIVE":
            continue
        if old["state"]["verified"]:
            await _finish(db, old, today)
        else:
            await _close(db, old["id"], "NOT_REACHED", "The call was dropped before anyone was reached.", None)
            await db.commit()

    facts, step_key = await _facts(db, account_id, today, speaker)
    step = pb.step_by_key(step_key)
    # a practice call records nothing, so it does not matter which step the demo account is on
    if record_result and (step is None or step.channel != pb.CALL):
        raise CollectionsRuleViolation("This account's next step is not a call.")
    if record_result and (await db.execute(text("""
        SELECT 1 FROM collections_calls WHERE account_id = :a AND handoff_kind = 'STOP_CALLS'
          AND record_result = 1
        UNION ALL SELECT 1 FROM collections_replies WHERE account_id = :a AND stop_calls = 1 LIMIT 1
        """), {"a": account_id})).first():
        raise CollectionsRuleViolation("This customer asked us to stop calling. Use a letter or email instead.")

    full = await tester_access.limit_reached(db, "call", started_by)
    if full:
        raise CollectionsRuleViolation(full)

    hello = cc.opening(facts)
    res = await db.execute(text("""
        INSERT INTO collections_calls (account_id, step_key, is_test, record_result, started_by, status,
                                       state, messages, started_at)
        VALUES (:a, :s, 1, :r, :by, 'ACTIVE', :st, :m, UTC_TIMESTAMP())
    """), {"a": account_id, "s": step_key, "r": int(record_result), "by": started_by[:100],
           "st": json.dumps({**cc.new_state(facts.language), "agent": speaker}), "m": json.dumps([{"role": "assistant", "content": hello}])})
    call_id = res.lastrowid
    await db.commit()
    task = asyncio.create_task(_warm_up())
    _background.add(task)
    task.add_done_callback(_background.discard)
    state_code = (await db.execute(text("SELECT state_code FROM collections_accounts WHERE id = :a"),
                                   {"a": account_id})).scalar()
    return {"id": call_id, "reply": hello, "voice": voice_name(), "ended": False, "language": facts.language,
            "in_contact_hours": cc.may_call_now(state_code or "TX", datetime.now(timezone.utc))}


def _load(row) -> dict:
    c = dict(row)
    c["state"] = {**cc.new_state(), **json.loads(c["state"])}
    c["messages"] = json.loads(c["messages"])
    return c


async def _get(db: AsyncSession, call_id: int) -> dict:
    """The call, locked: two turns of one call never run at the same time."""
    row = (await db.execute(text("SELECT * FROM collections_calls WHERE id = :i FOR UPDATE"),
                            {"i": call_id})).mappings().first()
    if row is None:
        raise CollectionsNotFound(f"Call {call_id} not found")
    return _load(row)


def _clean(words: Optional[str]) -> str:
    return _LONG_NUMBER.sub("[number removed]", " ".join((words or "").split()))[:MAX_WORDS]


# the customer is close to the microphone; a TV or people talking in the room are not the call
HEAR_HINT = ("A phone call with a customer about an electricity bill, in English or Spanish. Write only what the "
             "main speaker near the microphone says; leave out background voices, TV and noise.")


def _other_script(words: str) -> bool:
    """Letters that cannot be English or Spanish (Urdu, Hindi, Chinese...): usually noise or an accent misheard."""
    return any(ch.isalpha() and ord(ch) > 0x24F for ch in words)


async def hear(db: AsyncSession, call_id: int, audio: bytes, filename: str) -> dict:
    """What the customer said so far, as text. Changes nothing: they may only be pausing and go on."""
    row = (await db.execute(text("SELECT status, state FROM collections_calls WHERE id = :i"), {"i": call_id})).first()
    if row is None:
        raise CollectionsNotFound(f"Call {call_id} not found")
    if row.status != "ACTIVE":
        raise CollectionsConflict("This call has ended.")
    try:
        # the language is found each time, so a caller can switch to Spanish; one heard in another script is
        # read again in the call's language
        words = await stt.transcribe(audio, filename, HEAR_MODEL, language=None, prompt=HEAR_HINT)
        if _other_script(words):
            words = await stt.transcribe(audio, filename, HEAR_MODEL, language=json.loads(row.state).get("lang", "en"),
                                         prompt=HEAR_HINT)
        return {"words": _clean(words)}
    except Exception as e:
        logger.error("Call speech-to-text failed: %s", e)
        raise CallProviderError("The speech could not be read. Say it again.") from e


async def turn(db: AsyncSession, call_id: int, words: str, today: Optional[date] = None) -> dict:
    """The customer finished saying something; the agent answers."""
    today = today or date.today()
    words = _clean(words)
    if not words:
        return {"id": call_id, "heard": "", "reply": None, "ended": False}

    call = await _get(db, call_id)
    if call["status"] != "ACTIVE":
        raise CollectionsConflict("This call has ended.")
    facts, _ = await _facts(db, call["account_id"], today, _agent(call["state"]))
    call["messages"].append({"role": "user", "content": words})
    try:
        reply = await _think(facts, call["state"], call["messages"])
    except Exception as e:
        await db.rollback()
        logger.error("Call AI failed: %s", e)
        raise CallProviderError("The AI did not answer. Say it again.") from e
    call["messages"].append({"role": "assistant", "content": reply})
    if sum(m["role"] == "user" for m in call["messages"]) >= MAX_TURNS and not call["state"]["end"]:
        call["state"]["end"] = "FINISHED"

    await db.execute(text("UPDATE collections_calls SET state = :s, messages = :m WHERE id = :i"),
                     {"s": json.dumps(call["state"]), "m": json.dumps(call["messages"]), "i": call_id})
    result = await _finish(db, call, today) if call["state"]["end"] else None
    await db.commit()
    return {"id": call_id, "heard": words, "reply": reply, "ended": bool(call["state"]["end"]), "result": result,
            "voice": voice_name(), "language": call["state"]["lang"]}


def _so_far(state: dict) -> str:
    """What is already saved: tool calls of earlier turns are not in the conversation."""
    saved = {k: state[k] for k in ("promise", "paid", "billing") if state[k]}
    return f"\nAlready saved on this call: {json.dumps(saved)}. Do not save it again unless it changes." if saved else ""


async def _think(f: cc.CallFacts, state: dict, messages: list[dict]) -> str:
    """One answer. The AI can use its tools first; every answer is checked before it is spoken."""
    said = [m["content"] for m in messages if m["role"] == "user"]
    state["lang"] = cc.wanted_language(said[-1]) or state["lang"]
    f = replace(f, language=state["lang"])
    if len(said) == 1 and not state["verified"] and cc.plain_yes(cc.without_language_request(said[0]), f):
        cc.run_tool("confirm_identity", {}, state, f)
        return cc.first_ask(f, state["lang"])
    work = [dict(m) for m in messages]
    tries = 0
    for _ in range(8):
        r = await _client.chat.completions.create(
            model=_model(),
            messages=[{"role": "system", "content": cc.system_prompt(f, state) + _so_far(state)}, *work],
            tools=cc.tools(state), temperature=0.3, max_completion_tokens=300,
        )
        m = r.choices[0].message
        if m.tool_calls:
            work.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": t.id, "type": "function", "function": {"name": t.function.name, "arguments": t.function.arguments}}
                for t in m.tool_calls]})
            for t in m.tool_calls:
                try:
                    args = json.loads(t.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                out = cc.run_tool(t.function.name, args if isinstance(args, dict) else {}, state, f)
                if out.goodbye:
                    bad = cc.check_reply(out.goodbye, f, state, said)
                    return cc.with_way_to_pay(cc.FALLBACK[state["lang"]]["bye"] if bad else out.goodbye, f, state)
                work.append({"role": "tool", "tool_call_id": t.id, "content": out.tell_ai})
            # what comes next is fixed in the two most common cases, so do not make them wait for the AI again
            used = [t.function.name for t in m.tool_calls if t.function.name != "switch_language"]
            if used == ["confirm_identity"] and cc.only_confirmed(said[-1], state["lang"]):
                return cc.first_ask(f, state["lang"])
            if used == ["save_promise"] and cc.only_a_date(said[-1], state):
                return cc.confirm_date(f, state)
            continue
        reply = " ".join((m.content or "").split())
        wrong = cc.check_reply(reply, f, state, said) if reply else "Say something to the customer."
        if not wrong and state["verified"] and _BYE.search(reply) and "?" not in reply:
            # it said goodbye without hanging up: same checks as end_call
            out = cc.run_tool("end_call", {"reason": "FINISHED", "goodbye": reply}, state, f)
            if out.goodbye:
                return cc.with_way_to_pay(reply, f, state)
            work += [{"role": "assistant", "content": reply},
                     {"role": "system", "content": f"That was not spoken to the customer. {out.tell_ai}"}]
            continue
        if not wrong:
            return reply
        tries += 1
        if tries > 2:
            break
        work += [{"role": "assistant", "content": reply or "..."},
                 {"role": "system", "content": f"That was not spoken to the customer. {wrong}"}]

    if not state["verified"]:
        return cc.FALLBACK[state["lang"]]["before"]
    state["handoff"] = {"kind": "UNSURE", "text": "The agent could not find a safe answer."}
    state["end"] = "HANDOFF"
    return cc.FALLBACK[state["lang"]]["after"]


async def end(db: AsyncSession, call_id: int, today: Optional[date] = None) -> dict:
    """Someone hung up. Whatever was agreed before that is kept."""
    call = await _get(db, call_id)
    result = await _finish(db, call, today or date.today()) if call["status"] == "ACTIVE" else None
    await db.commit()
    return {"id": call_id, "ended": True, "result": result or {
        "outcome": call["outcome"], "summary": call["summary"], "next": None}}


# =============================================================================
# THE RESULT
# =============================================================================


async def _close(db: AsyncSession, call_id: int, outcome: str, summary: str, handoff: Optional[str]) -> None:
    await db.execute(text("""
        UPDATE collections_calls SET status = 'ENDED', outcome = :o, summary = :s, handoff_kind = :h,
               ended_at = UTC_TIMESTAMP() WHERE id = :i
    """), {"o": outcome, "s": summary, "h": handoff, "i": call_id})


async def _finish(db: AsyncSession, call: dict, today: date) -> dict:
    """Close the call and record it on the account, the way a person would."""
    state, account_id = call["state"], call["account_id"]
    facts, step_now = await _facts(db, account_id, today, _agent(state))
    outcome, handoff, note = cc.outcome(state), cc.handoff_kind(state), cc.summary(state, facts)
    await _close(db, call["id"], outcome, note, handoff)
    if not call["record_result"]:
        await db.commit()
        return {"outcome": outcome, "summary": note, "next": None, "recorded": False}

    if state["verified"] and state["lang"] != facts.language:     # the next call opens in it
        await db.execute(text("UPDATE collections_accounts SET language = :l WHERE id = :a"),
                         {"l": state["lang"], "a": account_id})
    who = {"actor": AGENT_NAME, "today": today, "actor_type": ActorType.LLM_AGENT}
    nxt, recorded = None, False
    if outcome == "PROMISED":
        p = state["promise"]
        try:
            nxt = await agent.record_promise(db, account_id, date.fromisoformat(p["date"]), route=p["route"],
                                             pay_now=p["pay_now"], note=f"Test call. {note}", **who)
            recorded = True
        except (CollectionsRuleViolation, CollectionsConflict) as e:
            note += f" The promise could not be saved: {e}"
            await _close(db, call["id"], "HANDOFF", note, "UNSURE")
            outcome = "HANDOFF"

    if not recorded:
        reached = state["verified"]
        tries = 0 if reached else (await db.execute(text("""
            SELECT COUNT(*) FROM collections_calls WHERE account_id = :a AND step_key = :s AND record_result = 1
              AND status = 'ENDED' AND outcome IN ('NOT_REACHED', 'WRONG_NUMBER', 'HANDOFF')
              AND started_at > UTC_TIMESTAMP() - INTERVAL 14 DAY
        """), {"a": account_id, "s": call["step_key"]})).scalar()
        # a wrong number or a request to stop: calling again makes no sense
        enough = reached or handoff is not None or tries >= MAX_ATTEMPTS
        if enough and step_now == call["step_key"]:
            nxt = await agent.complete_step(db, account_id, step_now, "DONE" if reached else "NO_ANSWER",
                                            note=f"Test call. {note}", **who)
        else:
            if not enough:
                note += f" Attempt {tries} of {MAX_ATTEMPTS}: it calls again."
                await _close(db, call["id"], outcome, note, handoff)
            await _write_timeline(
                db=db, account_id=account_id, actor_type=ActorType.LLM_AGENT, actor_name=AGENT_NAME,
                event_type=EventType.CALL_MADE if reached else EventType.CALL_ATTEMPTED,
                subject="Call" if reached else "Call: not reached", body=f"Test call. {note}",
                metadata={"call_id": call["id"], "outcome": outcome},
            )
            await db.flush()
            nxt = await agent.redecide(db, account_id, today)
    return {"outcome": outcome, "summary": note, "recorded": True, "next": (nxt or {}).get("next")}


# =============================================================================
# THE LIST
# =============================================================================


async def list_calls(db: AsyncSession, limit: int = 100) -> dict:
    rows = (await db.execute(text("""
        SELECT c.*, a.customer_name, a.account_number
        FROM collections_calls c JOIN collections_accounts a ON a.id = c.account_id
        ORDER BY (c.handoff_kind IS NOT NULL AND c.handled_at IS NULL AND c.record_result = 1) DESC, c.id DESC
        LIMIT :n
    """), {"n": limit})).mappings().all()
    out = []
    for r in rows:
        step = pb.step_by_key(r["step_key"])
        out.append({
            "id": r["id"], "account_id": r["account_id"], "customer_name": r["customer_name"],
            "account_number": r["account_number"], "step_label": step.label if step else r["step_key"],
            "status": r["status"], "outcome": r["outcome"], "summary": r["summary"],
            "record_result": bool(r["record_result"]),
            "language": cc.LANGUAGES[json.loads(r["state"]).get("lang", "en")], "messages": json.loads(r["messages"]),
            "handoff": cc.HANDOFFS.get(r["handoff_kind"] or ""),
            "needs_person": bool(r["handoff_kind"] and r["record_result"] and not r["handled_at"]),
            "handled_by": r["handled_by"],
            "started_at": r["started_at"].replace(tzinfo=timezone.utc).isoformat(),
        })
    return {"rows": out, "voice": voice_name()}


async def mark_handled(db: AsyncSession, call_id: int, actor: str) -> dict:
    call = await _get(db, call_id)
    if not call["handoff_kind"] or call["handled_at"]:
        raise CollectionsConflict("Nothing is open on this call.")
    await db.execute(text("UPDATE collections_calls SET handled_at = UTC_TIMESTAMP(), handled_by = :by WHERE id = :i"),
                     {"by": actor[:100], "i": call_id})
    await _write_timeline(
        db=db, account_id=call["account_id"], actor_type=ActorType.HUMAN, actor_name=actor,
        event_type=EventType.NOTE_ADDED, subject=f"Handled after the call: {cc.HANDOFFS[call['handoff_kind']]}",
        body=None, metadata={"call_id": call_id},
    )
    await db.flush()
    return await agent.redecide(db, call["account_id"])
