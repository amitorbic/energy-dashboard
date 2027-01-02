"""The enrollment agent: today's list, batches ready for a yes, rejects, answers,
email drafts and the rulebook. The AI is faked; nothing leaves the machine."""
import os
from datetime import timedelta

import pytest
from fastapi import HTTPException

os.environ.setdefault("OPENAI_API_KEY", "not-used-in-tests")      # the voice files want one to load
from controllers import enrollment_agent as A  # noqa: E402
from controllers import enrollment_agent_rules as B  # noqa: E402
from controllers import enrollment_core as C  # noqa: E402
from routers import enrollment_agent as AR  # noqa: E402
from routers import enrollment_engine as R  # noqa: E402
from tests.test_enrollment_core import E, TODAY, USER, env, us  # noqa: E402,F401

BOSS = {**USER, "role": 1}


@pytest.fixture
def ai(monkeypatch):
    """form: what the AI answers; calls: what was sent to it."""
    class Fake:
        form, provider, calls = {}, A.ai_provider.LOCAL, []

    fake = Fake()
    fake.calls = []

    async def current(db):
        return {"provider": fake.provider}

    async def chat(ai, system, user, schema, max_tokens=0, **kw):
        fake.calls.append(user)
        if isinstance(fake.form, Exception):
            raise fake.form
        return fake.form
    monkeypatch.setattr(A.ai_provider, "current", current)
    monkeypatch.setattr(A.ai_provider, "chat_json", chat)
    return fake


def queue(env):
    q = env.run(AR.get_queue(env.db, USER))
    return q, {i["key"]: i["count"] for i in q["items"]}


def ask(env, words):
    return env.run(AR.ask(AR.Question(question=words), env.db, USER))


def teach(env, ai, words, form=None):
    ai.form = form or {}
    r = env.run(AR.add_rule(AR.RuleText(text=words), env.db, USER))
    return env.run(AR.read_rule(r["id"], env.db, USER))


def answer(env, kind, esi, **kw):
    kw = {"reason_code": None, "reason": None, "effective_date": None, "tracking_no": None, **kw}
    return env.run(A.lifecycle.record(env.db, {"tran_type": kind, "esi_id": esi, **kw}, USER, "manual"))


def rejected(env, **kw):
    sid = env.conf(E[0], customer_email="a@example.test")
    res = env.ercot(sid)
    env.run(R.submit_batch(res["batch_no"], env.db, USER))
    a = answer(env, "reject", E[0], reason_code="ZZ9", reason="Something is wrong", **kw)
    assert a["status"] == "applied"
    return sid, a["id"]


def test_batches_ready_blocked_and_a_yes(env, ai):
    new = env.conf(E[0])
    env.contract(E[1], TODAY - timedelta(days=300), TODAY + timedelta(days=30))
    taken = env.conf(E[1])                                  # someone is already there
    renew = env.conf(E[1], "Renewal", TODAY + timedelta(days=30))
    nothing_to_renew = env.conf(E[2], "Renewal")
    odd = env.conf(E[3], "Whatever")
    q, n = queue(env)
    g = {k: {x["sid"] for x in q["groups"][k]} for k in ("ercot", "internal", "blocked", "rejected")}
    assert g == {"ercot": {new}, "internal": {renew}, "blocked": {taken, nothing_to_renew, odd}, "rejected": set()}
    assert (n["ercot"], n["internal"], n["blocked"]) == (1, 1, 3)
    assert all(x["reason"] for x in q["groups"]["blocked"])
    assert not env.homes(E[0])                              # looking changes nothing
    # what the list calls ready, the engine takes
    assert env.ercot(new)["inserted"] == 1 and env.internal(renew)["inserted"] == 1
    _, n = queue(env)
    assert "ercot" not in n and "internal" not in n and n["unsent"] >= 1


