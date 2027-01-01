"""Calls the enrollment agent answers.

For now only test calls in the browser: a person plays the caller, OpenAI turns
speech into text and sorts what was asked, and Cartesia (or OpenAI's cheaper
practice voice) reads the answer. Only DEMO customers, because what the caller
says goes to those providers. The AI that sorts gets only the caller's words:
no fact from our system, and none of the agent's answers.

What is said comes from utils/enrollment_call.py, never from the AI. What a
caller asks for waits in enrollment_call_requests for a person.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
from datetime import date, timedelta, timezone
from pathlib import Path
from typing import AsyncIterator, Optional

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_agent as agent
from controllers import enrollment_agent_rules as rulebook
from controllers import enrollment_outside as outside
from controllers.enrollment_core import EnrollmentError
from utils import enrollment_call as ec
from utils.collections_call import LANGUAGES, wanted_language
from utils.email_routing import get_tenant_display_name
from utils.voice import cartesia, stt, tts

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "gpt-4.1"
HEAR_MODEL = "gpt-4o-mini-transcribe"
HEAR_HINT = ("Someone calling an electricity company in Texas about an enrollment, in English or Spanish. Write only what "
             "the main speaker near the microphone says; write numbers and customer IDs as digits and letters.")
MAX_TURNS, MAX_WORDS = 40, 2000
_LONG_NUMBER = re.compile(r"\d(?:[ .\-]?\d){8,}")          # cards, bank accounts, SSN, phones
_SOUNDS = Path(tempfile.gettempdir()) / "enrollment_test_call_voice"
_KEEP_SOUNDS = 200

_client = AsyncOpenAI(api_key=os.getenv("OPENAI_API_KEY") or "not-set", timeout=40,
                      http_client=DefaultAsyncHttpxClient(limits=httpx.Limits(keepalive_expiry=120)))
_background: set = set()


class CallProviderError(Exception):
    """Speech-to-text, the AI or the voice failed. Nothing of the turn was saved."""


def _model() -> str:
    return (os.getenv("ENROLLMENT_CALL_MODEL", "").strip() or os.getenv("COLLECTIONS_CALL_MODEL", "").strip()
            or DEFAULT_MODEL)


def voice_name() -> str:
    return "PREMIUM" if cartesia.is_configured() else "STANDARD"


# ── Who the call is about ─────────────────────────────────────────────────────

def made_up(today: date) -> list[dict]:
    """Made-up callers, one per situation, shaped like enrollment_masterroll rows. They live only here: nothing
    of them is in the database, so no batch, audit or bill can ever pick them up."""
    ago = lambda n: today - timedelta(days=n)  # noqa: E731
    rows = [
        ("DEMO-E1001", "Pat Rivera", "Residential", "submitted", {"contract_start_date": ago(-12)}),
        ("DEMO-E1002", "Lee Morgan", "Residential", "submitted",
         {"contract_start_date": ago(-6), "ercot_status": "accepted", "ercot_start_date": ago(-6)}),
        ("DEMO-E1003", "Sample Bakery LLC", "Business", "rejected",
         {"contract_start_date": ago(-9), "reason_code": "D01", "reason": "Made-up reason: the zip code did not match"}),
        ("DEMO-E1004", "Sam Okafor", "Residential", "active",
         {"contract_start_date": ago(40), "service_start": ago(40)}),
        ("DEMO-E1005", "Demo Hardware Inc", "Business", "going_final",
         {"contract_start_date": ago(300), "service_start": ago(300), "service_end": ago(3)}),
        ("DEMO-E1006", "Chris Vega", "Residential", "pending", {"contract_start_date": ago(-20)}),
    ]
    return [{"customer_id": cid, "esi_id": f"9999000000000{cid[-4:]}", "company_name": name, "cust_type": kind,
             "status": status, "contract_end_date": more["contract_start_date"] + timedelta(days=364),
             "address": f"{int(cid[-2:]) * 100} Sample Lane, Testville", **more}
            for cid, name, kind, status, more in rows]


async def _home(db: AsyncSession, customer_id: str, today: date) -> dict:
    customer_id = (customer_id or "").strip()
    if not customer_id.startswith("DEMO-"):
        raise EnrollmentError("Test calls work on DEMO customers only: what the caller says goes to outside AI and "
                              "voice services")
    home = next((h for h in made_up(today) if h["customer_id"] == customer_id), None)
    if home:
        return home
    r = await agent._rows(db, """
        SELECT h.*, c.cust_type AS contract_cust_type, c.premise_address, c.premise_city, c.cust_first_name AS first,
               c.cust_last_name AS last, c.company_name AS company, c.contract_start_date AS c_start,
               c.contract_end_date AS c_end
        FROM enrollment_masterroll h
        LEFT JOIN contract_renewal c ON c.premise_id = h.esi_id AND c.cust_id = h.customer_id AND c.status = 'active'
             AND COALESCE(c.account_type, '') <> 'default'
        WHERE h.customer_id = :c ORDER BY h.id DESC, c.serial DESC LIMIT 1""", c=customer_id)
    if not r:
        theirs = await outside.accounts(db, customer_id=customer_id)
        if theirs:
            return theirs[-1]
        raise LookupError("No enrollment for this customer")
    h = r[0]
    h["address"] = ", ".join(x for x in (h["premise_address"], h["premise_city"]) if x)
    h["cust_type"] = h["cust_type"] or h["contract_cust_type"]
    h["company_name"] = (h["company_name"] or h["company"]
                         or " ".join(x for x in (h["cust_first_name"] or h["first"], h["cust_last_name"] or h["last"]) if x))
    h["contract_start_date"] = h["contract_start_date"] or agent.core.to_date(h["c_start"])
    h["contract_end_date"] = h["contract_end_date"] or agent.core.to_date(h["c_end"])
    if h["status"] == "rejected":
        a = await agent._rows(db, "SELECT reason_code, reason FROM ercot_responses WHERE customer_id = :c AND esi_id = :e"
                                  " AND tran_type = 'reject' ORDER BY id DESC LIMIT 1", c=customer_id, e=h["esi_id"])
        h |= a[0] if a else {}
    return h


async def _facts(db: AsyncSession, customer_id: str, speaker: str, today: date) -> ec.Facts:
    h = await _home(db, customer_id, today)
    code = (h.get("reason_code") or "").strip().upper()
    meaning = (await rulebook.reject_meanings(db)).get(code) if code else None
    # what the phone wording already covers is not offered twice
    staff = tuple((k, t[0], t[2]) for k, t in agent.TOPICS.items()
                  if k in ("confirmation", "batch", "answers", "master", "audit"))
    return ec.Facts(
        company=get_tenant_display_name(), customer_name=h["company_name"] or "the customer",
        customer_id=h["customer_id"], esi_id=h["esi_id"] or "",
        residential=(h["cust_type"] or "").strip().lower() not in ("business", "commercial", "master"),
        status=h["status"], accepted=bool(h.get("ercot_start_date") or h.get("ercot_status") == "accepted"), wanted_start=h["contract_start_date"],
        ercot_start=h.get("ercot_start_date"), service_start=h.get("service_start"), service_end=h.get("service_end"),
        contract_end=h["contract_end_date"], address=h["address"], reject_code=code,
        reject_reason=h.get("reason") or "", reject_meaning=meaning["text"] if meaning else "",
        agent_name=cartesia.AGENTS[speaker]["name"], today=today, staff_topics=staff,
        rules=tuple((r["id"], r["rule_text"]) for r in await rulebook.guidance(db)))


# ── The call ──────────────────────────────────────────────────────────────────

def _limits() -> tuple[int, int]:
    """(test calls per person, for everyone) in 24 hours. Env: ENROLLMENT_CALLS_PER_DAY="30,100"."""
    m = re.fullmatch(r"\s*(\d+)\s*,\s*(\d+)\s*", os.getenv("ENROLLMENT_CALLS_PER_DAY", ""))
    return (int(m.group(1)), int(m.group(2))) if m else (30, 100)


async def _check_limit(db: AsyncSession, who: str) -> None:
    mine, all_ = (await db.execute(text(
        "SELECT COALESCE(SUM(started_by = :w), 0), COUNT(*) FROM enrollment_calls"
        " WHERE started_at > UTC_TIMESTAMP() - INTERVAL 1 DAY"), {"w": who})).one()
    person, total = _limits()
    if int(mine) >= person:
        raise EnrollmentError(f"You have used your {person} test calls for the last 24 hours. Try again tomorrow")
    if int(all_) >= total:
        raise EnrollmentError(f"All {total} test calls for the last 24 hours are used. Try again tomorrow")


async def _get(db: AsyncSession, call_id: int, lock: bool = False) -> dict:
    r = await agent._rows(db, "SELECT * FROM enrollment_calls WHERE id = :i" + (" FOR UPDATE" if lock else ""), i=call_id)
    if not r:
        raise LookupError("Call not found")
    c = r[0]
    c["state"], c["messages"] = json.loads(c["state"]), json.loads(c["messages"])
    return c


async def _open(db: AsyncSession, call_id: int, lock: bool = False) -> dict:
    c = await _get(db, call_id, lock)
    if c["status"] != "ACTIVE":
        raise EnrollmentError("This call has ended")
    return c


async def start(db: AsyncSession, customer_id: str, caller: str, purpose: str, speaker: str, who: str) -> dict:
    if caller not in ec.CALLERS or purpose not in ec.PURPOSES or speaker not in cartesia.AGENTS:
        raise EnrollmentError("Pick who is calling, why, and a voice")
    who, today = who[:100], date.today()
    await _check_limit(db, who)
    f = await _facts(db, customer_id, speaker, today)
    state = {**ec.new_state(caller, purpose), "agent": speaker}
    hello = ec.opening(f, state)
    r = await db.execute(text("""
        INSERT INTO enrollment_calls (customer_id, esi_id, caller, purpose, started_by, state, messages, started_at)
        VALUES (:c, :e, :k, :p, :w, :s, :m, UTC_TIMESTAMP())
    """), {"c": f.customer_id, "e": f.esi_id, "k": caller, "p": purpose, "w": who, "s": json.dumps(state),
           "m": json.dumps([{"role": "assistant", "content": hello}])})
    task = asyncio.create_task(_warm_up())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"id": r.lastrowid, "reply": hello, "ended": False, "voice": voice_name(), "language": "en"}


async def _warm_up() -> None:
    await asyncio.gather(stt.warm_up(), _client.models.retrieve(_model()), return_exceptions=True)


def _clean(words: Optional[str], call: dict) -> str:
    """Long numbers (cards, bank accounts) are taken out; the IDs the caller was asked for stay."""
    keep = {re.sub(r"\D", "", call["customer_id"]), re.sub(r"\D", "", call["esi_id"] or "")} - {""}
    return _LONG_NUMBER.sub(lambda m: m.group(0) if re.sub(r"\D", "", m.group(0)) in keep else "[number removed]",
                            " ".join((words or "").split()))[:MAX_WORDS]


async def hear(db: AsyncSession, call_id: int, audio: bytes, filename: str) -> dict:
    """What the caller said so far, as text. Changes nothing."""
    call = await _open(db, call_id)
    await db.rollback()                         # do not hold the database while listening
    try:
        words = await stt.transcribe(audio, filename, HEAR_MODEL, language=None, prompt=HEAR_HINT)
        if any(ch.isalpha() and ord(ch) > 0x24F for ch in words):       # heard as a third language
            words = await stt.transcribe(audio, filename, HEAR_MODEL, language=call["state"]["lang"], prompt=HEAR_HINT)
    except Exception as e:
        logger.error("Enrollment call speech-to-text failed: %s", type(e).__name__)
        raise CallProviderError("The speech could not be read. Say it again.") from e
    return {"words": _clean(words, call)}


async def _sort(f: ec.Facts, state: dict, said: list[str]) -> dict:
    """What the caller wants, picked from our lists. Only the caller's own words are sent."""
    before = "\n".join(f"Earlier: {json.dumps(w, ensure_ascii=False)}" for w in said[-4:-1] if not ec.id_said(w, f))
    r = await _client.chat.completions.create(
        model=_model(), temperature=0, max_completion_tokens=120,
        response_format={"type": "json_schema", "json_schema": ec.schema(f, state)},
        messages=[{"role": "system", "content": ec.system_prompt(f, state)},
                  {"role": "user", "content": f"{before}\nLast words: {json.dumps(said[-1], ensure_ascii=False)}".strip()}])
    got = json.loads(r.choices[0].message.content or "")
    if not isinstance(got, dict):
        raise ValueError("not a form")
    return got


