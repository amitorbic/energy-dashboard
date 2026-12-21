import re
"""Pure tests for the letter templates, rendering and compliance checks (no DB)."""
from datetime import date

from utils import collections_letters as lt
from utils import collections_playbook as pb


def _full_fields(**over):
    f = {k: "x" for k in lt.COMPANY_FIELDS}
    f.update({
        "customer_name": "Acme Diner", "attention_name": "Acme Diner", "account_number": "100200",
        "esiid": "1008901", "service_address": "1 Main St", "amount_due": "1,234.50",
        "due_date": "12/01/2026", "days_late": "9", "today": "12/18/2026", "broker_name": "B1",
        "usage_balance": "1,000.00", "etf_amount": "234.50", "promise_date": "12/24/2026",
        "plan_terms": "[Installment amounts and dates]",
        "earliest_disconnect_date": "12/28/2026", "deposit_amount": "300.00", "pay_by_line": "Please pay the full balance now.",
        "final_notice_date": "01/05/2027",
        "state_complaint": lt.state_text("TX").complaint,
    })
    f.update(over)
    return f


def _render(key, **over):
    t = lt.template(key)
    f = _full_fields(**over)
    return t, lt.render(t.subject, f)[0], lt.render(t.body, f)[0]


def _levels(found):
    return [c.level for c in found]


def test_every_step_letter_exists_and_keys_unique():
    keys = [t.key for t in lt.TEMPLATES]
    assert len(keys) == len(set(keys))
    for step in ("A1_REMINDER", "A2_CALL", "A3_FINAL", "A4_BROKER", "A5_DNP_REVIEW",
                 "I1_NOTICE", "I2_CALL", "I3_BROKER", "I4_SECOND", "I4B_FINAL", "RED_BOUNCE_CALL"):
        assert lt.template_for_step(step) is not None, step
    assert lt.template_for_step("FIND_CONTACT") is None


def test_demand_letter_picks_etf_version_when_there_is_a_fee():
    assert lt.template_for_step("I5_DEMAND", has_etf=True).key == "DEMAND_LETTER_ETF"
    assert lt.template_for_step("I5_DEMAND", has_etf=False).key == "DEMAND_LETTER"


def test_render_marks_missing_fields():
    text, missing = lt.render("Dear {customer_name}, pay {amount_due}", {"customer_name": "A"})
    assert text == "Dear A, pay [amount_due]"
    assert missing == ["amount_due"]


def test_every_template_renders_with_known_fields_only():
    f = _full_fields()
    for t in lt.TEMPLATES:
        _, missing = lt.render(t.subject + t.body, f)
        assert missing == [], (t.key, missing)


def test_can_auto_only_for_approved_non_manager_letters():
    assert lt.can_auto(lt.template("REMINDER"))
    assert lt.can_auto(lt.template("BROKER_NOTICE"))
    assert lt.can_auto(lt.template("FINAL_REMINDER"))
    assert lt.can_auto(lt.template("PROMISE_CONFIRM"))         # wording approved 2026-12-19
    assert not lt.can_auto(lt.template("DNP_NOTICE"))          # via DNP review + manager
    assert not lt.can_auto(lt.template("DEMAND_LETTER"))       # manager
    assert not lt.can_auto(lt.template("LAST_NOTICE"))         # manager
    assert not lt.can_auto(lt.template("CALL_REMINDER"))       # call script


def test_clean_reminder_has_no_checks():
    t, s, b = _render("REMINDER")
    assert lt.checks(t, s, b, lt.AccountState(recipient="a@b.c")) == []


def test_paid_or_legal_block():
    t, s, b = _render("REMINDER")
    for flag in ("is_paid", "is_legal"):
        found = lt.checks(t, s, b, lt.AccountState(recipient="a@b.c", **{flag: True}))
        assert lt.blocked(found), flag


def test_billing_review_and_promise_hold_back_only_the_dnp_letters():
    held = (dict(is_disputed=True), dict(promise_open=True))
    for kw in held:
        t, s, b = _render("REMINDER")     # no warning either: that would stop automatic release
        assert lt.checks(t, s, b, lt.AccountState(recipient="a@b.c", **kw)) == []
        for key in ("DNP_NOTICE", "BROKER_DNP_PERMISSION"):
            t, s, b = _render(key)
            assert any(c.level == lt.BLOCK and "DNP waits" in c.message
                       for c in lt.checks(t, s, b, lt.AccountState(recipient="a@b.c", **kw))), key


