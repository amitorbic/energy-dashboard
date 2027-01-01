"""Calls the enrollment agent answers. The AI is faked and only picks from
lists; nothing leaves the machine."""
import json
import os
from datetime import date

import pytest
from fastapi import HTTPException

os.environ.setdefault("OPENAI_API_KEY", "not-used-in-tests")
from controllers import enrollment_calls as K                     # noqa: E402
from routers import enrollment_agent as AR                        # noqa: E402
from tests.test_enrollment_core import E, USER, env               # noqa: E402,F401
from utils import enrollment_call as ec                           # noqa: E402

DAY = date(2026, 6, 1)


@pytest.fixture
def ai(monkeypatch):
    class Fake:
        picked, sent = {}, []

    fake = Fake()
    fake.sent = []

    class Completions:
        async def create(self, **kw):
            fake.sent.append(json.dumps(kw["messages"]))
            if isinstance(fake.picked, Exception):
                raise fake.picked
            m = type("M", (), {"content": json.dumps(fake.picked)})
            return type("R", (), {"choices": [type("C", (), {"message": m})]})

    monkeypatch.setattr(K, "_client", type("X", (), {"chat": type("Y", (), {"completions": Completions()})}))

    async def nothing():
        return None
    monkeypatch.setattr(K, "_warm_up", nothing)
    return fake


def begin(env, cid="DEMO-E1003", caller="CUSTOMER", purpose="general", who=USER):
    return env.run(AR.start_call(AR.CallStart(customer_id=cid, caller=caller, purpose=purpose), env.db, who))


def say(env, ai, call, words, **picked):
    ai.picked = picked
    return env.run(AR.call_turn(call["id"], words, env.db, USER))


def facts(**kw):
    return ec.Facts(**{"company": "Test Co", "customer_name": "Pat Rivera", "customer_id": "DEMO-E1",
                       "esi_id": "99990000000001001", "today": DAY, **kw})


def test_every_line_is_in_both_languages():
    assert ec.SAY["en"].keys() == ec.SAY["es"].keys()
    assert all(len(v) == 3 and all(v) for v in [*ec.TOPICS.values(), *ec.REQUESTS.values()])
    assert not set(ec.FACT_ACTS) & (set(ec.REQUESTS) | set(ec.TALK_ACTS) | set(ec.TOPICS))


def test_facts_say_only_what_the_system_has():
    en, es = ec.new_state("STAFF"), {**ec.new_state("STAFF"), "lang": "es"}
    f = facts(status="submitted", wanted_start=date(2026, 6, 10))
    assert ec.fact("start", f, en) == "The date asked for is June 10, 2026; ERCOT has not confirmed it yet."
    assert "10 de junio de 2026" in ec.fact("start", f, es)
    f = facts(status="submitted", accepted=True, ercot_start=date(2026, 6, 12))
    assert ec.fact("status", f, en) == ("ERCOT accepted the enrollment. ERCOT scheduled the start for June 12, 2026.")
    f = facts(status="going_final", service_end=date(2026, 5, 20))
    assert "ended on May 20, 2026" in ec.fact("end", f, en)
    assert ec.fact("start", facts(status="cancelled", ercot_start=DAY), en) == "There is no start date right now."
    assert "no start date" in ec.fact("start", facts(), en) and "no address" in ec.fact("address", facts(), en)
    for status in ("pending", "submitted", "active", "going_final", "closed", "cancelled", "rejected"):
        assert "no status" not in ec.fact("status", facts(status=status), en)


def test_a_rejected_enrollment_does_not_claim_its_dates_are_missing():
    f = ec.Facts(company="C", customer_name="N", customer_id="DEMO-1", esi_id="1", residential=False, status="rejected",
                 wanted_start=date(2026, 12, 15), contract_end=date(2027, 12, 14))
    for lang in ("en", "es"):
        said = ec.fact("contract", f, {"lang": lang, "caller": "STAFF"})
        assert "on record" not in said and "registradas" not in said and "2027" not in said


