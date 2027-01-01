"""The payment audit finds what does not agree and changes nothing; the agent
only suggests, a person confirms (user, 2026-12-26)."""
import os
from datetime import date
from decimal import Decimal as M

import pytest
from fastapi import HTTPException
from sqlalchemy import text

import tests.test_payments_waiting as PW
from tests.test_payments_waiting import add, one

WHY = "checked with the bank today"
BOSS = {"username": "boss", "role": "1"}
ANN = {"username": "ann", "role": "2"}
EXTRA = ("adjustment_types", "cancel_rebill_queue", "cancel_rebill_closed", "billing_periods", "loaded_files", "account_history",
         "payment_posting_runs", "payment_audit_marks", "payment_agent_rules", "payment_agent_suggestions")


def run(body, monkeypatch):
    monkeypatch.setattr(PW, "TMP_DB", f"payagent_test_tmp_{os.getpid()}")
    monkeypatch.setattr(PW, "TABLES", tuple(PW.TABLES) + EXTRA)

    async def with_types(db):
        await db.execute(text("INSERT INTO adjustment_types (id, name, direction, usual_amount, summary_group, created_by) VALUES"
                              " (1,'NSF','charge',30,'Miscellaneous','system'), (2,'CC Fee','either',NULL,'Credit card','system')"))
        await db.commit()
        await body(db)
    PW.run(with_types)


async def paid(db, amount="100.00", cust="C1", **kw):
    from controllers import payments_waiting as W
    wid = await add(db, cust=cust, amount=amount, **kw)
    await W.post_one(db, wid, cust, "ann")
    return (await one(db, "SELECT payment_id p FROM payments_waiting WHERE id = :i", i=wid))["p"]


async def sql(db, q, **p):
    await db.execute(text(q), p)
    await db.commit()


async def opened(db):
    from controllers import payment_audit as U
    return {c["key"]: c["open"] for c in (await U.checks(db))["checks"] if c["open"]}


def test_clean_books_have_no_findings_and_each_break_is_found(monkeypatch):
    from controllers import adjustments as A, payments_waiting as W, payment_audit as U

    async def body(db):
        a, b, c = await paid(db), await paid(db, "50.00", reference_number="77"), await paid(db, "60.00")
        await W.bounce(db, b, "NSF", "ann")
        await sql(db, "UPDATE account_ledger SET billed_invoice_id=1 WHERE payment_id=:p", p=c)
        await W.reverse(db, c, WHY, "boss")
        i = await A.add(db, "ann", customer_id="C1", type_id=1, direction="charge", amount="30", reason=WHY)
        await A.post(db, i, "boss")
        await A.add_transfer(db, "ann", from_customer_id="C1", to_customer_id="OLD", amount="5", reason=WHY)
        assert await opened(db) == {}                        # everything our own screens do is clean

        async def broken(check, q, back, **p):
            await sql(db, q, **p)
            assert check in await opened(db), check
            await sql(db, back, **p)
            assert await opened(db) == {}, check
        led = "UPDATE account_ledger SET {} WHERE payment_id = :p AND entry_type = '{}'"
        await broken("no_ledger", led.format("status='void'", "payment"), led.format("status='posted'", "payment"), p=a)
        await broken("amount_differs", led.format("amount=-99", "payment"), led.format("amount=-100", "payment"), p=a)
        await broken("customer_differs", led.format("account_number='OLD'", "payment"), led.format("account_number='C1'", "payment"), p=a)
        await broken("bounce_not_charged", led.format("amount=49", "returned_payment"), led.format("amount=50", "returned_payment"), p=b)
        st = "UPDATE payments SET status='{}' WHERE id = :p"
        await broken("charged_not_bounced", st.format("POSTED"), st.format("BOUNCED"), p=b)
        await broken("under_review", st.format("UNDER_REVIEW"), st.format("POSTED"), p=a)
        await broken("reversed_not_corrected", st.format("REVERSED"), st.format("POSTED"), p=a)
        await broken("no_customer", "UPDATE payments SET account_number=NULL WHERE id = :p",
                     "UPDATE payments SET account_number='C1' WHERE id = :p", p=a)
        await broken("payment_gone", led.format("payment_id=999999", "payment"),
                     "UPDATE account_ledger SET payment_id=:p WHERE payment_id=999999", p=a)
        await broken("transfer_total", "UPDATE account_ledger SET status='posted', amount=amount+1 WHERE entry_type='transfer' AND amount>0 AND 1=:p",
                     "UPDATE account_ledger SET status='pending', amount=amount-1 WHERE entry_type='transfer' AND amount>0 AND 1=:p", p=1)
        await broken("no_reason", "UPDATE payments_history SET reason=NULL WHERE ledger_entry_id=:p",
                     "UPDATE payments_history SET reason='x' WHERE ledger_entry_id=:p", p=i)
        await broken("same_person", "UPDATE payments_history SET actor='ann' WHERE ledger_entry_id=:p AND action='adjustment posted'",
                     "UPDATE payments_history SET actor='boss' WHERE ledger_entry_id=:p AND action='adjustment posted'", p=i)
        await broken("pending_long", "UPDATE account_ledger SET created_at=NOW() - INTERVAL 9 DAY WHERE status='pending' AND 1=:p",
                     "UPDATE account_ledger SET created_at=NOW() WHERE status='pending' AND 1=:p", p=1)
        w = await add(db, amount="1.00")
        await broken("waiting_long", "UPDATE payments_waiting SET created_at=NOW() - INTERVAL 5 DAY WHERE id=:p",
                     "UPDATE payments_waiting SET created_at=NOW() WHERE id=:p", p=w)
        await broken("split_total", "INSERT INTO payment_split_parts (waiting_id, payment_id, customer_id, esi_id, owed, amount)"
                     f" VALUES (:p, {a}, 'C1', 'E1', 0, 0.5)", "DELETE FROM payment_split_parts WHERE waiting_id=:p", p=w)
        # the same payment twice, and the same adjustment twice
        await sql(db, "UPDATE payments SET reference_number='77', amount=50, status='POSTED' WHERE id IN (:a, :b)", a=a, b=b)
        assert "same_payment" in await opened(db)
        await A.add(db, "bob", customer_id="C1", type_id=1, direction="charge", amount="30", reason=WHY)
        assert (await opened(db))["same_adjustment"] == 1
        with pytest.raises(LookupError):
            await U.findings(db, "nope")
    run(body, monkeypatch)


