"""The daily run's rules that need no database: lapsed steps, old sheets, why a person is needed."""
import json
from datetime import date, timedelta

from controllers.collections_agent import _facts_json, _need
from utils import collections_playbook as pb

FRI = date(2026, 12, 18)


def F(**kw):
    base = dict(account_id=1, track="ACTIVE", segment="office_professional", total_due=500.0,
                days_late=8, has_email=True, has_phone=True, has_broker=True)
    base.update(kw)
    return pb.Facts(**base)


def ago(n, today=FRI):
    return today - timedelta(days=n)


def test_call_lapses_when_the_final_reminder_is_due():
    done = {"A1_REMINDER": ago(7)}
    assert not pb.lapsed("A2_CALL", F(days_late=7, steps_done=done), FRI)   # final reminder is for day 8
    assert pb.lapsed("A2_CALL", F(days_late=8, steps_done=done), FRI)


def test_call_gets_a_working_day_first():
    # very late account: the call becomes due today, so it does not lapse today
    assert not pb.lapsed("A2_CALL", F(days_late=40, steps_done={"A1_REMINDER": ago(3)}), FRI)
    assert pb.lapsed("A2_CALL", F(days_late=40, steps_done={"A1_REMINDER": ago(4)}), FRI)
    # due on Saturday: nobody works the weekend, so it is still there on Monday
    mon = date(2026, 12, 21)
    late = F(days_late=40, steps_done={"A1_REMINDER": date(2026, 12, 16)})
    assert not pb.lapsed("A2_CALL", late, mon)
    assert pb.lapsed("A2_CALL", late, mon + timedelta(days=1))


def test_required_steps_never_lapse():
    for key in ("A1_REMINDER", "A3_FINAL", "A5_DNP_REVIEW", "I4_SECOND", "I4_THIRD", "I4B_FINAL", "I5_DEMAND",
                "I6_FINAL_NOTICE", "I6_FINAL_REVIEW", "RED_BOUNCE_CALL",
                "FIND_CONTACT", "HOLD_LEGAL"):
        assert not pb.lapsed(key, F(days_late=90), FRI)


def test_collection_call_on_final_bill_lapses_at_the_next_call():
    # calls are every other day: a missed one gives way to the next, not caught up
    done = {"I1_NOTICE": ago(2)}
    f = dict(track="INACTIVE", has_broker=False, steps_done=done)
    assert not pb.lapsed("I2_CALL", F(days_late=4, **f), FRI)
    assert pb.lapsed("I2_CALL", F(days_late=5, **f), FRI)


def test_skipped_step_does_not_push_the_next_one_back():
    done = {"A1_REMINDER": ago(7), "A2_CALL": FRI}
    assert pb.decide(F(steps_done=done, steps_skipped=("A2_CALL",)), FRI).due_on == FRI
    assert pb.decide(F(steps_done=done), FRI).due_on == FRI + timedelta(days=2)


def test_account_missing_from_the_latest_sheet_is_left_alone():
    d = pb.decide(F(off_sheet=True, last_bounce_on=ago(1)), FRI)
    assert d.step_key == "HOLD_SHEET" and d.channel == pb.NONE
    assert pb.decide(F(off_sheet=True, is_legal=True), FRI).step_key == "HOLD_LEGAL"
    # also when a disconnect is under way: the customer may have paid
    assert pb.decide(F(off_sheet=True, dnp_notice_sent_on=ago(20)), FRI).step_key == "HOLD_SHEET"


def test_facts_are_storable():
    d = json.loads(_facts_json(F(steps_done={"A2_CALL": FRI}, steps_skipped=("A2_CALL",))))
    assert d["steps_skipped"] == ["A2_CALL"]


def need(step, channel="EMAIL", recipient="CUSTOMER", draft=None, on=FRI, manager=0, email=True, broker="b@x.com"):
    row = dict(step_key=step, channel=channel, recipient=recipient, draft_status=draft,
               drafted_on=on if draft else None, draft_manager=manager, broker_email=broker)
    return _need(row, {"days_late": 8, "has_email": email}, FRI)


def test_why_a_person_is_needed():
    assert need("A2_CALL", "CALL")[0] == "CALL"
    assert need("A1_REMINDER", draft="NEEDS_REVIEW")[0] == "REVIEW"
    assert "manager" in need("I5_DEMAND", "HANDOFF", "MANAGER", draft="NEEDS_REVIEW", manager=1)[1]
    assert need("I6_FINAL_REVIEW", "HANDOFF", "MANAGER")[0] == "MANAGER"
    assert need("A5_DNP_REVIEW", "HANDOFF", "OPERATIONS")[0] == "DNP"
    assert need("A1_REMINDER", email=False)[0] == "CONTACT"
    assert need("A4_BROKER", recipient="BROKER", broker=None)[0] == "CONTACT"
    assert "discarded" in need("A1_REMINDER", draft="DISCARDED")[1]
    # a letter from an earlier past-due bill does not count
    assert "due" in need("A1_REMINDER", draft="DISCARDED", on=ago(60))[1]