def test_an_esi_id_outside_the_ercot_list_is_flagged_not_blocked(env, ai):
    good, short = env.conf(E[0]), env.conf("1234")
    moving, none = env.conf("8" * 17, "Assignment"), env.conf("")
    q, n = queue(env)
    g = q["groups"]
    assert {x["sid"]: x["not_listed"] for x in g["ercot"]} == {good: False, short: True}
    assert {x["sid"]: x["not_listed"] for x in g["internal"]} == {moving: True}
    assert [(x["sid"], x["not_listed"]) for x in g["blocked"]] == [(none, False)]
    assert (n["not_listed"], n["ercot"]) == (2, 1) and "internal" not in n      # flagged ones are not called ready
    # a person may still send one after checking it, and the batch says it again
    res = env.ercot(good, short)
    assert res["inserted"] == 2 and not res["skipped"] and env.homes("1234")[0]["status"] == "pending"
    assert any("not in the ERCOT ESI ID list" in x["reason"] for x in res["notes"])
    # the flag goes once the list has the meter
    env.x("INSERT INTO esi_id_master (esi_id, duns) VALUES (:e, '957877905')", e="8" * 17)
    q, n = queue(env)
    assert not q["groups"]["internal"][0]["not_listed"] and n["internal"] == 1 and "not_listed" not in n


def test_send_ahead_and_wait_rules_change_the_list(env, ai):
    far = TODAY + timedelta(days=20)
    while far.weekday() > 4:
        far += timedelta(days=1)
    sid = env.conf(E[0], start=far, asap=0)
    q, n = queue(env)
    if q["groups"]["ercot"]:                                # not a holiday or other refused day
        r = teach(env, ai, "Send enrollments 10 days before they start",
                  {"kind": "SETTING", "setting_key": "send_ahead_days", "setting_value": "10", "understood": "x",
                   "question": None})
        assert r["kind"] == "SETTING" and r["setting_value"] == "10" and "within 10 days" in r["understood"]
        assert queue(env)[1]["ercot"] == 1                  # a draft changes nothing
        env.run(AR.approve_rule(r["id"], env.db, BOSS))
        q, n = queue(env)
        assert "ercot" not in n and [x["sid"] for x in q["groups"]["later"]] == [sid]


def test_a_far_start_is_listed_as_waiting(env, ai):
    sid = env.conf(E[0], start=TODAY + timedelta(days=60), asap=0)
    q, n = queue(env)
    assert [(x["sid"], x["reason"]) for x in q["groups"]["later"]] == [
        (sid, f"Can be sent from {us(TODAY + timedelta(days=30))}")] and "ercot" not in n


def test_no_answer_after_the_wait(env, ai):
    res = env.ercot(env.conf(E[0]))
    env.run(R.submit_batch(res["batch_no"], env.db, USER))
    assert "no_answer" not in queue(env)[1]
    env.x("UPDATE enrollment_batches SET submitted_at = NOW() - INTERVAL 5 DAY")
    assert queue(env)[1]["no_answer"] == 1