def test_promise_letter_offers_no_extra_time():
    body = lt.template("PROMISE_CONFIRM").body.lower()
    assert "does not change the due date" in body
    for phrase in ("hold", "will not take collection action", "options", "extension", "disconnect"):
        assert phrase not in body, phrase


def test_promise_letter_waits_for_approval_and_is_not_for_plans():
    t, s, b = _render("PROMISE_CONFIRM")
    for status, blocked in (("OPEN", False), ("APPROVED", False), ("NEEDS_APPROVAL", True),
                            ("NOT_APPROVED", True), ("PLAN_OFFERED", True), ("PLAN_PAID", True)):
        st = lt.AccountState(recipient="a@b.c", promise_status=status)
        assert lt.blocked(lt.checks(t, s, b, st)) is blocked, status


def test_collections_has_no_dispute_letter():
    assert not [t.key for t in lt.TEMPLATES if "dispute" in (t.key + t.name + t.subject).lower()]


def test_payment_plan_warns():
    t, s, b = _render("REMINDER")
    found = lt.checks(t, s, b, lt.AccountState(recipient="a@b.c", is_payment_plan=True))
    assert _levels(found) == ["WARN"]


def test_email_without_address_blocks():
    t, s, b = _render("REMINDER")
    assert lt.blocked(lt.checks(t, s, b, lt.AccountState(recipient="")))
    t, s, b = _render("BROKER_NOTICE")
    found = lt.checks(t, s, b, lt.AccountState(recipient=""))
    assert any("broker" in c.message for c in found)


def test_unfilled_field_blocks():
    t = lt.template("REMINDER")
    f = _full_fields(amount_due="")
    found = lt.checks(t, lt.render(t.subject, f)[0], lt.render(t.body, f)[0], lt.AccountState(recipient="a@b.c"))
    assert any("amount_due" in c.message for c in found if c.level == "BLOCK")


def test_bracket_instructions_block_until_filled():
    t, s, b = _render("PAYMENT_ARRANGEMENT")
    assert lt.blocked(lt.checks(t, s, b, lt.AccountState(recipient="a@b.c")))
    b2 = b.replace("[Installment amounts and dates]", "$100 on 1/5, $100 on 2/5")
    assert not lt.blocked(lt.checks(t, s, b2, lt.AccountState(recipient="a@b.c")))


def test_dnp_notice_has_required_tx_wording():
    t, s, b = _render("DNP_NOTICE")
    found = lt.checks(t, s, b, lt.AccountState())
    assert not lt.blocked(found), found
    assert any("compliance" in c.message for c in found)   # TX text not yet signed off


def test_dnp_notice_missing_phrase_blocks():
    t, s, b = _render("DNP_NOTICE")
    b2 = b.replace("deferred payment plan", "plan")
    assert lt.blocked(lt.checks(t, s, b2, lt.AccountState()))


def test_dnp_notice_unknown_state_blocks():
    t, s, b = _render("DNP_NOTICE")
    assert lt.blocked(lt.checks(t, s, b, lt.AccountState(state_code="ZZ")))


def test_call_scripts_skip_account_checks():
    t, s, b = _render("CALL_REMINDER")
    assert lt.checks(t, s, b, lt.AccountState(is_paid=True, recipient="")) == []


def test_earliest_disconnect():
    assert lt.earliest_disconnect(date(2026, 12, 18), 10) == date(2026, 12, 28)


def test_describe_forces_review_for_non_auto():
    modes = {"REMINDER": "AUTO", "DEMAND_LETTER": "AUTO"}
    d = {x["key"]: x for x in lt.describe_templates(modes)}
    assert d["REMINDER"]["mode"] == "AUTO"
    assert d["DEMAND_LETTER"]["mode"] == "REVIEW"


def test_final_reminder_is_the_reminder_with_another_subject():
    a, b = lt.template("REMINDER"), lt.template("FINAL_REMINDER")
    assert a.body == b.body
    assert b.subject.startswith("Final Reminder") and a.subject in b.subject


