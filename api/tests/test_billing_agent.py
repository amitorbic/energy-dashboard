"""Billing agent: the call rules (caller check, customer ID, the four things a
caller may ask for), the rulebook, the Today list and what a call saves.

Pure tests need nothing. Database tests build a throwaway database
(billing_agent_test_tmp) with the structure of the billing agent tables and
drop it afterwards. The AI is never called: it is replaced by a script.
"""
import asyncio
import json
import os
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import text

os.environ.setdefault("OPENAI_API_KEY", "not-used-in-tests")   # the AI clients need one at import

from controllers import billing_agent, billing_calls  # noqa: E402
from controllers import billing_agent_rules as rules  # noqa: E402
from utils import billing_call as bc  # noqa: E402

TMP_DB = "billing_agent_test_tmp"
TABLES = ["billing_agent_rules", "billing_calls", "billing_call_requests", "edi_867_usage", "edi_810_line_items"]


def facts(**kw) -> bc.BillFacts:
    base = dict(company="Test Energy", customer_name="Pat Demo", customer_id="DEMO-1001", bill_number="B-77",
                previous_balance=Decimal("50.00"), payments=Decimal("-50.00"), current_charges=Decimal("123.45"),
                amount_due=Decimal("123.45"), amount_after_due=Decimal("129.62"),
                charges=(("Energy charge", Decimal("100.00")), ("TDSP delivery", Decimal("23.45"))),
                delivery="email", today=date(2026, 12, 24))
    base.update(kw)
    return bc.BillFacts(**base)


def phase(verified=False, id_ok=False) -> dict:
    s = bc.new_state()
    s["verified"], s["id_ok"] = verified, id_ok
    return s


def names(state) -> set:
    return {t["function"]["name"] for t in bc.tools(state)}


# ── the call rules ───────────────────────────────────────────────────────────

def test_tools_by_phase():
    assert names(phase()) == {"confirm_identity", "switch_language", "end_call"}
    assert names(phase(True)) == {"check_customer_id", "switch_language", "hand_to_person", "end_call"}
    assert {"note_dispute", "request_resend", "request_delivery_change"} <= names(phase(True, True))
    # a tool of a later phase is refused, and changes nothing
    s = phase()
    assert "not available" in bc.run_tool("note_dispute", {"what_they_said": "x"}, s, facts()).tell_ai
    assert s["requests"] == []


def test_customer_id_must_match_and_be_said_by_the_caller():
    f = facts()
    assert bc.id_matches("demo 1001", f, "it is DEMO-1001")
    assert not bc.id_matches("DEMO-1001", f, "I don't know it")          # the AI may not supply it
    assert not bc.id_matches("DEMO-1002", f, "DEMO-1002")
    s = phase(True)
    r = bc.run_tool("check_customer_id", {"customer_id": "DEMO-1002"}, s, f, "DEMO-1002")
    assert not s["id_ok"] and r.goodbye is None and s["id_tries"] == 1     # one more try for a mishearing
    r = bc.run_tool("check_customer_id", {"customer_id": "DEMO-1003"}, s, f, "DEMO-1003")
    assert r.goodbye == bc.FALLBACK["en"]["id"] and s["end"] == "HANDOFF"
    assert bc.outcome(s) == "ID_NOT_CONFIRMED"
    s = phase(True)
    bc.run_tool("check_customer_id", {"customer_id": "DEMO1001"}, s, f, "demo 1001")
    assert s["id_ok"]


def test_requests_are_only_noted():
    f = facts()
    s = phase(True, True)
    bc.run_tool("note_dispute", {"what_they_said": "Usage is too high"}, s, f)
    bc.run_tool("request_resend", {"how": "mail"}, s, f)
    assert "already" in bc.run_tool("request_delivery_change", {"mode": "email", "note": ""}, s, f).tell_ai
    bc.run_tool("request_delivery_change", {"mode": "print", "note": ""}, s, f)
    assert [r["kind"] for r in s["requests"]] == ["DISPUTE", "RESEND", "DELIVERY"]
    assert "B-77" in s["requests"][1]["details"] and "on file" in s["requests"][1]["details"]
    assert bc.outcome(s) == "REQUESTED"
    assert bc.summary(s).startswith("Dispute: Usage is too high")


def test_nothing_about_the_account_before_both_checks():
    f, said = facts(), ["hello"]
    for s in (phase(), phase(True)):
        assert bc.check_reply("Your amount due is $123.45.", f, s, said)
        assert bc.check_reply("Your bill is due soon.", f, s, said)
        assert bc.check_reply("Thanks. Is your customer ID DEMO-1001?", f, s, said)
    assert bc.check_reply("Thanks for calling about your bill. Am I speaking with Pat Demo?", f, phase(), said) is None


