import asyncio
import json
from datetime import date, timedelta

import pytest

from utils import collections_playbook as pb

TODAY = date(2026, 12, 18)


def F(**kw):
    base = dict(account_id=1, track="ACTIVE", segment="office_professional", total_due=500.0,
                days_late=3, has_email=True, has_phone=True, has_broker=True)
    base.update(kw)
    return pb.Facts(**base)


def ago(n):
    return TODAY - timedelta(days=n)


def test_nothing_owed_no_decision():
    assert pb.decide(F(total_due=0), TODAY) is None


def test_first_step_is_reminder_due_today():
    d = pb.decide(F(), TODAY)
    assert d.step_key == "A1_REMINDER" and d.due_on == TODAY and d.channel == pb.EMAIL


def test_not_late_yet_is_upcoming():
    d = pb.decide(F(days_late=0), TODAY)
    assert d.step_key == "A1_REMINDER" and d.due_on == TODAY + timedelta(days=1)


def test_steps_run_in_order_even_when_very_late():
    # 40 days late but nothing done: still starts at the reminder, never jumps to DNP
    d = pb.decide(F(days_late=40), TODAY)
    assert d.step_key == "A1_REMINDER"


def test_gap_after_previous_step():
    d = pb.decide(F(days_late=12, steps_done={"A1_REMINDER": ago(1)}), TODAY)
    assert d.step_key == "A2_CALL" and d.due_on == ago(1) + timedelta(days=3)


def test_final_reminder_and_broker_on_day_8():
    done = {"A1_REMINDER": ago(7), "A2_CALL": ago(3)}
    d = pb.decide(F(days_late=8, steps_done=done), TODAY)
    assert d.step_key == "A3_FINAL" and d.due_on == TODAY
    with_final = dict(done, A3_FINAL=TODAY)
    b = pb.decide(F(days_late=8, steps_done=with_final), TODAY)
    assert b.step_key == "A4_BROKER" and b.due_on == TODAY       # same day as the final
    res = pb.decide(F(days_late=8, steps_done=with_final, segment="residential", autopay=True), TODAY)
    assert res.step_key == "A5_DNP_REVIEW" and res.due_on == TODAY + timedelta(days=2)


def test_reminder_not_due_before_day_1_and_final_not_before_day_8():
    d = pb.decide(F(days_late=4, steps_done={"A1_REMINDER": ago(3), "A2_CALL": ago(0)}), TODAY)
    assert d.step_key == "A3_FINAL" and d.due_on == TODAY + timedelta(days=4)


def _all_active_done(n=10):
    return {"A1_REMINDER": ago(n), "A2_CALL": ago(n - 2), "A3_FINAL": ago(n - 5), "A4_BROKER": ago(n - 5)}


def test_dnp_review_after_protocol():
    d = pb.decide(F(days_late=20, steps_done=_all_active_done()), TODAY)
    assert d.step_key == "A5_DNP_REVIEW" and d.recipient == pb.OPERATIONS and d.channel == pb.HANDOFF


def test_small_balance_never_goes_to_dnp():
    d = pb.decide(F(days_late=20, total_due=30, steps_done=_all_active_done()), TODAY)
    assert d.step_key == "WATCH_SMALL"


def test_unknown_state_disables_dnp():
    d = pb.decide(F(days_late=20, state_code="ZZ", steps_done=_all_active_done()), TODAY)
    assert d.step_key == "HOLD_STATE"
    assert any("No compliance profile" in r for r in d.reasons)


def test_notice_period_then_disconnect_review():
    w = pb.decide(F(days_late=30, dnp_notice_sent_on=ago(3), dnp_eligible_after=TODAY + timedelta(days=7)), TODAY)
    assert w.step_key == "WAIT_NOTICE" and w.channel == pb.NONE
    r = pb.decide(F(days_late=30, dnp_notice_sent_on=ago(12), dnp_eligible_after=ago(2)), TODAY)
    assert r.step_key == "A6_DISCONNECT_REVIEW" and r.recipient == pb.OPERATIONS


def test_residential_red_flags():
    late_no_autopay = pb.decide(F(segment="residential", autopay=False), TODAY)
    assert late_no_autopay.red_flag
    on_autopay = pb.decide(F(segment="residential", autopay=True), TODAY)
    assert not on_autopay.red_flag


def test_bounce_jumps_the_queue_once():
    d = pb.decide(F(segment="residential", autopay=True, last_bounce_on=ago(2)), TODAY)
    assert d.step_key == "RED_BOUNCE_CALL" and d.red_flag and d.due_on == TODAY
    after = pb.decide(F(segment="residential", autopay=True, last_bounce_on=ago(2),
                        steps_done={"RED_BOUNCE_CALL": ago(1)}), TODAY)
    assert after.step_key == "A1_REMINDER"