def test_the_ai_cannot_add_words_or_pick_outside_the_list():
    s, f = ec.new_state("STAFF"), facts(rules=((4, "We call back within a day."),))
    out = ec.reply({"acts": ["made up"], "topics": ["renewal", "nope"], "rules": [4, 99], "answer": "Yes, free power"},
                   "x", f, s)
    assert out == f"We call back within a day. {ec.TOPICS['renewal'][1]} Is there anything else?"
    s = ec.new_state()                                              # not confirmed yet: only who they are
    assert set(ec.choices(f, s)[0]) == {"yes", "no", "asked", "are_you_ai", "english", "spanish", "goodbye", "unclear"}
    assert ec.reply({"acts": ["status"]}, "where is it", f, s) == ec.SAY["en"]["only_customer"]


def test_a_customer_is_confirmed_before_anything_is_said(env, ai):
    c = begin(env, purpose="reject")
    assert "ERCOT" not in c["reply"] and "Sample Lane" not in c["reply"]
    r = say(env, ai, c, "Yes, that's me", acts=["yes"])
    assert r["reply"] == ec.SAY["en"]["ask_id"]
    sent = len(ai.sent)
    assert say(env, ai, c, "it is 12345")["reply"] == ec.SAY["en"]["id_wrong"]
    r = say(env, ai, c, "D E M O dash E 1 0 0 3")
    assert len(ai.sent) == sent                                     # the number is never sent to be sorted
    assert "ERCOT did not accept" in r["reply"] and "D01" not in r["reply"] and "zip" not in r["reply"]
    r = env.run(AR.end_call(c["id"], env.db, USER))
    assert r["result"]["outcome"] == "Passed to a colleague"
    assert [q["kind"] for q in env.q("SELECT kind FROM enrollment_call_requests")] == ["PERSON"]


def test_what_is_asked_before_the_id_is_not_lost(env, ai):
    c = begin(env, "DEMO-E1001", purpose="status")
    r = say(env, ai, c, "Yes, this is Pat, please cancel it", acts=["yes", "asked"])
    assert r["reply"] == ec.SAY["en"]["ask_id"]                     # nothing is done before that
    r = say(env, ai, c, "DEMO-E1001", acts=["CANCEL"])
    assert r["reply"].startswith(ec.SAY["en"]["id_ok"]) and "sent to ERCOT" in r["reply"]
    assert "nothing is cancelled yet" in r["reply"] and r["reply"].count("anything else") == 1
    assert "DEMO-E1001" not in ai.sent[-1]
    env.run(AR.end_call(c["id"], env.db, USER))
    q = env.q("SELECT kind, details FROM enrollment_call_requests")
    assert [(x["kind"], x["details"]) for x in q] == [("CANCEL", "Yes, this is Pat, please cancel it")]


def test_wrong_ids_and_strangers_end_the_call(env, ai):
    c = begin(env)
    say(env, ai, c, "yes", acts=["yes"])
    for _ in range(2):
        assert not say(env, ai, c, "777")["ended"]
    r = say(env, ai, c, "888")
    assert r["ended"] and r["result"]["outcome"] == "Customer or ESI ID not confirmed"
    with pytest.raises(HTTPException) as e:
        say(env, ai, c, "hello")
    assert e.value.status_code == 409
    r = say(env, ai, begin(env), "no, wrong number", acts=["no"])
    assert r["ended"] and r["result"]["outcome"] == "Caller not confirmed"


def test_staff_hear_the_reason_and_what_the_company_taught(env, ai):
    env.x("INSERT INTO enrollment_agent_rules (rule_text, status, kind, setting_key, created_by) VALUES "
          "('D01 means the zip code is wrong.', 'APPROVED', 'REJECT', 'D01', 't')")
    env.x("INSERT INTO enrollment_agent_rules (rule_text, status, kind, created_by) VALUES "
          "('Oncor priority move-ins need approval.', 'APPROVED', 'GUIDANCE', 't')")
    c = begin(env, caller="STAFF", purpose="reject")
    assert "with code D01" in c["reply"] and "D01 means the zip code is wrong." in c["reply"]
    rule = env.q("SELECT id FROM enrollment_agent_rules WHERE kind = 'GUIDANCE'")[0]["id"]
    r = say(env, ai, c, "Oncor priority?", acts=[], topics=[], rules=[rule])
    assert r["reply"] == "Oncor priority move-ins need approval. Is there anything else?"
    r = say(env, ai, c, "¿Cuándo empieza el servicio?", acts=["start"])
    assert r["language"] == "es" and r["reply"].startswith("Por ahora no hay fecha de inicio.")
    assert "Oncor" not in json.loads(ai.sent[-1])[0]["content"]     # rules are English only