def test_the_list_opens_when_the_batch_table_has_another_collation(env, ai):
    """Live has enrollment_batches in another collation than enrollment_masterroll."""
    env.x("ALTER TABLE enrollment_batches CONVERT TO CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    res = env.ercot(env.conf(E[0]))
    env.run(R.submit_batch(res["batch_no"], env.db, USER))
    env.x("UPDATE enrollment_batches SET submitted_at = NOW() - INTERVAL 5 DAY")
    assert queue(env)[1]["no_answer"] == 1


def test_reject_is_explained_fixed_and_sent_again(env, ai):
    sid, rid = rejected(env)
    q, n = queue(env)
    assert n["rejected"] == 1 and "ercot" not in n and q["groups"]["rejected"][0]["response_id"] == rid
    x = env.run(AR.get_reject(rid, env.db, USER))
    assert x["code"] == "ZZ9" and x["ercot_reason"] == "Something is wrong" and x["meaning"] is None and x["pending"]
    assert x["teach"] == "ZZ9"                              # it does not guess what a code means
    r = teach(env, ai, "ZZ9 means the zip code did not match")
    assert (r["kind"], r["setting_key"]) == ("REJECT", "ZZ9") and not ai.calls
    env.run(AR.approve_rule(r["id"], env.db, BOSS))
    x = env.run(AR.get_reject(rid, env.db, USER))
    assert "zip code" in x["meaning"]["text"] and x["teach"] is None
    assert "zip code" in ask(env, "what is ZZ9?")["answer"]
    assert env.ercot(sid)["inserted"] == 1                  # sent again: off the list
    assert "rejected" not in queue(env)[1]
    with pytest.raises(HTTPException) as e:
        env.run(AR.get_reject(999, env.db, USER))
    assert e.value.status_code == 404


def test_meter_checks_on_a_reject(env, ai):
    _, rid = rejected(env)
    env.x("UPDATE esi_id_master SET status = 'De-Energized', switch_hold_indicator = 'Y' WHERE esi_id = :e", e=E[0])
    bad = " ".join(c["text"] for c in env.run(AR.get_reject(rid, env.db, USER))["checks"] if not c["ok"])
    assert "De-Energized" in bad and "switch hold" in bad
    env.x("DELETE FROM esi_id_master WHERE esi_id = :e", e=E[0])
    bad = " ".join(c["text"] for c in env.run(AR.get_reject(rid, env.db, USER))["checks"] if not c["ok"])
    assert "not in our ERCOT meter list" in bad


def test_customer_questions_never_reach_the_ai(env, ai):
    sid = env.conf(E[0])
    env.ercot(sid)
    cid = env.homes(E[0])[0]["customer_id"]
    for words in (f"what happened with {E[0]}?", f"status of {cid}", f"where is confirmation {sid}"):
        s = ask(env, words)["stories"]
        assert [x["esi_id"] for x in s] == [E[0]] and "enrolled, not sent yet" in s[0]["lines"][0]
    assert "found no" in ask(env, "what about 99999999999?")["answer"]
    env.run(AR.ask(AR.Question(question="write to joe@example.test about a renewal"), env.db, USER))
    assert not ai.calls


def test_confirmation_steps(env, ai):
    log = lambda sid, action: env.x("INSERT INTO confirmation_audit_log (sid, action, action_at)"   # noqa: E731
                                    " VALUES (:s, :a, '2026-12-01 10:00:00')", s=sid, a=action)
    sent = env.conf(f"{E[0]},{E[1]}", contract_no="2612010101", contract_received=1)
    unsent = env.conf(E[2])
    log(sent, "created"), log(sent, "sent"), log(unsent, "created"), log(777, "deleted")
    by_sid = lambda words: {c["sid"]: " | ".join(c["lines"]) for c in ask(env, words)["confirmations"]}   # noqa: E731
    for words in (f"was confirmation {sent} signed?", "status of contract number 2612010101", f"what about {E[1]}"):
        got = by_sid(words)
        assert list(got) == [sent] and "emailed on 12/01/2026" in got[sent]
        assert "received/signed yes" in got[sent] and "Not enrolled yet: 2" in got[sent]
    assert "no email recorded" in by_sid(f"confirmation {unsent}")[unsent]
    assert by_sid("confirmation 777") == {777: "Deleted on 12/01/2026"}
    assert "found no" in ask(env, "confirmation 778")["answer"]
    a = ask(env, "Which confirmations are not signed?")["answer"]
    assert a.endswith(f": 1. Numbers: {unsent}.")
    assert ask(env, "any confirmations not sent yet?")["answer"].endswith(f": 1. Numbers: {unsent}.")
    env.ercot(sent)
    assert "Enrolled: 2" in by_sid(f"confirmation {sent}")[sent]
    assert not ai.calls
    ai.form = RuntimeError("down")
    assert "does not collect a signature" in ask(env, "How does a customer sign a confirmation?")["answer"]


def test_not_signed_warns_and_blocks_nothing(env, ai):
    signed, unsigned = env.conf(E[0], contract_received=1), env.conf(E[1])
    rows = queue(env)[0]["groups"]["ercot"]
    assert {r["sid"]: r["not_signed"] for r in rows} == {signed: False, unsigned: True}
    assert env.ercot(unsigned)["inserted"] == 1


def test_general_questions(env, ai):
    # the AI only picks the topic: words of its own are never shown
    ai.form = {"known": True, "answer": "Made up", "topics": ["renewal", "nonsense"], "rules": [99]}
    a = ask(env, "Does a renewal go to ERCOT?")
    assert a["answer"] == A.TOPICS["renewal"][2] and a["sources"] == [A.TOPICS["renewal"][0]]
    # an answer that points to nothing, or a failing AI, falls back to the code's own
    ai.form = {"known": True, "answer": "Made up", "topics": [], "rules": [99]}
    assert ask(env, "Does a renewal go to ERCOT?")["by"] == "code"
    ai.form = RuntimeError("down")
    a = ask(env, "Does a renewal go to ERCOT?")
    assert "customer ID" in a["answer"] and a["note"]
    ai.form = {"known": False, "answer": "", "topics": [], "rules": []}
    assert "Rulebook" in ask(env, "zebra giraffe?")["answer"]


def test_cloud_ai_gets_questions_only_after_a_rule(env, ai):
    ai.provider = next(p for p in A.ai_provider.SHOWN if p != A.ai_provider.LOCAL)
    assert ask(env, "Does a renewal go to ERCOT?")["by"] == "code" and not ai.calls
    r = teach(env, ai, "The cloud AI may read staff questions",
              {"kind": "SETTING", "setting_key": "cloud_questions", "setting_value": "on", "understood": "x",
               "question": None})
    assert "leaves your server" in r["understood"]
    env.run(AR.approve_rule(r["id"], env.db, BOSS))
    ai.calls.clear()
    ai.form = {"known": True, "topics": ["renewal"], "rules": []}
    assert ask(env, "Does a renewal go to ERCOT?")["by"] != "code" and len(ai.calls) == 1


def test_rulebook(env, ai):
    form = {"kind": "SETTING", "setting_key": "answer_wait_days", "understood": "x", "question": None}
    assert teach(env, ai, "Wait 90 days for ERCOT", {**form, "setting_value": "90"})["kind"] == "LOCKED"
    assert teach(env, ai, "Wait a while for ERCOT", {**form, "setting_value": "5"})["kind"] == "UNCLEAR"  # AI's own number
    locked = teach(env, ai, "Send batches without asking", {**form, "kind": "LOCKED", "setting_value": None})
    with pytest.raises(HTTPException) as e:
        env.run(AR.approve_rule(locked["id"], env.db, BOSS))
    assert e.value.status_code == 409
    for private in (f"Skip {E[0]}", "Write to joe@example.test"):
        with pytest.raises(HTTPException):
            env.run(AR.add_rule(AR.RuleText(text=private), env.db, USER))
    one = teach(env, ai, "Wait 5 days for ERCOT", {**form, "setting_value": "5"})
    with pytest.raises(HTTPException) as e:
        env.run(AR.approve_rule(one["id"], env.db, USER))   # not a manager
    assert e.value.status_code == 403
    env.run(AR.approve_rule(one["id"], env.db, BOSS))
    two = teach(env, ai, "Wait 6 days for ERCOT", {**form, "setting_value": "6"})
    env.run(AR.approve_rule(two["id"], env.db, BOSS))
    out = env.run(AR.get_rules(env.db, BOSS))
    assert {r["id"]: r["status"] for r in out["rules"]}[one["id"]] == "RETIRED"      # replaced
    assert next(s for s in out["settings"] if s["key"] == "answer_wait_days")["value"] == 6
    env.run(AR.retire_rule(two["id"], AR.RetireRule(why="no"), env.db, BOSS))
    assert env.run(B.settings(env.db))[0]["answer_wait_days"] == 3
    assert B.reject_code("This means nothing") is None and B.reject_code("code A13 is other") == "A13"


def test_email_drafts(env, ai):
    rejected(env)
    new = lambda t="rejected": env.run(AR.new_email(AR.NewEmail(template=t, esi_id=E[0]), env.db, USER))  # noqa: E731
    d = new()["email"]
    assert d["to_address"] == "a@example.test" and "Something is wrong" in d["body"] and d["audience"] == "CUSTOMER"
    assert "{" not in d["body"] and new()["existing"]       # not written twice
    assert queue(env)[1]["emails"] == 1
    with pytest.raises(HTTPException):
        new("started")
    text_ = AR.EmailText(to_address="", subject="S", body="B")
    env.run(AR.change_email(d["id"], text_, env.db, USER))
    with pytest.raises(HTTPException) as e:
        env.run(AR.approve_email(d["id"], env.db, USER))
    assert e.value.status_code == 409                       # no address
    env.run(AR.change_email(d["id"], AR.EmailText(to_address="b@example.test", subject="S", body="B"), env.db, USER))
    assert env.run(AR.approve_email(d["id"], env.db, USER))["email"]["status"] == "APPROVED"
    with pytest.raises(HTTPException):
        env.run(AR.discard_email(d["id"], env.db, USER))
    assert "emails" not in queue(env)[1]


def test_service_started_email(env, ai):
    env.ercot(env.conf(E[0], customer_email="a@example.test"))
    h, = env.homes(E[0])
    env.activate(h["customer_id"])
    d = env.run(AR.new_email(AR.NewEmail(template="started", esi_id=E[0]), env.db, USER))["email"]
    assert C.us_date(TODAY) in d["body"] and h["customer_id"] in d["body"]