def test_holds_come_first():
    assert pb.decide(F(is_legal=True), TODAY).step_key == "HOLD_LEGAL"
    assert pb.decide(F(days_late=3783), TODAY).step_key == "HOLD_DATA"
    assert pb.decide(F(pending_approval="SEND_DNP_NOTICE"), TODAY).step_key == "WAIT_APPROVAL"


def test_billing_review_or_promise_does_not_change_the_steps_or_dates():
    for held in (dict(is_disputed=True), dict(promise_to_pay_on=TODAY + timedelta(days=3))):
        for kw in (dict(days_late=2), dict(days_late=5, steps_done={"A1_REMINDER": ago(4)}),
                   dict(days_late=8, steps_done={"A1_REMINDER": ago(7), "A2_CALL": ago(3)}),
                   dict(track="INACTIVE", days_late=12)):
            plain, d = pb.decide(F(**kw), TODAY), pb.decide(F(**kw, **held), TODAY)
            assert (d.step_key, d.due_on, d.priority_score) == (plain.step_key, plain.due_on, plain.priority_score)
            if "is_disputed" in held:
                assert d == plain      # collections never sees a billing review before the DNP


def test_billing_review_delays_only_the_dnp():
    done = _all_active_done()
    d = pb.decide(F(days_late=20, is_disputed=True, steps_done=done), TODAY)
    assert d.step_key == "WAIT_BILLING" and d.recipient == pb.OPERATIONS and d.channel == pb.NONE
    # a review opened after the notice: the clock runs, the disconnect waits
    w = pb.decide(F(days_late=30, is_disputed=True, dnp_notice_sent_on=ago(3)), TODAY)
    assert w.step_key == "WAIT_NOTICE" and w.holds
    r = pb.decide(F(days_late=30, is_disputed=True, dnp_notice_sent_on=ago(12)), TODAY)
    assert r.step_key == "WAIT_BILLING"


def test_only_an_approved_or_paid_into_promise_delays_the_dnp():
    on = dict(days_late=20, promise_to_pay_on=TODAY + timedelta(days=3), steps_done=_all_active_done())
    for status in (pb.PROMISE_APPROVED, pb.PROMISE_PLAN_PAID):
        w = pb.decide(F(**on, promise_status=status), TODAY)
        assert w.step_key == "WAIT_PROMISE" and w.due_on == TODAY + timedelta(days=4), status
    for status in (pb.PROMISE_OPEN, pb.PROMISE_PLAN_OFFERED, pb.PROMISE_NEEDS_APPROVAL, pb.PROMISE_NOT_APPROVED):
        assert pb.decide(F(**on, promise_status=status), TODAY).step_key == "A5_DNP_REVIEW", status


def test_a_passed_promise_is_a_red_flag_and_the_dnp_goes_ahead():
    for status in (pb.PROMISE_OPEN, pb.PROMISE_APPROVED, pb.PROMISE_PLAN_PAID):
        late = pb.decide(F(days_late=20, promise_to_pay_on=ago(1), promise_status=status,
                           steps_done=_all_active_done()), TODAY)
        assert late.step_key == "A5_DNP_REVIEW" and late.red_flag
    broken = pb.decide(F(promise_to_pay_on=ago(1), steps_done={"A1_REMINDER": ago(5)}), TODAY)
    assert broken.red_flag and any("Promised" in r for r in broken.reasons)


def test_plan_without_its_first_payment_is_a_red_flag_the_next_day():
    kw = dict(promise_to_pay_on=TODAY + timedelta(days=9), promise_status=pb.PROMISE_PLAN_OFFERED)
    assert not pb.decide(F(**kw, promise_made_on=TODAY), TODAY).red_flag
    assert pb.decide(F(**kw, promise_made_on=ago(1)), TODAY).red_flag


def test_active_promise_must_beat_the_dnp_date():
    def on(**kw):
        a = dict(track="ACTIVE", state_code="TX", days_late=4, as_of=TODAY, today=TODAY)
        return pb.dnp_date(**{**a, **kw})
    limit = on()
    assert limit == TODAY + timedelta(days=6)                      # day 10
    assert not pb.promise_is_late(limit - timedelta(days=1), limit, TODAY)
    assert pb.promise_is_late(limit, limit, TODAY)
    # already past day 10: only a payment today is a plain promise
    assert on(days_late=14) == TODAY
    assert not pb.promise_is_late(TODAY, TODAY, TODAY)
    assert pb.promise_is_late(TODAY + timedelta(days=1), TODAY, TODAY)
    # once the notice is out, the disconnect date is the limit
    assert on(days_late=14, notice_sent_on=ago(4)) == TODAY + timedelta(days=6)
    assert on(days_late=14, notice_sent_on=ago(4), eligible_after=TODAY + timedelta(days=8)) == TODAY + timedelta(days=8)


