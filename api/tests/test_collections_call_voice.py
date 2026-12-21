import pytest
"""Which voice speaks a test call, and the name the agent gives."""
import os

from controllers import collections_calls as calls
from utils.voice import cartesia


def test_iris_is_an_american_voice_of_her_own():
    assert cartesia.voice_id("en", "iris") == cartesia.AGENTS["iris"]["voice"]
    assert cartesia.voice_id("en", "iris") != cartesia.voice_id("en", "siya")
    assert cartesia.AGENTS["iris"]["accent"] == "American"


def test_spanish_keeps_its_one_voice_whoever_is_picked():
    assert cartesia.voice_id("es", "iris") == cartesia.voice_id("es", "siya")


def test_the_agent_says_the_name_of_the_voice(monkeypatch):
    monkeypatch.delenv("COLLECTIONS_AGENT_NAME", raising=False)
    assert calls._agent_name("iris") == "Iris"
    assert calls._agent_name("siya") == "Siya"
    monkeypatch.setenv("COLLECTIONS_AGENT_NAME", "Maya")
    assert calls._agent_name("iris") == "Iris"      # the server's name is Siya's, not Iris's


def test_an_old_or_unknown_call_falls_back_to_siya():
    assert calls._agent({}) == "siya"
    assert calls._agent({"agent": "nobody"}) == "siya"
    assert calls._agent({"agent": "iris"}) == "iris"


def test_saved_voices_are_kept_apart():
    a = calls._saved_sound("Hello", "en", True, "siya")
    b = calls._saved_sound("Hello", "en", True, "iris")
    assert a != b


def test_starting_a_call_reaches_the_account_with_either_voice():
    """start() takes the voice as `speaker`: a parameter called `agent` once hid the agent module and broke every call."""
    import inspect
    params = inspect.signature(calls.start).parameters
    assert "speaker" in params and "agent" not in params
    assert "agent" not in inspect.signature(calls._facts).parameters
    assert hasattr(calls.agent, "_gather")


def test_words_in_another_script_are_read_again():
    assert calls._other_script("سیریز شو میں دل")
    assert calls._other_script("मैं भुगतान")
    assert not calls._other_script("No, I don't want to pay.")
    assert not calls._other_script("Sí, señor, pagaré el miércoles")


def test_a_refusal_is_asked_about_before_the_goodbye():
    from utils import collections_call as cc
    from datetime import date
    f = cc.CallFacts(company="Demo Co", customer_name="Pat", residential=True, total_due=100.0, days_late=9,
                     track="ACTIVE", today=date(2026, 12, 21), dnp_date=None, bounced=False, autopay=False,
                     service_address="", pay_website="demo.test", pay_phone="", pay_address="")
    st = {**cc.new_state(), "verified": True}
    out = cc.system_prompt(f, st)
    assert "If they refuse to pay, do not end the call yet" in out
    assert "one way to pay before your goodbye" in out


def _facts(**kw):
    from utils import collections_call as cc
    from datetime import date
    base = dict(company="Demo Co", customer_name="Pat", residential=True, total_due=100.0, days_late=9,
                track="ACTIVE", today=date(2026, 12, 21), dnp_date=None, bounced=False, autopay=False,
                service_address="", pay_website="demo.test", pay_phone="1-800-555-0100", pay_address="")
    return cc.CallFacts(**{**base, **kw})


def test_a_goodbye_with_nothing_agreed_says_how_to_pay():
    from utils import collections_call as cc
    st = {**cc.new_state(), "verified": True}
    assert cc.with_way_to_pay("Goodbye.", _facts(), st) == "You can pay online at demo.test. Goodbye."
    assert cc.with_way_to_pay("Pay at demo.test. Bye.", _facts(), st) == "Pay at demo.test. Bye."
    assert cc.with_way_to_pay("Goodbye.", _facts(pay_website=""), st).startswith("You can pay by phone")
    es = {**st, "lang": "es"}
    assert cc.with_way_to_pay("Adiós.", _facts(), es).startswith("Puede pagar en línea")


def test_no_way_to_pay_is_added_after_a_promise_a_handoff_or_before_the_person_is_confirmed():
    from utils import collections_call as cc
    st = {**cc.new_state(), "verified": True}
    assert cc.with_way_to_pay("Goodbye.", _facts(), {**st, "promise": {"date": "2026-12-24"}}) == "Goodbye."
    assert cc.with_way_to_pay("Goodbye.", _facts(), {**st, "handoff": {"kind": "STOP_CALLS"}}) == "Goodbye."
    assert cc.with_way_to_pay("Goodbye.", _facts(), cc.new_state()) == "Goodbye."


def test_the_ai_setting_shows_numbered_models_not_their_names():
    from utils import ai_provider as ap
    installed = ["alpha:7b", "beta:3b"]
    out = ap.shown({"provider": ap.LOCAL, "local_model": "beta:3b"}, {"running": True, "models": installed})
    assert out == {"provider": "SERVER", "local_model": "Model 2", "local": {"running": True, "models": ["Model 1", "Model 2"]}}
    assert ap.shown({"provider": ap.OPENAI, "local_model": "gone"}, {"models": []})["provider"] == "CLOUD"
    assert "alpha" not in str(ap.shown({"provider": ap.LOCAL, "local_model": "x"}, {"models": installed}))
    assert ap.unshown("server", "Model 2", installed) == (ap.LOCAL, "beta:3b")
    assert ap.unshown("CLOUD", None, installed) == (ap.OPENAI, None)
    for bad in (("OPENAI", None), ("SERVER", "Model 3"), ("SERVER", "alpha:7b")):
        with pytest.raises(ValueError):
            ap.unshown(*bad, installed)


def test_the_page_is_told_premium_or_standard_voice_never_the_company():
    from controllers import collections_calls as calls
    assert calls.voice_name() in ("PREMIUM", "STANDARD")