async def turn(db: AsyncSession, call_id: int, words: str) -> dict:
    """The caller finished saying something; the agent answers."""
    call = await _open(db, call_id, lock=True)
    words, state = _clean(words, call), call["state"]
    if not words:
        return {"id": call_id, "heard": "", "reply": None, "ended": False}
    f = await _facts(db, call["customer_id"], state["agent"], date.today())
    last = next(m["content"] for m in reversed(call["messages"]) if m["role"] == "assistant")
    call["messages"].append({"role": "user", "content": words})
    state["lang"] = wanted_language(words) or state["lang"]
    if state["verified"] and not state["id_ok"]:
        answer = ec.confirm_id(words, f, state)              # a number is only for the code
    else:
        try:
            picked = await _sort(f, state, [m["content"] for m in call["messages"] if m["role"] == "user"])
        except Exception as e:
            logger.error("Enrollment call AI failed: %s", type(e).__name__)
            raise CallProviderError("The AI did not answer. Say it again.") from e
        answer = ec.reply(picked, words, f, state, last)
    if state["id_ok"] and state.get("asked"):
        try:
            answer = ec.answer_asked(await _sort(f, state, [state["asked"]]), f, state)
        except Exception as e:
            logger.error("Enrollment call AI failed: %s", type(e).__name__)
            raise CallProviderError("The AI did not answer. Say it again.") from e
    if sum(m["role"] == "user" for m in call["messages"]) >= MAX_TURNS and not state["end"]:
        state["end"], answer = "FINISHED", ec.SAY[state["lang"]]["bye"]
    call["messages"].append({"role": "assistant", "content": answer})
    await db.execute(text("UPDATE enrollment_calls SET state = :s, messages = :m WHERE id = :i"),
                     {"s": json.dumps(state), "m": json.dumps(call["messages"]), "i": call_id})
    return {"id": call_id, "heard": words, "reply": answer, "ended": bool(state["end"]), "voice": voice_name(),
            "language": state["lang"], "result": await _finish(db, call) if state["end"] else None}