def test_inactive_promise_has_no_limit():
    assert pb.dnp_date("INACTIVE", "TX", 30, TODAY, TODAY) is None
    assert not pb.promise_is_late(TODAY + timedelta(days=60), None, TODAY)


def test_no_contact_means_find_one():
    d = pb.decide(F(has_email=False, has_phone=False), TODAY)
    assert d.step_key == "FIND_CONTACT" and d.due_on == TODAY
    not_late = pb.decide(F(days_late=0, has_email=False, has_phone=False), TODAY)
    assert not_late.step_key == "FIND_CONTACT" and not_late.due_on > TODAY
    phone_only = pb.decide(F(has_email=False), TODAY)
    assert phone_only.step_key == "A1_REMINDER" and phone_only.holds


def test_inactive_track_has_its_own_playbook():
    early = pb.decide(F(track="INACTIVE", days_late=1), TODAY)
    assert early.step_key == "I1_NOTICE" and early.due_on == TODAY + timedelta(days=1)   # day 2
    d = pb.decide(F(track="INACTIVE", days_late=30), TODAY)
    assert d.step_key == "I1_NOTICE" and d.due_on == TODAY
    done = {"I1_NOTICE": ago(40), "I2_CALL": ago(30), "I3_BROKER": ago(28), "I4_SECOND": ago(20)}
    assert pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY).step_key == "I4_THIRD"
    done["I4_THIRD"] = ago(14)
    assert pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY).step_key == "I4B_FINAL"
    done["I4B_FINAL"] = ago(10)
    assert pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY).step_key == "I5_DEMAND"
    done["I5_DEMAND"] = ago(9)
    d = pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY)
    assert d.step_key == "I6_FINAL_NOTICE" and d.due_on == TODAY    # a week after the demand: overdue, so due now
    done["I6_FINAL_NOTICE"] = ago(3)
    d = pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY)
    assert d.step_key == "I6_FINAL_REVIEW" and d.due_on == TODAY + timedelta(days=7)    # 10 days after it


def test_inactive_timeline_2020():
    days = {s.key: s.min_days_late for s in pb.INACTIVE_STEPS}
    calls = [s for s in pb.INACTIVE_STEPS if s.channel == pb.CALL]
    assert len(calls) == 15                                          # 3 a week, weeks 1-5
    assert all(not c.required and c.recipient == pb.CUSTOMER for c in calls)
    assert max(c.min_days_late for c in calls) < days["I5_DEMAND"]  # no calls once the manager has it
    assert days["I1_NOTICE"] == 2 and 7 < days["I1_AGAIN"] <= 14
    assert 14 < days["I3_BROKER"] <= 21
    assert days["I4_SECOND"] <= 21 < days["I4_THIRD"] <= 28 < days["I4B_FINAL"] <= 35
    for k in ("I5_DEMAND", "I6_FINAL_NOTICE", "I6_FINAL_REVIEW"):
        assert pb.step_by_key(k).required
    assert [s.key for s in pb.INACTIVE_STEPS][-3:] == ["I5_DEMAND", "I6_FINAL_NOTICE", "I6_FINAL_REVIEW"]


def test_an_account_that_comes_in_late_does_not_catch_up_missed_calls():
    # day 20, first reminder just sent: the week 1-2 calls and the second reminder are passed over
    d = pb.decide(F(track="INACTIVE", days_late=20, has_broker=False, steps_done={"I1_NOTICE": ago(0)}), TODAY)
    assert d.step_key.startswith("I2_CALL_") and pb.step_by_key(d.step_key).min_days_late >= 19


def test_a_call_does_not_push_the_next_letter_back():
    done = {"I1_NOTICE": ago(27), "I4_SECOND": ago(8), "I2_CALL_12": ago(3)}
    d = pb.decide(F(track="INACTIVE", days_late=29, has_broker=False, steps_done=done), TODAY)
    assert d.step_key == "I4_THIRD" and d.due_on == TODAY
    # but letters still keep 5 days apart: an account that came in late gets them a week apart, not daily
    d = pb.decide(F(track="INACTIVE", days_late=50, steps_done={"I1_NOTICE": ago(4), "I4_SECOND": ago(1)}), TODAY)
    assert d.step_key == "I4_THIRD" and d.due_on == TODAY + timedelta(days=4)