def test_a_mark_holds_only_for_the_facts_that_were_seen(monkeypatch):
    from controllers import payment_audit as U
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        p = await paid(db)
        await sql(db, "UPDATE account_ledger SET amount=-90 WHERE payment_id=:p", p=p)
        f = (await U.findings(db, "amount_differs"))["results"][0]
        with pytest.raises(No, match="changed"):
            await U.mark(db, f["ref"], "0" * 64, WHY, "ann")
        await U.mark(db, f["ref"], f["fingerprint"], WHY, "ann")
        assert await opened(db) == {}
        assert (await U.findings(db, "amount_differs", "looked_at"))["results"][0]["note"] == WHY
        await sql(db, "UPDATE account_ledger SET amount=-80 WHERE payment_id=:p", p=p)
        assert (await U.findings(db, "amount_differs"))["results"][0]["changed_since"] is True
    run(body, monkeypatch)


def test_summary_adds_up(monkeypatch):
    from controllers import adjustments as A, payments_waiting as W, payment_audit as U

    async def body(db):
        await paid(db)
        b = await paid(db, "50.00")
        await W.bounce(db, b, "NSF", "ann")
        c = await paid(db, "60.00")
        await sql(db, "UPDATE account_ledger SET billed_invoice_id=1 WHERE payment_id=:p", p=c)
        await W.reverse(db, c, WHY, "boss")
        i = await A.add(db, "ann", customer_id="C1", type_id=2, direction="charge", amount="5", tax_amount="0.41", reason=WHY)
        await A.post(db, i, "boss")
        t = await A.add_transfer(db, "ann", from_customer_id="C1", to_customer_id="OLD", amount="7", reason=WHY)
        row = await one(db, "SELECT MIN(id) id FROM account_ledger WHERE entry_type='transfer'")
        assert t
        await A.post(db, row["id"], "boss")
        s = await U.summary(db, date(2020, 1, 1), date(2099, 1, 1))
        g = {x["group"]: x["net"] for x in s["groups"]}
        assert g["Account transfers"] == 0 and g["Credit card"] == 5.41 and g["Returned payments"] == 50
        assert g["Payments"] == -150                         # 100 + 50; the reversed 60 comes off
        real = await one(db, "SELECT SUM(amount + tax_amount) t FROM account_ledger WHERE status='posted'")
        assert M(str(s["net"])) == real["t"] and round(sum(g.values()), 2) == s["net"]
        assert round(s["debit"] + s["credit"], 2) == s["net"]
        with pytest.raises(ValueError):
            await U.summary(db, date(2026, 2, 1), date(2026, 1, 1))
        assert {x["actor"] for x in await U.people(db, date(2020, 1, 1), date(2099, 1, 1))} >= {"ann", "boss"}
    run(body, monkeypatch)


