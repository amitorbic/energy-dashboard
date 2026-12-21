"""The rulebook: settings a company's rules may change, and their locked ranges."""
from datetime import date, timedelta

import pytest

from controllers import collections_rules as rules
from utils import collections_playbook as pb
from utils import collections_reply as rp

TODAY = date(2026, 12, 18)


def ago(n):
    return TODAY - timedelta(days=n)


def dnp_ready(**kw):
    base = dict(account_id=1, track="ACTIVE", segment="office_professional", total_due=500.0, days_late=12,
                has_email=True, has_phone=True, has_broker=True,
                steps_done={"A1_REMINDER": ago(10), "A2_CALL": ago(7), "A3_FINAL": ago(3), "A4_BROKER": ago(3)})
    base.update(kw)
    return pb.Facts(**base)


@pytest.mark.parametrize("key,value,want", [
    ("adjustments_skip_dnp", "on", True),
    ("adjustments_skip_dnp", "Off", False),
    ("adjustments_tolerance", "$5", 5.0),
    ("dnp_min_balance", "75", 75.0),
    ("dnp_min_balance", "50", 50.0),
])
def test_allowed_values(key, value, want):
    assert pb.check_knob(key, value) == want


@pytest.mark.parametrize("key,value", [
    ("dnp_min_balance", "25"),          # below the state's own floor: never lowered
    ("dnp_min_balance", "5000"),
    ("adjustments_tolerance", "100"),
    ("adjustments_skip_dnp", "maybe"),
    ("dnp_notice_days", "1"),           # not a setting at all
])
def test_values_outside_the_locked_range_are_refused(key, value):
    with pytest.raises(ValueError):
        pb.check_knob(key, value)


def test_no_rules_is_the_built_in_playbook():
    f = dnp_ready(total_due=85.0, adjustments_due=85.0)
    assert pb.decide(f, TODAY).step_key == pb.decide(f, TODAY, pb.NO_TUNING).step_key == "WATCH_ADJUSTMENTS"


def test_rule_can_turn_off_the_adjustments_exception():
    t = pb.Tuning({"adjustments_skip_dnp": False}, {"adjustments_skip_dnp": 7})
    assert pb.decide(dnp_ready(total_due=85.0, adjustments_due=85.0), TODAY, t).step_key == "A5_DNP_REVIEW"


def test_rule_raises_the_small_balance_floor_and_is_named():
    t = pb.Tuning({"dnp_min_balance": 100.0}, {"dnp_min_balance": 9})
    d = pb.decide(dnp_ready(total_due=85.0), TODAY, t)
    assert d.step_key == "WATCH_SMALL"
    assert any("rule #9" in r for r in d.reasons)


def test_floor_can_never_go_below_the_state():
    t = pb.Tuning({"dnp_min_balance": 10.0})          # even if a bad value got stored
    assert pb.decide(dnp_ready(total_due=40.0), TODAY, t).step_key == "WATCH_SMALL"


def test_tolerance_counts_a_short_payment_as_paid():
    f = dnp_ready(total_due=89.0, adjustments_due=85.0)      # $4 of the bill unpaid
    assert pb.decide(f, TODAY).step_key == "A5_DNP_REVIEW"
    t = pb.Tuning({"adjustments_tolerance": 5.0})
    assert pb.decide(f, TODAY, t).step_key == "WATCH_ADJUSTMENTS"


def test_agent_instructions_list_settings_and_locked_parts():
    s = rules._system(pb.NO_TUNING)
    for k in pb.KNOBS:
        assert k in s
    for t in rules.LOCKED_TOPICS:
        assert t in s


def test_schema_only_offers_real_settings():
    keys = rules.SCHEMA["schema"]["properties"]["setting_key"]["enum"]
    assert set(keys) - {None} == set(pb.KNOBS)


def test_guidance_goes_into_the_email_reader_after_the_fixed_rules():
    from utils import collections_call as cc
    f = cc.CallFacts(company="TestCo", customer_name="Test Person", residential=True, total_due=100.0,
                     days_late=5, track="ACTIVE", today=TODAY, dnp_date=None)
    plain, taught = rp.system_prompt(f), rp.system_prompt(f, ("A mailed check counts as PAID.",))
    assert "mailed check" not in plain
    assert taught.startswith(plain) and taught.endswith("- A mailed check counts as PAID.")


def test_rule_text_is_cleaned_and_limited():
    assert rules._clean("  two   words here ") == "two words here"
    with pytest.raises(ValueError):
        rules._clean("hi")
    with pytest.raises(ValueError):
        rules._clean("x" * 1001)


def test_out_of_range_is_told_apart_from_a_missing_value():
    with pytest.raises(pb.OutOfRange):
        pb.check_knob("dnp_min_balance", "25")
    with pytest.raises(ValueError) as e:
        pb.check_knob("dnp_min_balance", None)
    assert not isinstance(e.value, pb.OutOfRange)


def test_amounts_are_read_from_the_rule_itself():
    assert pb.amounts_in("No notice under $75 or $1,200.50.") == {75.0, 1200.5}
    assert rules._same_amount("$75", {75.0}) and not rules._same_amount("0.75", {75.0})


def test_effect_is_written_by_the_code():
    assert "NO disconnect notice" in pb.effect("adjustments_skip_dnp", True)
    assert "DOES get a disconnect notice" in pb.effect("adjustments_skip_dnp", False)
    assert pb.effect("dnp_min_balance", 75.0).endswith("$75.00.")


def test_notice_words_send_guidance_to_the_settings_check():
    assert rules._NOTICE_WORDS.search("so no disconnect notice for those")
    assert not rules._NOTICE_WORDS.search("A mailed check counts as paid.")


def _call_facts(**kw):
    from utils import collections_call as cc
    base = dict(company="TestCo", customer_name="Test Person", residential=True, total_due=100.0, days_late=5,
                track="ACTIVE", today=TODAY, dnp_date=None)
    return cc.CallFacts(**{**base, **kw})


def test_calls_follow_approved_rules_in_both_phases():
    from utils import collections_call as cc
    plain = _call_facts()
    taught = _call_facts(rules=("Say the amount once.",))
    for verified in (False, True):
        state = {**cc.new_state(), "verified": verified}
        a, b = cc.system_prompt(plain, state), cc.system_prompt(taught, state)
        assert "Say the amount once." not in a
        assert b.startswith(a) and b.endswith("- Say the amount once.")
        assert "never override" in b


def test_call_rules_are_their_own_kind_and_can_be_approved():
    assert "CALL" in rules.KINDS and "CALL" in rules.FOLLOWED
    assert "CALL" in rules.SCHEMA["schema"]["properties"]["kind"]["enum"]
    assert "phone calls" in rules._system(pb.NO_TUNING)
