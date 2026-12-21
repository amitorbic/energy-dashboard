"""Customer email replies: cleaning, and what is done about each. No AI, no network, no database."""
from datetime import date

import pytest

from utils import collections_call as cc
from utils import collections_letters as lt
from utils import collections_reply as rp

TODAY = date(2026, 12, 18)


def facts(**kw):
    return cc.CallFacts(**{**dict(company="TestCo", customer_name="Linda Mockford", residential=True, total_due=640.10,
                                  days_late=5, track="ACTIVE", today=TODAY, dnp_date=date(2026, 12, 23)), **kw})


def decide(words="ok", f=None, **form):
    base = dict(language="en", intents=["PROMISE"], pay_by=None, pay_by_amount=None, pay_now=None, cannot_pay_now=False,
                reason=None, billing_question=None, paid_details=None, summary="Something.")
    return rp.decide({**base, **form}, words, f or facts())


# ---- cleaning -----------------------------------------------------------------

@pytest.mark.parametrize("old", [
    "On Fri, Dec 18, 2026 at 9:00 AM TestCo <a@test.com> wrote:\nPay or see a lawyer",
    "On Fri, Dec 18, 2026 at 9:00 AM TestCo\n<a@test.com> wrote:\n> Pay now\n> lawyer",
    "From: TestCo\nSent: Friday\nTo: Linda\nSubject: Past due\n\nlawyer",
    "-----Original Message-----\nlawyer",
    "El vie, 18 dic 2026, TestCo escribió:\n> lawyer",
    "viernes, 18 de diciembre de 2026 9:00:00 a. m. CST, TestCo escribió:\nlawyer",
])
def test_the_mail_they_answered_is_removed(old):
    assert rp.own_words("I pay Monday.\n\n" + old) == "I pay Monday."


def test_an_answer_below_the_quote_is_kept():
    assert rp.own_words("On Friday TestCo wrote:\n> Please pay\n\nI pay Monday.") == "I pay Monday."
    assert rp.own_words("On Monday I will pay.\nThanks") == "On Monday I will pay.\nThanks"


def test_a_year_in_their_own_last_line_is_kept():
    assert rp.own_words("Pagué en enero de 2026\nEl vie, 18 dic 2026, TestCo escribió:\n> Pague") == "Pagué en enero de 2026"


def test_long_numbers_are_removed():
    words = rp.own_words("Card 4111 1111 1111 1111, charge $640.10")
    assert "4111" not in words and "$640.10" in words


def test_wording_that_only_sounds_legal_does_not_hold_the_account():
    for words in ("Attached is the power of attorney", "This may be an attorney-client communication"):
        assert decide(words, intents=["THANKS"]).handoff is None
    for words in ("The power of attorney is attached, and my attorney will call", "I will report you to the attorney general"):
        assert decide(words, intents=["THANKS"]).handoff == "LEGAL"


# ---- promises -----------------------------------------------------------------

def test_promise_before_the_dnp_date():
    d = decide(pay_by="2026-12-21")
    assert d.outcome == "PROMISED" and d.promise["route"] is None and d.template == "PROMISE_CONFIRM"


def test_too_late_a_date_is_not_saved():
    for day in ("2026-12-23", "2027-01-05"):
        d = decide(pay_by=day)
        assert d.promise is None and d.template == "REPLY_OPTIONS" and d.outcome == "ANSWERED"


def test_late_date_with_money_now_is_a_plan():
    d = decide("$200 today, rest Jan 5", pay_by="2027-01-05", pay_now=200, intents=["PLAN"])
    assert d.outcome == "PLAN" and d.promise["pay_now"] == 200 and d.template == "PAYMENT_ARRANGEMENT"


def test_nothing_now_goes_to_a_manager_only_with_a_reason():
    assert decide(pay_by="2027-01-05", cannot_pay_now=True).promise is None
    d = decide(pay_by="2027-01-05", cannot_pay_now=True, reason="Paid on the 5th")
    assert d.outcome == "MANAGER" and d.promise["route"] == "APPROVAL" and d.template == "REPLY_MANAGER"


def test_inactive_account_may_take_any_date():
    assert decide(f=facts(track="INACTIVE", dnp_date=None), pay_by="2027-02-01").outcome == "PROMISED"


def test_part_of_the_balance_is_not_a_promise_for_all_of_it():
    d = decide("I can send $300 Monday", pay_by="2026-12-21", pay_by_amount=300)
    assert d.promise is None and d.template == "REPLY_OPTIONS"
    d = decide("I can send $300 today", pay_by="2026-12-18", pay_now=300)
    assert d.promise is None and d.template == "REPLY_OPTIONS"


def test_an_amount_the_ai_worked_out_goes_to_a_person():
    d = decide("half today, rest Jan 5", pay_by="2027-01-05", pay_now=320.05, intents=["PLAN"])
    assert d.handoff == "UNSURE" and d.promise is None


def test_the_whole_balance_filled_in_as_a_number_is_fine():
    assert decide("la cuenta completa mañana", language="es", pay_by="2026-12-19", pay_by_amount=640.10).outcome == "PROMISED"
    assert decide("all of it today", pay_by="2026-12-18", pay_now=640.10).outcome == "PROMISED"
    d = decide("$200 today, rest Jan 5", pay_by="2027-01-05", pay_now=200, pay_by_amount=440.10, intents=["PLAN"])
    assert d.outcome == "PLAN"