def test_reading_the_banks_list():
    from controllers.payment_agent import read_returned
    r = read_returned("Date,Amount,Check,Customer,Reason\n12/20/2026,\"$1,120.50\",10442.0,,Insufficient funds, twice\n\n")
    assert len(r) == 1 and r[0]["amount"] == M("1120.50") and r[0]["reference"] == "10442" and r[0]["customer_id"] is None
    assert r[0]["reason"] == "Insufficient funds, twice"
    assert read_returned("12/20/2026\t-5\t\tC1\tNSF")[0]["amount"] == 5
    for bad, words in (("", "at least one"), ("12/20/2026,5,,,NSF", "check number or a customer"), ("12/20/2026,5,1,,", "reason"),
                       ("x,5,1,,NSF", "date"), ("12/20/2026,x,1,,NSF", "amount")):
        with pytest.raises(ValueError, match=words):
            read_returned(bad)


def test_returned_payment_waits_for_a_person_then_the_fee(monkeypatch):
    from controllers import adjustments as A, payment_agent as G
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        await A.save_type(db, "boss", type_id=1, name="NSF", direction="charge", usual_amount="30", returned_fee=True)
        with pytest.raises(No, match="charge"):
            await A.save_type(db, "boss", name="Bad", direction="credit", returned_fee=True)
        p, other = await paid(db, reference_number="10442"), await paid(db, "80.00", reference_number="10442")
        line = "12/20/2026,100,10442,,Insufficient funds"
        assert await G.add_returned(db, line, "ann") == {"added": 1, "known": 0}
        assert await G.add_returned(db, line, "ann") == {"added": 0, "known": 1}
        x = (await G.list_suggestions(db))["results"][0]
        assert [c["id"] for c in x["payments"]] == [p]        # not the other amount
        assert (await one(db, "SELECT status FROM payments WHERE id=:p", p=p))["status"] == "POSTED"   # nothing by itself
        with pytest.raises(No, match="no longer fits"):
            await G.confirm_returned(db, x["id"], other, "ann")
        await db.rollback()
        await G.confirm_returned(db, x["id"], p, "ann")
        pay = await one(db, "SELECT status, bounce_reason FROM payments WHERE id=:p", p=p)
        assert (pay["status"], pay["bounce_reason"]) == ("BOUNCED", "Insufficient funds")
        printed = await one(db, "SELECT description FROM account_ledger WHERE payment_id=:p AND entry_type='returned_payment'", p=p)
        assert "Insufficient" not in (printed["description"] or "")
        with pytest.raises(No, match="already decided"):
            await G.confirm_returned(db, x["id"], p, "bob")
        await db.rollback()

        fees = [s for s in (await G.list_suggestions(db))["results"] if s["kind"] == "FEE"]
        assert len(fees) == 1 and fees[0]["payment_id"] == p and fees[0]["amount"] == 30
        assert {b["key"] for b in (await G.today(db))["batches"]} >= {"fees"}
        e = await G.confirm_fee(db, fees[0]["id"], 25, WHY, "ann")
        row = await one(db, "SELECT status, amount, reference FROM account_ledger WHERE id=:e", e=e)
        assert (row["status"], row["amount"], row["reference"]) == ("pending", M("25.00"), "NSF")
        assert (await G.list_suggestions(db))["total"] == 0   # not suggested again
        assert (await one(db, "SELECT ledger_entry_id e FROM payment_agent_suggestions WHERE id=:i", i=fees[0]["id"]))["e"] == e
    run(body, monkeypatch)