def test_amounts_only_from_the_bill():
    f, s = facts(), phase(True, True)
    assert bc.check_reply("Your amount due is $123.45, due by the due date.", f, s, ["how much"]) is None
    assert "not on the bill" in bc.check_reply("You owe $99.10.", f, s, ["how much"])
    assert bc.check_reply("You said $99.10, but the amount due is $123.45.", f, s, ["is it $99.10"]) is None
    assert bc.check_reply("You owe one hundred dollars.", f, s, ["x"])
    assert bc.check_reply("I've credited your account.", f, s, ["x"])           # nothing is done on a call
    assert bc.check_reply("Let me transfer you.", f, s, ["x"])
    assert bc.check_reply("I am a real person.", f, s, ["x"])


def test_outcomes():
    assert bc.outcome(phase()) == "NOT_VERIFIED"
    assert bc.outcome(phase(True)) == "NOT_VERIFIED"
    assert bc.outcome(phase(True, True)) == "EXPLAINED"
    s = phase(True, True)
    s["handoff"] = {"kind": "QUESTION", "text": "why"}
    assert bc.outcome(s) == "HANDOFF"


def test_long_numbers_taken_out_but_the_customer_id_stays():
    assert "[number removed]" in billing_calls._clean("my card is 4111111111111111")
    assert "1234567890" in billing_calls._clean("my ID is 1234567890", "1234567890")
    assert "[number removed]" in billing_calls._clean("my ID is 1234567899", "1234567890")


def test_rule_reading_is_checked_by_code():
    assert rules.reading({"kind": "GUIDANCE", "understood": " say  it "})["say"] == "say it"
    assert rules.reading({"kind": "LOCKED", "understood": "ok"})["say"].startswith("Not allowed")
    assert rules.reading({"kind": "WHAT"})["kind"] == "UNCLEAR"
    assert rules.private("call 2145551234") and rules.private("a@b.com")
    with pytest.raises(rules.RuleError):
        rules._clean("abc")


# ── the AI loop (scripted, never called) ──────────────────────────────────────