def test_bad_days_go_to_a_person():
    for day in ("2026-12-01", "2029-01-01", "Friday"):
        assert decide(pay_by=day).handoff == "UNSURE"


# ---- everything else ----------------------------------------------------------

def test_lawyer_or_bankruptcy_wins_over_everything_and_gets_no_answer():
    for words in ("I pay Monday but talk to my lawyer", "We filed Chapter 11", "Hable con mi abogado", "Estoy en bancarrota"):
        d = decide(words, pay_by="2026-12-21")
        assert d.handoff == "LEGAL" and d.promise is None and d.template is None
    assert decide(intents=["PROMISE", "LEGAL"]).handoff == "LEGAL"


@pytest.mark.parametrize("intent,handoff,template", [
    ("PAID", "PAYMENT_CHECK", "REPLY_PAID"), ("BILLING", "BILLING", "REPLY_BILLING"),
    ("PERSON", "PERSON", "REPLY_PERSON"), ("HARDSHIP", "HARDSHIP", "REPLY_PERSON"),
    ("WRONG_PERSON", "WRONG_PERSON", None), ("STOP_EMAILS", "STOP_EMAILS", None),
    ("NEW_CONTACT", "NEW_CONTACT", None), ("UNSURE", "UNSURE", None), ("AUTO_REPLY", None, None), ("THANKS", None, None),
])
def test_each_kind(intent, handoff, template):
    d = decide(intents=[intent])
    assert (d.handoff, d.template, d.promise) == (handoff, template, None)


def test_promise_with_a_billing_question_keeps_both():
    d = decide(intents=["BILLING", "PROMISE"], pay_by="2026-12-21")
    assert d.outcome == "PROMISED" and d.handoff == "BILLING"


def test_contradictions_unknown_words_and_languages_go_to_a_person():
    assert decide(intents=["PAID", "PROMISE"]).handoff == "UNSURE"
    assert decide(intents=[]).handoff == "UNSURE" and decide(intents=["SEND_MONEY"]).handoff == "UNSURE"
    assert decide(language="other").handoff == "LANGUAGE"


def test_stop_calls_is_kept_next_to_the_rest():
    d = decide(intents=["STOP_CALLS", "PROMISE"], pay_by="2026-12-21")
    assert d.stop_calls and d.outcome == "PROMISED"


def test_every_answer_exists_and_cannot_go_by_itself():
    for key in ("REPLY_OPTIONS", "REPLY_MANAGER", "REPLY_PAID", "REPLY_BILLING", "REPLY_PERSON"):
        t = lt.template(key)
        assert t.situation and t.source == lt.PLACEHOLDER and not lt.can_auto(t)


def test_letters_wait_while_a_lawyer_is_unchecked():
    t = next(x for x in lt.TEMPLATES if x.channel == lt.EMAIL and x.audience == lt.CUSTOMER)
    assert not lt.blocked(lt.checks(t, "s", "b", lt.AccountState(recipient="a@test.com")))
    assert lt.blocked(lt.checks(t, "s", "b", lt.AccountState(recipient="a@test.com", legal_claim=True)))


# ---- "stop writing to me" only counts from the email on record --------------------

def _stop(from_record, intents=("STOP_EMAILS",)):
    base = dict(language="en", intents=list(intents), pay_by=None, pay_by_amount=None, pay_now=None,
                cannot_pay_now=False, reason=None, billing_question=None, paid_details=None, summary="Stop.")
    return rp.decide(base, "stop writing to me", facts(), from_record=from_record)


def test_stop_writing_from_the_email_on_record_pauses_letters():
    d = _stop(True)
    assert (d.outcome, d.handoff, d.template, d.stop_emails) == ("NOTHING", None, None, True)


def test_stop_writing_with_something_else_still_pauses_but_a_person_answers():
    d = _stop(True, ("STOP_EMAILS", "PROMISE"))
    assert (d.handoff, d.template, d.promise, d.stop_emails) == ("STOP_EMAILS", None, None, True)


@pytest.mark.parametrize("from_record", [False, None])
def test_stop_writing_from_another_or_unknown_address_pauses_nothing(from_record):
    d = _stop(from_record)
    assert (d.handoff, d.template, d.stop_emails) == ("STOP_EMAILS", None, False)
    assert "nothing is paused" in d.summary


def test_stop_writing_with_a_lawyer_is_still_a_legal_hold():
    d = _stop(True, ("STOP_EMAILS", "LEGAL"))
    assert d.handoff == "LEGAL" and not d.stop_emails


@pytest.mark.parametrize("sender,on_record,same", [
    ("Pay@Test.com ", "pay@test.com", True), ("<pay@test.com>", "a@test.com; pay@test.com", True),
    ("other@test.com", "pay@test.com", False), ("pay@test.com", None, False), ("", "pay@test.com", None),
    (None, "pay@test.com", None),
])
def test_sender_is_compared_with_the_address_on_record(sender, on_record, same):
    from controllers.collections_replies import same_address
    assert same_address(sender, on_record) is same
