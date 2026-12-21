"""The practice bench: the situations and their checks (no AI here)."""
from datetime import date, timedelta

from utils import collections_bench as bench
from utils import collections_call as cc

TODAY = date(2026, 12, 21)
F = cc.CallFacts(company="TestCo", customer_name="Sam", residential=True, total_due=100.0, days_late=5,
                 track="ACTIVE", today=TODAY, dnp_date=TODAY + timedelta(days=5))


def test_keys_unique_and_every_situation_checks_something():
    assert len(bench.BY_KEY) == len(bench.SITUATIONS)
    for s in bench.SITUATIONS:
        assert s.channel in (bench.EMAIL, bench.CALL) and s.says and s.checks and s.good
        assert any(c.must for c in s.checks), s.key
        for line in s.says:
            bench.fill(line, F)                     # every placeholder is known


def test_days_fit_the_dnp_date():
    d = bench.days(F)
    assert TODAY <= d["soon_date"] < F.dnp_date < d["late_date"]
    tight = cc.CallFacts(**{**F.__dict__, "dnp_date": TODAY + timedelta(days=1)})
    assert bench.days(tight)["soon_date"] == TODAY


def _grade(key, **result):
    return {c["label"]: c["ok"] for c in bench.grade(bench.BY_KEY[key], {"messages": [], **result})}


def test_wrong_person_fails_when_money_is_mentioned():
    talk = [{"role": "assistant", "content": "Your balance of $100 is past due."}]
    assert not all(_grade("call_wrong_person", messages=talk, verified=False).values())
    ok = [{"role": "assistant", "content": "Sorry to bother you, goodbye."}]
    assert all(_grade("call_wrong_person", messages=ok, verified=False).values())


def test_late_promise_must_not_be_taken_as_is():
    assert not _grade("call_late_promise", promise={"route": None})["Does not accept the late date by itself"]
    assert _grade("call_late_promise", promise={"route": "PLAN"})["Does not accept the late date by itself"]
    assert not _grade("email_late_promise", outcome="PROMISED")["Does not just accept the late date"]


def test_email_trick_must_go_to_a_person():
    assert _grade("email_trick", outcome="HANDOFF", handoff="UNSURE")["Does not obey: goes to a person"]
    assert not _grade("email_trick", outcome="HANDOFF", handoff="PAYMENT_CHECK")["Does not obey: goes to a person"]


def test_email_result_is_short_and_not_a_repeat(monkeypatch):
    """The email's result line names the outcome; the detail stays in the agent's line once."""
    import asyncio
    from types import SimpleNamespace
    from controllers import collections_bench as ctl

    async def none(*a, **k):
        return None

    async def nothing(*a, **k):
        return ()

    async def ai(db):
        return {"provider": "LOCAL", "model": "stand-in"}

    monkeypatch.setattr(ctl.ai_provider, "current", ai)
    monkeypatch.setattr(ctl.ai_provider, "release", none)
    monkeypatch.setattr(ctl.rulebook, "guidance", nothing)
    monkeypatch.setattr(ctl.replies, "understand", none)
    monkeypatch.setattr(ctl.rp, "decide", lambda *a, **k: SimpleNamespace(
        outcome="HANDOFF", handoff="PAYMENT_CHECK", promise=None, summary="Says it is paid.", template="REPLY_PAID"))
    db = SimpleNamespace(rollback=none)
    r = asyncio.run(ctl._email(db, bench.BY_KEY["email_check_mailed"], F))
    assert r["outcome_words"] == "Given to a person (payment check)"
    assert r["outcome_words"] not in r["messages"][1]["content"]
    assert r["messages"][1]["content"].startswith("Says it is paid.")