async def end(db: AsyncSession, call_id: int) -> dict:
    """Someone hung up. What was written down before is kept."""
    call = await _get(db, call_id, lock=True)
    if call["status"] == "ACTIVE":
        return {"id": call_id, "ended": True, "result": await _finish(db, call)}
    return {"id": call_id, "ended": True, "result": {"outcome": ec.OUTCOMES.get(call["outcome"], call["outcome"]),
                                                     "summary": call["summary"]}}


async def _finish(db: AsyncSession, call: dict) -> dict:
    outcome, summary, requests = ec.finish(call["state"])
    await db.execute(text("UPDATE enrollment_calls SET status = 'ENDED', outcome = :o, summary = :s,"
                          " ended_at = UTC_TIMESTAMP() WHERE id = :i"), {"o": outcome, "s": summary, "i": call["id"]})
    for r in requests:
        await db.execute(text("INSERT INTO enrollment_call_requests (call_id, kind, customer_id, details, created_at)"
                              " VALUES (:c, :k, :cust, :d, UTC_TIMESTAMP())"),
                         {"c": call["id"], "k": r["kind"], "cust": call["customer_id"], "d": r["details"]})
    return {"outcome": ec.OUTCOMES[outcome], "summary": summary, "requests": len(requests)}


async def speech(db: AsyncSession, call_id: int, filler: Optional[int] = None,
                 practice_voice: bool = False) -> AsyncIterator[bytes]:
    """The agent's last words as sound, streamed while the voice is made. Or one of ec.FILLERS."""
    call = await _get(db, call_id)
    await db.rollback()
    lang, who = call["state"]["lang"], call["state"]["agent"]
    words = (ec.FILLERS[lang][filler] if filler is not None
             else next(m["content"] for m in reversed(call["messages"]) if m["role"] == "assistant"))
    premium = cartesia.is_configured() and not practice_voice
    voice = f"{cartesia.voice_id(lang, who)}|{cartesia.model()}" if premium else "openai"
    saved = _SOUNDS / (hashlib.sha256(f"{voice}|{lang}|{words}".encode()).hexdigest() + ".pcm")
    if saved.is_file():                         # fixed sentences: most are paid for once
        async def again():
            yield saved.read_bytes()
        return again()
    sound = cartesia.stream(words, lang, who) if premium else tts.stream(words)
    try:
        first = await anext(sound)
    except Exception as e:
        logger.error("Enrollment call voice failed: %s", type(e).__name__)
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
        logger.warning("Enrollment call voice could not be kept: %s", e)


