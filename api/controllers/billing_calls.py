"""
Billing calls the billing agent answers.

For now only test calls in the browser: a person plays the customer calling
about their bill, OpenAI listens and thinks, and Cartesia (or OpenAI's cheaper
practice voice) speaks. No phone line is used, and only DEMO customers can be
called about, because the conversation goes to those providers.

The rules of the call are in utils/billing_call.py. What a caller asks for is
saved in billing_call_requests for a person; nothing on a bill or a customer
changes because of a call.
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
from decimal import Decimal
from pathlib import Path
from typing import AsyncIterator, Optional

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import bill_delivery, bill_pdf
from controllers import billing_agent_rules as rulebook
from utils import billing_call as bc
from utils.collections_call import LANGUAGES, wanted_language
from utils.voice import cartesia, stt, tts

logger = logging.getLogger("uvicorn")

DEFAULT_MODEL = "gpt-4.1"
HEAR_MODEL = "gpt-4o-mini-transcribe"
MAX_TURNS = 40
MAX_WORDS = 2000
BILLED = ("posted", "sent", "paid")
_LONG_NUMBER = re.compile(r"\d(?:[ .\-]?\d){8,}")     # cards, bank accounts, SSN, phones
_BYE = re.compile(r"\b(goodbye|good-bye|bye|have a (good|great|nice) (day|evening|night|weekend)|"
                  r"adi[oó]s|hasta luego)\b", re.I)
HEAR_HINT = ("A customer calling an electricity company about their bill, in English or Spanish. Write only what the "
             "main speaker near the microphone says; write numbers and customer IDs as digits and letters.")

_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=40,
                      http_client=DefaultAsyncHttpxClient(limits=httpx.Limits(keepalive_expiry=120)))
_background: set = set()
_SOUNDS = Path(tempfile.gettempdir()) / "billing_test_call_voice"     # DEMO calls only: no customer data
_KEEP_SOUNDS = 200

REQUEST_KINDS = ("DISPUTE", "RESEND", "DELIVERY")
OUTCOMES = {"EXPLAINED": "Bill explained", "REQUESTED": "Request taken", "HANDOFF": "Colleague to call back",
            "ID_NOT_CONFIRMED": "Customer ID not confirmed", "NOT_VERIFIED": "Caller not confirmed"}


class CallError(Exception):
    """The call cannot do what was asked (wrong customer, call ended...)."""


class NotFound(Exception):
    pass


class CallProviderError(Exception):
    """Speech-to-text, the AI or the voice failed. Nothing of the turn was saved."""


def voice_name() -> str:
    return "PREMIUM" if cartesia.is_configured() else "STANDARD"


def _model() -> str:
    return (os.getenv("BILLING_CALL_MODEL", "").strip() or os.getenv("COLLECTIONS_CALL_MODEL", "").strip()
            or DEFAULT_MODEL)


def _agent(state: dict) -> str:
    who = state.get("agent") or cartesia.DEFAULT_AGENT
    return who if who in cartesia.AGENTS else cartesia.DEFAULT_AGENT


def _agent_name(agent: str) -> str:
    if agent != cartesia.DEFAULT_AGENT:
        return cartesia.AGENTS[agent]["name"]
    return os.getenv("BILLING_AGENT_NAME", "").strip() or cartesia.AGENTS[agent]["name"]


# =============================================================================
# FACTS: the customer's latest bill, nothing else
# =============================================================================


def _day(v) -> Optional[date]:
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


async def latest_bill(db: AsyncSession, customer_id: str) -> int:
    customer_id = (customer_id or "").strip()
    if not customer_id.startswith("DEMO-"):
        raise CallError("This works on DEMO customers only for now: what the caller says goes to OpenAI and Cartesia.")
    inv = (await db.execute(text(
        "SELECT id FROM invoices WHERE account_number = :c AND status IN ('posted', 'sent', 'paid')"
        " ORDER BY invoice_date DESC, id DESC LIMIT 1"), {"c": customer_id})).scalar()
    if inv is None:
        raise NotFound("This customer has no posted bill yet.")
    return int(inv)


async def _facts(db: AsyncSession, invoice_id: int, today: date, speaker: str) -> bc.BillFacts:
    d = await bill_pdf.bill_data(db, invoice_id)
    inv, period, c, bal, co = d["invoice"], d["period"], d["contract"] or {}, d["balance"], d["company"]
    if not str(inv.get("account_number") or "").startswith("DEMO-"):
        raise CallError("This works on DEMO customers only for now.")
    mode = (await bill_delivery._with_modes(db, [{"account_number": inv["account_number"],
                                                  "bill_mode": inv.get("bill_mode")}]))[0].get("mode")
    sections = bill_pdf.charge_sections(d)
    charges = tuple((label, Decimal(str(a))) for part in ("electric", "tdsp", "taxes")
                    for label, a in sections.get(part, []))
    sent = [x for x in (_day(inv.get("emailed_at")), _day(inv.get("mailed_at"))) if x]
    address = " ".join(x for x in (c.get("premise_address"), c.get("premise_city")) if x)
    return bc.BillFacts(
        company=co["brand"] or "the company", customer_name=bill_pdf._customer_name(c) or "the customer",
        customer_id=str(inv["account_number"]), residential=(c.get("cust_type") or "").lower() not in ("business", "commercial", "master"),
        service_address=address, bill_number=str(inv.get("invoice_number") or ""),
        bill_date=_day(inv.get("invoice_date")), due_date=_day(inv.get("due_date")),
        service_start=_day(period.get("service_start")), service_end=_day(period.get("service_end")),
        usage_kwh=Decimal(str(period["usage_kwh"])) if period.get("usage_kwh") is not None else None,
        previous_balance=bal["previous_balance"], payments=bal["payments_total"], adjustments=bal["adjustments_total"],
        current_charges=bal["current_charges"], amount_due=bal["amount_due"],
        amount_after_due=d.get("amount_after_due"), charges=charges, delivery=mode,
        sent_on=max(sent) if sent else None, company_phone=co.get("phone") or "",
        company_website=(co.get("website") or "").removeprefix("https://").removeprefix("www."),
        agent_name=_agent_name(speaker), language="en", today=today, rules=await rulebook.guidance(db),
    )


# =============================================================================
# THE CALL
# =============================================================================


def _load(row) -> dict:
    c = dict(row)
    c["state"] = {**bc.new_state(), **json.loads(c["state"])}
    c["messages"] = json.loads(c["messages"])
    return c


async def _get(db: AsyncSession, call_id: int, lock: bool = True) -> dict:
    row = (await db.execute(text("SELECT * FROM billing_calls WHERE id = :i" + (" FOR UPDATE" if lock else "")),
                            {"i": call_id})).mappings().first()
    if row is None:
        raise NotFound(f"Call {call_id} not found")
    return _load(row)


def _clean(words: Optional[str], customer_id: str = "") -> str:
    """Long numbers (cards, bank accounts) are taken out; the customer ID they were asked for stays."""
    want = re.sub(r"\D", "", customer_id)
    keep = lambda m: m.group(0) if want and re.sub(r"\D", "", m.group(0)) == want else "[number removed]"  # noqa: E731
    return _LONG_NUMBER.sub(keep, " ".join((words or "").split()))[:MAX_WORDS]


async def start(db: AsyncSession, customer_id: str, started_by: str, today: Optional[date] = None,
                speaker: str = cartesia.DEFAULT_AGENT) -> dict:
    """A test call: the person on the page plays a DEMO customer calling about their latest bill."""
    today = today or date.today()
    if speaker not in cartesia.AGENTS:
        raise CallError(f"Pick one of: {', '.join(cartesia.AGENTS)}")
    invoice_id = await latest_bill(db, customer_id)
    facts = await _facts(db, invoice_id, today, speaker)
    hello = bc.opening(facts)
    res = await db.execute(text("""
        INSERT INTO billing_calls (customer_id, invoice_id, is_test, started_by, status, state, messages, started_at)
        VALUES (:c, :inv, 1, :by, 'ACTIVE', :st, :m, UTC_TIMESTAMP())
    """), {"c": facts.customer_id, "inv": invoice_id, "by": started_by[:100],
           "st": json.dumps({**bc.new_state(facts.language), "agent": speaker}),
           "m": json.dumps([{"role": "assistant", "content": hello}])})
    call_id = res.lastrowid
    await db.commit()
    task = asyncio.create_task(_warm_up())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"id": call_id, "reply": hello, "voice": voice_name(), "ended": False, "language": facts.language}


async def _warm_up() -> None:
    await asyncio.gather(stt.warm_up(), _client.models.retrieve(_model()), return_exceptions=True)


async def hear(db: AsyncSession, call_id: int, audio: bytes, filename: str) -> dict:
    """What the caller said so far, as text. Changes nothing."""
    call = await _get(db, call_id, lock=False)
    if call["status"] != "ACTIVE":
        raise CallError("This call has ended.")
    try:
        words = await stt.transcribe(audio, filename, HEAR_MODEL, language=None, prompt=HEAR_HINT)
        if any(ch.isalpha() and ord(ch) > 0x24F for ch in words):
            words = await stt.transcribe(audio, filename, HEAR_MODEL, language=call["state"]["lang"], prompt=HEAR_HINT)
    except Exception as e:
        logger.error("Billing call speech-to-text failed: %s", type(e).__name__)
        raise CallProviderError("The speech could not be read. Say it again.") from e
    return {"words": _clean(words, call["customer_id"])}


async def turn(db: AsyncSession, call_id: int, words: str, today: Optional[date] = None) -> dict:
    """The caller finished saying something; the agent answers."""
    today = today or date.today()
    call = await _get(db, call_id)
    words = _clean(words, call["customer_id"])
    if not words:
        await db.rollback()
        return {"id": call_id, "heard": "", "reply": None, "ended": False}
    if call["status"] != "ACTIVE":
        await db.rollback()
        raise CallError("This call has ended.")
    facts = await _facts(db, call["invoice_id"], today, _agent(call["state"]))
    call["messages"].append({"role": "user", "content": words})
    try:
        reply = await think(facts, call["state"], call["messages"])
    except Exception as e:
        await db.rollback()
        logger.error("Billing call AI failed: %s", type(e).__name__)
        raise CallProviderError("The AI did not answer. Say it again.") from e
    call["messages"].append({"role": "assistant", "content": reply})
    if sum(m["role"] == "user" for m in call["messages"]) >= MAX_TURNS and not call["state"]["end"]:
        call["state"]["end"] = "FINISHED"
    await db.execute(text("UPDATE billing_calls SET state = :s, messages = :m WHERE id = :i"),
                     {"s": json.dumps(call["state"]), "m": json.dumps(call["messages"]), "i": call_id})
    result = await _finish(db, call) if call["state"]["end"] else None
    await db.commit()
    return {"id": call_id, "heard": words, "reply": reply, "ended": bool(call["state"]["end"]), "result": result,
            "voice": voice_name(), "language": call["state"]["lang"]}


async def think(f: bc.BillFacts, state: dict, messages: list[dict]) -> str:
    """One answer. The AI may use its tools first; every answer is checked by code before it is spoken."""
    said = [m["content"] for m in messages if m["role"] == "user"]
    state["lang"] = wanted_language(said[-1]) or state["lang"]
    f = replace(f, language=state["lang"])
    work = [dict(m) for m in messages]
    tries = 0
    for _ in range(8):
        r = await _client.chat.completions.create(
            model=_model(), messages=[{"role": "system", "content": bc.system_prompt(f, state)}, *work],
            tools=bc.tools(state), temperature=0.3, max_completion_tokens=300)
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
                was = (state["verified"], state["id_ok"])
                out = bc.run_tool(t.function.name, args if isinstance(args, dict) else {}, state, f, said[-1])
                if out.goodbye:
                    bad = bc.check_reply(out.goodbye, f, state, said)
                    return bc.FALLBACK[state["lang"]]["bye"] if bad else out.goodbye
                # the next words are fixed when a check just passed: no second wait for the AI
                if not was[0] and state["verified"] and len(m.tool_calls) == 1:
                    return bc.ask_id(state["lang"])
                if not was[1] and state["id_ok"] and len(m.tool_calls) == 1:
                    return bc.id_confirmed(f, state["lang"])
                work.append({"role": "tool", "tool_call_id": t.id, "content": out.tell_ai})
            continue
        reply = " ".join((m.content or "").split())
        wrong = bc.check_reply(reply, f, state, said) if reply else "Say something to the caller."
        if not wrong and state["id_ok"] and _BYE.search(reply) and "?" not in reply:
            state["end"] = "FINISHED"
            return reply
        if not wrong:
            return reply
        tries += 1
        if tries > 2:
            break
        work += [{"role": "assistant", "content": reply or "..."},
                 {"role": "system", "content": f"That was not spoken to the caller. {wrong}"}]
    if not state["verified"]:
        return bc.FALLBACK[state["lang"]]["before"]
    state["handoff"] = {"kind": "UNSURE", "text": "The agent could not find a safe answer."}
    state["end"] = "HANDOFF"
    return bc.FALLBACK[state["lang"]]["after"]


async def end(db: AsyncSession, call_id: int) -> dict:
    """Someone hung up. Whatever was taken down before that is kept."""
    call = await _get(db, call_id)
    result = await _finish(db, call) if call["status"] == "ACTIVE" else None
    await db.commit()
    return {"id": call_id, "ended": True, "result": result or {"outcome": call["outcome"], "summary": call["summary"]}}


async def _finish(db: AsyncSession, call: dict) -> dict:
    state = call["state"]
    outcome, note = bc.outcome(state), bc.summary(state)
    kind = (state["handoff"] or {}).get("kind")
    await db.execute(text("""
        UPDATE billing_calls SET status = 'ENDED', outcome = :o, summary = :s, handoff_kind = :h,
               ended_at = UTC_TIMESTAMP() WHERE id = :i
    """), {"o": outcome, "s": note, "h": kind, "i": call["id"]})
    if state["id_ok"]:      # only a confirmed caller's requests reach a person
        for r in state["requests"]:
            await db.execute(text("""
                INSERT INTO billing_call_requests (call_id, kind, customer_id, invoice_id, details)
                VALUES (:c, :k, :cust, :inv, :d)
            """), {"c": call["id"], "k": r["kind"], "cust": call["customer_id"], "inv": call["invoice_id"],
                   "d": r["details"][:2000]})
    return {"outcome": outcome, "summary": note, "requests": len(state["requests"]) if state["id_ok"] else 0}


async def speech(db: AsyncSession, call_id: int, filler: Optional[int] = None,
                 practice_voice: bool = False) -> AsyncIterator[bytes]:
    """The agent's last checked words as sound, streamed while the voice is made. Or one of bc.FILLERS."""
    call = await _get(db, call_id, lock=False)
    lang, who = call["state"]["lang"], _agent(call["state"])
    if filler is not None:
        if not 0 <= filler < len(bc.FILLERS[lang]):
            raise CallError("No such filler")
        words = bc.FILLERS[lang][filler]
    else:
        words = next(m["content"] for m in reversed(call["messages"]) if m["role"] == "assistant")
    use_cartesia = cartesia.is_configured() and not practice_voice
    voice = f"{cartesia.voice_id(lang, who)}|{cartesia.model()}" if use_cartesia else "openai"
    saved = _SOUNDS / (hashlib.sha256(f"{voice}|{lang}|{words}".encode()).hexdigest() + ".pcm")
    if saved.is_file():
        async def again():
            yield saved.read_bytes()
        return again()
    sound = cartesia.stream(words, lang, who) if use_cartesia else tts.stream(words)
    try:
        first = await anext(sound)
    except Exception as e:
        logger.error("Billing call voice failed: %s", type(e).__name__)
        raise CallProviderError("The voice service did not answer.") from e

    async def rest():
        got = [first]
        try:
            yield first
            async for chunk in sound:
                got.append(chunk)
                yield chunk
            _keep(saved, b"".join(got))
        finally:
            await sound.aclose()
    return rest()