def test_agent_stops_once_the_manager_has_the_account():
    base = {"I1_NOTICE": ago(40), "I4_SECOND": ago(20), "I4_THIRD": ago(14)}
    assert not pb.with_manager(F(track="INACTIVE", days_late=40, steps_done=base))
    assert pb.with_manager(F(track="INACTIVE", days_late=40, steps_done={**base, "I4B_FINAL": ago(5)}))
    assert pb.with_manager(F(track="INACTIVE", days_late=60, steps_done={"I5_DEMAND": ago(5)}))
    assert not pb.with_manager(F(days_late=60, steps_done={"I4B_FINAL": ago(5)}))   # active track


def test_account_past_a_later_step_never_goes_back_to_a_new_earlier_one():
    # history from before the final notice step existed: demand letter already done
    done = {"I1_NOTICE": ago(40), "I2_CALL": ago(30), "I4_SECOND": ago(20), "I5_DEMAND": ago(12)}
    assert pb.decide(F(track="INACTIVE", days_late=60, steps_done=done), TODAY).step_key == "I6_FINAL_NOTICE"


def test_describe_lists_texas():
    d = pb.describe()
    assert d["version"] == pb.PLAYBOOK_VERSION
    assert [p["code"] for p in d["profiles"]] == ["TX"]


def test_autopay_codes_default_and_override(monkeypatch):
    from controllers import collections_agent as ag
    monkeypatch.delenv("COLLECTIONS_AUTOPAY_CODES", raising=False)
    codes = ag.autopay_codes()
    assert ag.autopay_method("6", codes) == "ACH"
    assert ag.autopay_method("c", codes) == "CARD"
    assert ag.autopay_method("", codes) == "NONE"
    assert ag.autopay_method("9", codes) == "UNKNOWN:9"
    assert [ag.autopay_flag(x) for x in ("ACH", "CARD", "NONE", "UNKNOWN:9", None)] == [True, True, False, None, None]
    monkeypatch.setenv("COLLECTIONS_AUTOPAY_CODES", "A=ACH, B=CARD")
    assert ag.autopay_method("6", ag.autopay_codes()) == "UNKNOWN:6"


def test_stop_writing_holds_customer_letters_but_not_calls():
    d = pb.decide(F(days_late=3, no_written=True), TODAY)
    assert d.step_key == "A1_REMINDER" and pb.NO_WRITING in d.holds
    both = pb.decide(F(days_late=3, no_written=True, no_calls=True), TODAY)
    assert pb.NO_CONTACT in both.holds
    call = pb.decide(F(days_late=6, no_written=True, steps_done={"A1_REMINDER": ago(4)}), TODAY)
    assert call.step_key == "A2_CALL" and pb.NO_WRITING not in call.holds


# ---- bill paid, only late fees or adjustments left: no disconnect notice ---------

def _dnp_ready(**kw):
    done = {"A1_REMINDER": ago(10), "A2_CALL": ago(7), "A3_FINAL": ago(3), "A4_BROKER": ago(3)}
    return F(days_late=12, steps_done=done, **kw)


def test_only_adjustments_left_gets_no_dnp_notice():
    d = pb.decide(_dnp_ready(total_due=85.0, adjustments_due=85.0), TODAY)
    assert d.step_key == "WATCH_ADJUSTMENTS"


def test_unpaid_bill_with_adjustments_still_goes_to_dnp_review():
    d = pb.decide(_dnp_ready(total_due=585.0, adjustments_due=85.0), TODAY)
    assert d.step_key == "A5_DNP_REVIEW"


def test_new_bill_not_late_yet_is_left_out():
    # $400 is the new bill, not late; what is late is the $85 fee
    d = pb.decide(_dnp_ready(total_due=485.0, current_due=400.0, adjustments_due=85.0), TODAY)
    assert d.step_key == "WATCH_ADJUSTMENTS"


def test_no_adjustment_columns_keeps_the_old_rule():
    assert pb.decide(_dnp_ready(total_due=585.0), TODAY).step_key == "A5_DNP_REVIEW"


def test_notice_already_given_then_bill_paid_stops_the_disconnect():
    f = _dnp_ready(total_due=85.0, adjustments_due=85.0, dnp_notice_sent_on=ago(15))
    assert pb.decide(f, TODAY).step_key == "WATCH_ADJUSTMENTS"