def test_requests_wait_for_a_person_and_change_nothing(env, ai):
    c = begin(env, "DEMO-E1006", caller="STAFF")
    before = env.q("SELECT COUNT(*) n FROM enrollment_masterroll")[0]["n"]
    r = say(env, ai, c, "Cancel it, and why is the bill so high?", acts=["CANCEL", "BILLING"])
    assert "nothing is cancelled yet" in r["reply"] and "billing team" in r["reply"]
    say(env, ai, c, "Really cancel it", acts=["CANCEL"])
    r = say(env, ai, c, "that's all", acts=["goodbye"])
    assert r["ended"] and r["result"]["requests"] == 2
    p = env.run(AR.get_calls(env.db, USER))
    cancel = next(q for q in p["requests"] if q["kind"] == "CANCEL")
    assert cancel["details"] == "Cancel it, and why is the bill so high?\nReally cancel it"
    env.run(AR.decide_request(cancel["id"], AR.Decision(done=True, note="did it"), env.db, USER))
    with pytest.raises(HTTPException) as e:
        env.run(AR.decide_request(cancel["id"], AR.Decision(done=False), env.db, USER))
    assert e.value.status_code == 409
    assert env.q("SELECT COUNT(*) n FROM enrollment_masterroll")[0]["n"] == before


def test_unknown_goes_to_a_person_and_failures_save_nothing(env, ai):
    c = begin(env, "DEMO-E1004", caller="STAFF")
    assert say(env, ai, c, "hm", acts=["unclear"])["reply"] == ec.SAY["en"]["unclear"]
    assert "colleague will call back" in say(env, ai, c, "blah", acts=[])["reply"]
    ai.picked = RuntimeError("down")
    with pytest.raises(HTTPException) as e:
        env.run(AR.call_turn(c["id"], "secret", env.db, USER))
    assert e.value.status_code == 502
    kept = env.q("SELECT messages FROM enrollment_calls")[0]["messages"]
    assert "secret" not in kept and len(json.loads(kept)) == 5
    say(env, ai, c, "card 4111 1111 1111 1111", acts=["unclear"])
    assert "4111" not in env.q("SELECT messages FROM enrollment_calls")[0]["messages"] and "4111" not in ai.sent[-1]


def test_only_demo_customers_and_a_daily_limit(env, ai, monkeypatch):
    with pytest.raises(HTTPException) as e:
        begin(env, "10012345")
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:
        begin(env, "DEMO-NOBODY")
    assert e.value.status_code == 404
    monkeypatch.setenv("ENROLLMENT_CALLS_PER_DAY", "1,2")
    begin(env)
    with pytest.raises(HTTPException) as e:
        begin(env)
    assert "used your 1" in e.value.detail
    begin(env, who={"username": "b"})
    with pytest.raises(HTTPException) as e:
        begin(env, who={"username": "c"})
    assert "All 2" in e.value.detail


def test_a_demo_enrollment_in_the_database_works_too(env, ai):
    env.x("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, company_name, contract_start_date)"
          " VALUES ('DEMO', :e, 'DEMO-9', 'active', 'Made Up LLC', '2026-01-05')", e=E[0])
    env.x("INSERT INTO contract_renewal (premise_id, cust_id, status, account_type, contract_start_date,"
          " contract_end_date, premise_address, premise_city) VALUES (:e, 'DEMO-9', 'active', 'standalone',"
          " '2026-01-05', '01/04/2027', '1 Test St', 'Houston')", e=E[0])
    c = begin(env, "DEMO-9", caller="STAFF", purpose="contract")
    assert "January 5, 2026 to January 4, 2027" in c["reply"]
    assert "1 Test St, Houston" in say(env, ai, c, "where", acts=["address"])["reply"]
    assert "DEMO-9" in [x["customer_id"] for x in env.run(AR.get_calls(env.db, USER))["customers"]]