# ── The calls page ────────────────────────────────────────────────────────────

def _iso(v) -> Optional[str]:
    return v.replace(tzinfo=timezone.utc).isoformat() if v else None


async def page(db: AsyncSession, limit: int = 100) -> dict:
    calls = await agent._rows(db, "SELECT * FROM enrollment_calls ORDER BY id DESC LIMIT :n", n=limit)
    requests = await agent._rows(db, "SELECT * FROM enrollment_call_requests ORDER BY status = 'OPEN' DESC, id DESC"
                                     " LIMIT :n", n=limit)
    status = agent.STATUS
    demo = [{"customer_id": h["customer_id"], "label": f"{h['company_name']}, {status[h['status']]}"
             + (", accepted" if h.get("ercot_status") else "")} for h in made_up(date.today())]
    demo += [{"customer_id": h["customer_id"], "label": status.get(h["status"], h["status"])} for h in await agent._rows(
        db, "SELECT customer_id, MAX(status) AS status FROM enrollment_masterroll WHERE customer_id LIKE 'DEMO-%'"
            " GROUP BY customer_id ORDER BY customer_id LIMIT 50")]
    demo += [{"customer_id": h["customer_id"], "label": f"{status[h['status']]}, outside system"} for h in await agent._rows(
        db, "SELECT customer_id, MAX(status) AS status FROM enrollment_outside_accounts WHERE customer_id LIKE 'DEMO-%'"
            " GROUP BY customer_id ORDER BY customer_id LIMIT 50")]
    return {
        "calls": [{"id": c["id"], "customer_id": c["customer_id"], "caller": c["caller"],
                   "purpose": ec.PURPOSES[c["purpose"]][0], "status": c["status"],
                   "outcome": ec.OUTCOMES.get(c["outcome"] or "", None), "summary": c["summary"],
                   "language": LANGUAGES[json.loads(c["state"])["lang"]], "messages": json.loads(c["messages"]),
                   "started_at": _iso(c["started_at"])} for c in calls],
        "requests": [{**r, "label": ec.KIND_LABELS.get(r["kind"], r["kind"]), "created_at": _iso(r["created_at"]),
                      "decided_at": _iso(r["decided_at"])} for r in requests],
        "customers": demo, "purposes": [{"key": k, "label": v[0]} for k, v in ec.PURPOSES.items()]}


async def open_requests(db: AsyncSession) -> list[dict]:
    return [{**r, "label": ec.KIND_LABELS.get(r["kind"], r["kind"])} for r in await agent._rows(
        db, "SELECT kind, customer_id, details FROM enrollment_call_requests WHERE status = 'OPEN' ORDER BY id")]


async def decide(db: AsyncSession, request_id: int, done: bool, note: Optional[str], who: str) -> dict:
    """Records what a person did about it. The enrollment itself is changed on its own screen."""
    r = await agent._rows(db, "SELECT status FROM enrollment_call_requests WHERE id = :i FOR UPDATE", i=request_id)
    if not r:
        raise LookupError("Request not found")
    if r[0]["status"] != "OPEN":
        raise EnrollmentError("This request is already decided")
    status = "DONE" if done else "DECLINED"
    await db.execute(text("UPDATE enrollment_call_requests SET status = :s, decided_by = :w, decided_at = UTC_TIMESTAMP(),"
                          " decided_note = :n WHERE id = :i"),
                     {"s": status, "w": who[:200], "n": " ".join((note or "").split())[:500] or None, "i": request_id})
    return {"id": request_id, "status": status}