def test_payment_arrangement_never_waives_the_disconnect_notice():
    body = lt.template("PAYMENT_ARRANGEMENT").body.lower()
    assert "without additional notice" not in body
    assert "bank account" not in body


def test_only_the_answers_to_customer_emails_still_use_placeholder_wording():
    left = {t.key for t in lt.TEMPLATES if t.source == lt.PLACEHOLDER and t.channel != lt.CALL}
    # plus the 2020 final notice, which a manager sends and compliance still has to check
    assert left == {"REPLY_OPTIONS", "REPLY_MANAGER", "REPLY_PAID", "REPLY_BILLING", "REPLY_PERSON", "AGENCY_NOTICE"}
    assert lt.template("AGENCY_NOTICE").manager


def test_final_notice_makes_no_threats():
    body = lt.template("AGENCY_NOTICE").body.lower()
    assert "{final_notice_date}" in body and "{amount_due}" in body and "payment plan" in body
    for word in ("credit", "legal", "court", "law", "sue", "fees"):
        assert word not in body, word


def test_every_inactive_step_to_the_customer_has_wording():
    for s in pb.INACTIVE_STEPS:
        if s.recipient == pb.CUSTOMER and s.channel in (pb.EMAIL, pb.CALL):
            assert lt.template_for_step(s.key, has_etf=False) is not None, s.key


def test_payment_received_shows_no_bank_details():
    body = lt.template("PAYMENT_RECEIVED").body.lower()
    assert "aba" not in body and "acct" not in body and "card" not in body


def test_final_bill_reminders_differ_only_in_subject():
    ts = [lt.template(k) for k in ("INACTIVE_NOTICE", "INACTIVE_SECOND", "LAST_NOTICE")]
    assert len({t.body for t in ts}) == 1
    assert [t.subject.split(" ")[0] for t in ts] == ["First", "Second", "Final"]
    assert len({t.subject.split(": ", 1)[1] for t in ts}) == 1
    assert "30%" not in ts[0].body


def test_returned_payment_does_not_claim_a_call_was_made():
    assert "tried reaching" not in lt.template("RETURNED_PAYMENT").body.lower()


def test_waiting_letter_checks_follow_the_hold(monkeypatch):
    """A lawyer hold blocks a draft made before it, and the block ends with the hold."""
    import asyncio
    from controllers import collections_letters as cl

    step = {}

    async def account(db, account_id):
        return {"id": 1, "track": "ACTIVE", "state_code": "TX", "total_due": 100, "email": "demo@example.com",
                "current_step": step["now"]}

    monkeypatch.setattr(cl, "_account", account)
    item = {"account_id": 1, "template_key": "REMINDER", "status": cl.NEEDS_REVIEW, "subject": "s", "body": "b",
            "checks": [], "blocked": False}

    def lawyer_block():
        found = asyncio.run(cl._live(None, item))["checks"]
        return any("lawyer" in c["message"] for c in found)

    step["now"] = "HOLD_LAWYER"
    assert lawyer_block()
    step["now"] = "A1_REMINDER"
    assert not lawyer_block()
    sent = {**item, "status": cl.SENT_LOCAL}
    assert asyncio.run(cl._live(None, sent)) is sent


def test_final_bill_final_reminder_goes_before_the_demand_letter():
    from utils import collections_playbook as pb
    keys = [s.key for s in pb.INACTIVE_STEPS]
    assert lt.template_for_step("I4B_FINAL").key == "LAST_NOTICE"
    assert keys.index("I4B_FINAL") < keys.index("I5_DEMAND")
    assert lt.template_for_step("I6_FINAL_REVIEW") is None   # manager review only, no email


def test_letters_only_threaten_what_the_company_really_does():
    # decided 2026-12-21: legal action is real (court), credit reporting mostly is not,
    # legal fees only where the customer's Agreement allows; nothing is certain until the manager decides
    for t in lt.TEMPLATES:
        body = (t.subject + " " + t.body).lower().replace("\n", " ")
        for phrase in ("credit report", "credit bureau", "rating agenc", "will be sent to legal",
                       "will have to pursue", "will be assessed"):
            assert phrase not in body, (t.key, phrase)
        if "fees" in body and ("legal" in body or "attorney" in body):
            assert re.search(r"agreement[^.]{0,80}allow", body), t.key