def _keep(path: Path, sound: bytes) -> None:
    try:
        _SOUNDS.mkdir(exist_ok=True)
        part = path.with_suffix(f".{os.urandom(4).hex()}")
        part.write_bytes(sound)
        part.replace(path)
        for old in sorted(_SOUNDS.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[_KEEP_SOUNDS:]:
            old.unlink(missing_ok=True)
    except OSError as e:
        logger.warning("Billing call voice could not be kept: %s", e)


# =============================================================================
# THE CALLS PAGE
# =============================================================================


def _iso(v) -> Optional[str]:
    return v.replace(tzinfo=timezone.utc).isoformat() if v else None


async def list_calls(db: AsyncSession, limit: int = 100) -> dict:
    rows = (await db.execute(text("""
        SELECT * FROM billing_calls
        ORDER BY (handoff_kind IS NOT NULL AND handled_at IS NULL) DESC, id DESC LIMIT :n
    """), {"n": limit})).mappings().all()
    calls = [{
        "id": r["id"], "customer_id": r["customer_id"], "invoice_id": r["invoice_id"], "status": r["status"],
        "outcome": r["outcome"], "outcome_label": OUTCOMES.get(r["outcome"] or "", r["outcome"]),
        "summary": r["summary"], "language": LANGUAGES[json.loads(r["state"]).get("lang", "en")],
        "messages": json.loads(r["messages"]), "needs_person": bool(r["handoff_kind"] and not r["handled_at"]),
        "handled_by": r["handled_by"], "started_at": _iso(r["started_at"]),
    } for r in rows]
    reqs = (await db.execute(text("""
        SELECT * FROM billing_call_requests
        ORDER BY status = 'PENDING' DESC, id DESC LIMIT :n
    """), {"n": limit})).mappings().all()
    return {"calls": calls, "requests": [dict(r) for r in reqs], "voice": voice_name()}


async def mark_handled(db: AsyncSession, call_id: int, actor: str) -> dict:
    call = await _get(db, call_id)
    if not call["handoff_kind"] or call["handled_at"]:
        raise CallError("Nothing is open on this call.")
    await db.execute(text("UPDATE billing_calls SET handled_at = UTC_TIMESTAMP(), handled_by = :by WHERE id = :i"),
                     {"by": actor[:100], "i": call_id})
    return {"id": call_id, "handled": True}


async def decide_request(db: AsyncSession, request_id: int, approve: bool, actor: str, note: Optional[str]) -> dict:
    """Records a person's decision. It does not change the bill or the customer: the person does that on its screen."""
    r = (await db.execute(text("SELECT status FROM billing_call_requests WHERE id = :i FOR UPDATE"),
                          {"i": request_id})).first()
    if r is None:
        raise NotFound("No such request")
    if r.status != "PENDING":
        raise CallError("This request is already decided.")
    await db.execute(text("""
        UPDATE billing_call_requests SET status = :s, decided_by = :by, decided_at = NOW(), decided_note = :n
        WHERE id = :i
    """), {"s": "APPROVED" if approve else "DECLINED", "by": actor[:200],
           "n": " ".join((note or "").split())[:500] or None, "i": request_id})
    return {"id": request_id, "status": "APPROVED" if approve else "DECLINED"}


async def demo_customers(db: AsyncSession) -> list[dict]:
    """DEMO customers with a posted bill, for the test call picker. Only DEMO IDs are listed."""
    rows = (await db.execute(text("""
        SELECT account_number AS customer_id, MAX(invoice_date) AS last_bill
        FROM invoices WHERE account_number LIKE 'DEMO-%' AND status IN ('posted', 'sent', 'paid')
        GROUP BY account_number ORDER BY account_number LIMIT 200
    """))).mappings().all()
    return [{"customer_id": r["customer_id"], "last_bill": str(r["last_bill"]) if r["last_bill"] else None}
            for r in rows]