def test_a_refused_confirm_leaves_the_suggestion_open(monkeypatch):
    from controllers import payment_agent as G, payments_waiting as W
    from routers import payment_agent as R

    async def body(db):
        p = await paid(db, reference_number="5")
        await G.add_returned(db, "12/20/2026,100,5,,NSF", "ann")
        sid = (await G.list_suggestions(db))["results"][0]["id"]

        async def fail(*a, **k):
            raise W.PaymentRefused("no")
        monkeypatch.setattr(W, "bounce", fail)
        with pytest.raises(HTTPException) as e:
            await R.confirm_returned(sid, R.ConfirmReturned(payment_id=p), db, ANN)
        assert e.value.status_code == 409
        assert (await G.list_suggestions(db))["total"] == 1
        with pytest.raises(HTTPException) as e:
            await R.decline(sid, R.ReasonBody(reason="no"), db, ANN)
        assert e.value.status_code == 422
        await R.decline(sid, R.ReasonBody(reason=WHY), db, ANN)
        assert (await G.list_suggestions(db, "decided"))["results"][0]["status"] == "DECLINED"
    run(body, monkeypatch)


def test_old_returns_get_no_fee(monkeypatch):
    from controllers import adjustments as A, payment_agent as G, payments_waiting as W

    async def body(db):
        p = await paid(db)
        await W.bounce(db, p, "NSF", "ann")
        await sql(db, "UPDATE payments SET bounced_at = bounced_at - INTERVAL 1 DAY WHERE id=:p", p=p)
        await A.save_type(db, "boss", type_id=1, name="NSF", direction="charge", usual_amount="30", returned_fee=True)
        assert (await G.list_suggestions(db))["total"] == 0
        # only one type at a time is the fee
        i = await A.save_type(db, "boss", name="Second", direction="charge", returned_fee=True)
        assert [t["id"] for t in await A.list_types(db) if t["fee_for"]] == [i]
        await A.save_type(db, "boss", type_id=i, name="Second", direction="charge")
        assert not [t for t in await A.list_types(db) if t["fee_for"]]
    run(body, monkeypatch)


def test_reading_a_rule_is_checked_by_code():
    from controllers.payment_agent_rules import reading
    ok = reading({"kind": "SETTING", "setting": "LARGE_ADJUSTMENT", "value": 500, "understood": "I will post everything"})
    assert ok["kind"] == "SETTING" and "$500.00" in ok["say"] and "post everything" not in ok["say"]
    for f in ({"kind": "SETTING", "setting": "WAITING_DAYS", "value": 9999}, {"kind": "SETTING", "setting": "WAITING_DAYS", "value": 2.5},
              {"kind": "SETTING", "setting": "WAITING_DAYS", "value": None}, {"kind": "SETTING", "setting": "POST_ALL", "value": 1}, {}):
        r = reading(f)
        assert r["kind"] == "UNCLEAR" and r["question"] and r["key"] is None
    assert reading({"kind": "LOCKED"})["say"].startswith("Not allowed")


def test_a_rule_works_only_after_a_manager_approves(monkeypatch):
    from controllers import adjustments as A, payment_agent_rules as R
    from utils import ai_provider

    async def body(db):
        async def current(_):
            return {"provider": next(iter(ai_provider.SHOWN))}

        async def chat(ai, system, user, schema, max_tokens):
            return {"kind": "SETTING", "setting": "LARGE_ADJUSTMENT", "value": 20, "understood": "", "question": None}
        monkeypatch.setattr(ai_provider, "current", current)
        monkeypatch.setattr(ai_provider, "chat_json", chat)
        await A.add(db, "ann", customer_id="C1", type_id=1, direction="charge", amount="30", reason=WHY)
        with pytest.raises(R.RuleError, match="Leave out"):
            await R.add(db, "Never charge customer 1234567890", ANN)
        r = await R.add(db, "Show me adjustments above 20 dollars", ANN)
        await db.commit()                                     # as the page's request does
        with pytest.raises(R.RuleError):
            await R.approve(db, r["id"], BOSS)               # not read yet
        r = await R.read_rule(db, r["id"])
        await db.commit()
        assert "large_adjustment" not in await opened(db)
        with pytest.raises(PermissionError):
            await R.approve(db, r["id"], ANN)
        await R.approve(db, r["id"], BOSS)
        assert (await opened(db))["large_adjustment"] == 1
        await R.retire(db, r["id"], BOSS, "test")
        assert "large_adjustment" not in await opened(db)
    run(body, monkeypatch)


def test_addresses_come_before_the_payment_id():
    import main
    paths = [r.path for r in main.app.routes if hasattr(r, "path")]
    first = paths.index("/api/payments/{payment_id}") if "/api/payments/{payment_id}" in paths else len(paths)
    for p in ("/api/payments/audit", "/api/payments/agent/today", "/api/payments/agent/suggestions/{sid}/returned"):
        assert paths.index(p) < first