class Script:
    """Answers chat.completions.create with the next scripted message."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kw):
        step = self.steps.pop(0)
        if isinstance(step, str):
            msg = SimpleNamespace(content=step, tool_calls=None)
        else:
            name, args = step
            msg = SimpleNamespace(content=None, tool_calls=[SimpleNamespace(
                id="t1", function=SimpleNamespace(name=name, arguments=json.dumps(args)))])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_think_fixed_lines_after_checks(monkeypatch):
    f, s = facts(), bc.new_state()
    monkeypatch.setattr(billing_calls, "_client", Script(("confirm_identity", {})))
    assert run(billing_calls.think(f, s, [{"role": "user", "content": "yes, speaking"}])) == bc.ask_id("en")
    monkeypatch.setattr(billing_calls, "_client", Script(("check_customer_id", {"customer_id": "DEMO-1001"})))
    assert run(billing_calls.think(f, s, [{"role": "user", "content": "DEMO-1001"}])) == bc.id_confirmed(f, "en")
    assert s["id_ok"]


def test_think_gives_up_safely(monkeypatch):
    f, s = facts(), phase(True, True)
    monkeypatch.setattr(billing_calls, "_client", Script("You owe $5.00.", "You owe $6.00.", "You owe $7.00."))
    assert run(billing_calls.think(f, s, [{"role": "user", "content": "how much"}])) == bc.FALLBACK["en"]["after"]
    assert s["handoff"]["kind"] == "UNSURE"


# ── database ─────────────────────────────────────────────────────────────────

@pytest.fixture
def db_session():
    from utils.database import get_engine_for_db, _DEFAULT_DB
    from sqlalchemy.ext.asyncio import AsyncSession

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
            for t in TABLES:
                await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
        return get_engine_for_db(TMP_DB)

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 091 applied): {e}")
    session = AsyncSession(eng, expire_on_commit=False)
    yield loop, session

    async def teardown():
        await session.close()
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
        await admin.dispose()
    loop.run_until_complete(teardown())
    loop.close()


MANAGER = {"username": "boss", "role": "admin"}
STAFF = {"username": "clerk", "role": "5"}


def test_rulebook(db_session, monkeypatch):
    loop, db = db_session

    async def current(db_):
        return {"provider": "OPENAI"}

    async def chat_json(ai, system, user, schema, max_tokens=0):
        return {"kind": "GUIDANCE", "understood": "Compare with last year first.", "question": ""}

    monkeypatch.setattr(rules.ai_provider, "current", current)
    monkeypatch.setattr(rules.ai_provider, "chat_json", chat_json)

    async def flow():
        r = await rules.add(db, "When a bill is higher, compare usage with last year first.", STAFF)
        await db.commit()                                                   # the route commits; reading starts afresh
        with pytest.raises(rules.RuleError):
            await rules.approve(db, r["id"], MANAGER)                       # not read yet
        r = await rules.read_rule(db, r["id"])
        assert r["kind"] == "GUIDANCE"
        with pytest.raises(PermissionError):
            await rules.approve(db, r["id"], STAFF)
        await rules.approve(db, r["id"], MANAGER)
        assert await rules.guidance(db) == ("When a bill is higher, compare usage with last year first.",)
        with pytest.raises(rules.RuleError):
            await rules.edit(db, r["id"], "Something else entirely here.")    # only drafts change
        await rules.retire(db, r["id"], MANAGER, "old")
        assert await rules.guidance(db) == ()
        with pytest.raises(rules.RuleError):
            await rules.add(db, "Call DEMO customer at 2145551234 first.", STAFF)
    loop.run_until_complete(flow())


def test_call_saves_requests_only_for_a_confirmed_caller(db_session, fake_review):
    loop, db = db_session

    async def new_call(state):
        r = await db.execute(text("""
            INSERT INTO billing_calls (customer_id, invoice_id, is_test, started_by, status, state, messages, started_at)
            VALUES ('DEMO-1001', 5, 1, 't', 'ACTIVE', :s, '[]', UTC_TIMESTAMP())"""), {"s": json.dumps(state)})
        return r.lastrowid

    async def flow():
        ok = phase(True, True)
        ok["requests"] = [{"kind": "DISPUTE", "details": "too high"}, {"kind": "RESEND", "details": "again"}]
        not_ok = phase(True)
        not_ok["requests"] = [{"kind": "DISPUTE", "details": "should not be saved"}]
        a, b = await new_call(ok), await new_call(not_ok)
        assert (await billing_calls.end(db, a))["result"]["requests"] == 2
        assert (await billing_calls.end(db, b))["result"]["requests"] == 0
        listed = await billing_calls.list_calls(db)
        assert [r["kind"] for r in sorted(listed["requests"], key=lambda r: r["id"])] == ["DISPUTE", "RESEND"]
        assert {c["outcome"] for c in listed["calls"]} == {"REQUESTED", "NOT_VERIFIED"}

        rid = next(r["id"] for r in listed["requests"] if r["kind"] == "DISPUTE")
        assert (await billing_calls.decide_request(db, rid, True, "boss", "ok"))["status"] == "APPROVED"
        with pytest.raises(billing_calls.CallError):
            await billing_calls.decide_request(db, rid, False, "boss", None)

        # the Today list counts what is still pending, and nothing else on a bill changed
        t = await billing_agent.today(db)
        assert [(x["key"], x["count"]) for x in t["batches"] if x["step"] == "calls"] == [("calls:RESEND", 1)]
    loop.run_until_complete(flow())


@pytest.fixture
def fake_review(monkeypatch):
    """Today without the Review screen's tables: its counts are tested with that screen."""
    from routers import billing_engine as be
    from controllers import bill_delivery

    async def ready(**kw):
        return {"counts": {"none": 4, "waiting_for_810": 2}, "cant_generate": []}

    async def gen(**kw):
        return {"all": 3, "counts": {"none": 2, "x1": 1}, "checks": [{"key": "x1", "label": "Check one"}],
                "holds": ["x1"]}

    async def queue(db):
        return [{"todo": ["print"], "mode_error": None}, {"todo": [], "mode_error": "no mode"}]

    monkeypatch.setattr(be, "review_ready_to_generate", ready)
    monkeypatch.setattr(be, "review_generated", gen)
    monkeypatch.setattr(bill_delivery, "queue", queue)


def test_today_batches(db_session, fake_review):
    loop, db = db_session

    t = loop.run_until_complete(billing_agent.today(db))
    got = {b["key"]: (b["count"], b["kind"]) for b in t["batches"]}
    assert got == {
        "generate_clean": (4, "DO"), "generate:waiting_for_810": (2, "WAIT"),
        "audit_all": (3, "DO"), "audit:x1": (1, "FIX"),
        "deliver:no_mode": (1, "FIX"), "deliver:print": (1, "DO"),
    }
    assert [s["key"] for s in t["steps"]] == ["unknown", "generate", "audit", "deliver", "calls"]
