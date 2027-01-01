"""Adjustments: staff enter, an admin posts; waivers, transfers, cancel/rebill
differences; the collections balance gets back exactly what it lost (user, 2026-12-26)."""
import json
import os
from datetime import date
from decimal import Decimal as M

import pytest
from fastapi import HTTPException
from sqlalchemy import text

import tests.test_payments_waiting as PW
from tests.test_payments_waiting import D, account, bal, one

WHY = "agreed with the customer"
EXTRA = ("adjustment_types", "cancel_rebill_queue", "cancel_rebill_closed", "billing_periods")


def run(body, monkeypatch):
    monkeypatch.setattr(PW, "TMP_DB", f"adjustments_test_tmp_{os.getpid()}")
    monkeypatch.setattr(PW, "TABLES", tuple(PW.TABLES) + EXTRA)

    async def with_types(db):
        await db.execute(text("INSERT INTO adjustment_types (id, name, direction, usual_amount, created_by) VALUES"
                              " (1,'NSF','charge',25,'system'), (2,'Credit','credit',NULL,'system'),"
                              " (3,'Other','either',NULL,'system')"))
        await db.commit()
        await body(db)
    PW.run(with_types)


async def entry(db, i):
    return await one(db, "SELECT * FROM account_ledger WHERE id = :i", i=i)


async def on_bill(db, *ids):
    for i in ids:
        await db.execute(text("UPDATE account_ledger SET billed_invoice_id = 1 WHERE id = :i"), {"i": i})
    await db.commit()


def test_enter_edit_void(monkeypatch):
    from controllers import adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        i = await A.add(db, "ann", customer_id="C1", type_id=1, direction="charge", amount="$25", tax_amount="2.06", reason=WHY)
        e = await entry(db, i)
        assert (e["status"], e["amount"], e["tax_amount"], e["account_number"], e["esi_id"], e["reference"]) == \
            ("pending", M("25.00"), M("2.06"), "C1", "E1", "NSF")
        assert e["description"] is None                       # printed on the bill: never the reason
        c = await A.add(db, "ann", customer_id="C1", type_id=2, direction="credit", amount="10", reason=WHY)
        assert (await entry(db, c))["amount"] == M("-10.00")

        async def no(match, **kw):
            with pytest.raises(No, match=match):
                await A.add(db, "ann", **{**dict(customer_id="C1", type_id=3, direction="charge", amount="1", reason=WHY), **kw})
        await no("always a charge", type_id=1, direction="credit")
        await no("more than zero", amount="0")
        await no("more than zero", amount="-5")
        await no("more than zero", amount="abc")
        for odd in ("1e3", "5.005", 5.005):
            await no("dollars and cents", amount=odd)
        await no("dollars and cents", tax_amount="0.005")
        await no("tax amount", tax_amount="-1")
        await no("not found", customer_id="NOPE")
        await no("more than one ESI ID", customer_id="TWICE")
        await no("Choose a type", type_id=99)

        await A.edit(db, i, "bob", type_id=3, direction="credit", amount="7", reason=WHY)
        e = await entry(db, i)
        assert (e["amount"], e["tax_amount"], e["reference"]) == (M("-7.00"), M("0.00"), "Other")
        assert await A.void(db, i, WHY, "bob") == [i]
        with pytest.raises(No, match="void"):
            await A.post(db, i, "boss")
        h = await A.history(db, i)
        assert [x["action"] for x in h] == ["adjustment added", "adjustment edited", "adjustment voided"]
        assert [x["actor"] for x in h] == ["ann", "bob", "bob"] and json.loads(h[1]["before_json"])["amount"] == "25.00"

        assert [h["customer_id"] for h in await A.find_homes(db, "E2")] == ["OLD", "NEW"]
        r = await A.list_entries(db, "pending", "c1")
        assert r["total"] == 1 and r["results"][0]["reason"] == WHY and r["counts"] == {"pending": 1, "posted": 0}
        assert (await A.list_entries(db, "pending", "100%"))["total"] == 0
    run(body, monkeypatch)


def test_post_and_unpost_move_the_collections_balance(monkeypatch):
    from controllers import adjustments as A, payments_waiting as W

    async def body(db):
        a = await account(db)                                 # owes 300
        async def add(direction, amount):
            return await A.add(db, "ann", customer_id="C1", type_id=3, direction=direction, amount=amount, reason=WHY)
        credit, charge = await add("credit", "40"), await add("charge", "15")
        assert await bal(db, a) == 300                        # pending changes nothing
        await A.post(db, credit, "boss")
        await A.post(db, charge, "boss")
        assert await bal(db, a) == 275
        e = await entry(db, credit)
        assert e["status"] == "posted" and e["posted_date"] == date.today()
        with pytest.raises(W.PaymentRefused, match="only a pending"):
            await A.post(db, credit, "boss")
        await A.unpost(db, credit, WHY, "boss")
        assert await bal(db, a) == 315 and (await entry(db, credit))["status"] == "pending"

        # More credit than is owed: closed, and unposting gives back only what it took.
        big = await add("credit", "1000")
        await A.post(db, big, "boss")
        assert await bal(db, a) == 0 and a.is_paid and PW_word(a.stage) == "RESOLVED"
        late = await add("charge", "5")                       # a closed account is not reopened by a new charge
        await A.post(db, late, "boss")
        assert await bal(db, a) == 0 and a.is_paid
        await A.unpost(db, late, WHY, "boss")
        assert await bal(db, a) == 0 and a.is_paid
        await A.unpost(db, big, WHY, "boss")
        assert await bal(db, a) == 315 and not a.is_paid and PW_word(a.stage) == "REMINDER"
        await A.unpost(db, charge, WHY, "boss")
        assert await bal(db, a) == 300

        # Posted, unposted and posted again: counted once.
        await A.post(db, credit, "boss")
        assert await bal(db, a) == 260
    run(body, monkeypatch)


def PW_word(v):
    return str(getattr(v, "value", v))


def test_payment_unposted_after_an_adjustment_closed_the_account(monkeypatch):
    from controllers import adjustments as A, payments_waiting as W

    async def body(db):
        a = await account(db, usage_balance=100, stage="DNP_NOTICE")
        w = await PW.add(db, "C1", None, "60")
        pid = (await W.post_many(db, [{"id": w, "customer_id": "C1"}], "boss"))["posted"][0]["payment_id"]
        i = await A.add(db, "ann", customer_id="C1", type_id=2, direction="credit", amount="40", reason=WHY)
        await A.post(db, i, "boss")
        assert await bal(db, a) == 0 and a.is_paid
        await W.unpost(db, pid, WHY, "boss")
        assert await bal(db, a) == 60 and not a.is_paid and PW_word(a.stage) == "DNP_NOTICE"
    run(body, monkeypatch)


def test_transfer(monkeypatch):
    from controllers import adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        a, b = await account(db), await account(db, esiid="E2", account_number="NEW", usage_balance=50)
        with pytest.raises(No, match="two different"):
            await A.add_transfer(db, "ann", from_customer_id="C1", to_customer_id="C1", amount="5", reason=WHY)
        t = await A.add_transfer(db, "ann", from_customer_id="C1", to_customer_id="NEW", amount="80", reason=WHY)
        both = {t["from_id"], t["to_id"]}
        with pytest.raises(No, match="voiding it"):
            await A.edit(db, t["to_id"], "ann", direction="charge", amount="5", reason=WHY)
        assert set(await A.post(db, t["to_id"], "boss")) == both
        assert (await bal(db, a), await bal(db, b)) == (220, 130)
        assert set(await A.unpost(db, t["from_id"], WHY, "boss")) == both
        assert (await bal(db, a), await bal(db, b)) == (300, 50)
        await A.post(db, t["from_id"], "boss")
        await on_bill(db, t["from_id"])                       # only one customer was billed so far
        with pytest.raises(No, match="posted bill"):
            await A.unpost(db, t["to_id"], WHY, "boss")
        assert all(x["can_correct"] and not x["can_unpost"] for x in (await A.list_entries(db, "posted"))["results"])
        assert len(await A.correct(db, t["to_id"], WHY, "boss")) == 2
        assert (await bal(db, a), await bal(db, b)) == (300, 50)
        assert (await one(db, "SELECT SUM(amount) s, COUNT(*) n FROM account_ledger")) == {"s": M("0.00"), "n": 4}
        with pytest.raises(Exception, match="already corrected"):
            await A.correct(db, t["to_id"], WHY, "boss")
        assert (await one(db, "SELECT COUNT(*) n FROM account_ledger"))["n"] == 4
    run(body, monkeypatch)


def test_correct_an_adjustment_on_a_bill(monkeypatch):
    from controllers import adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        a = await account(db, usage_balance=30)
        i = await A.add(db, "ann", customer_id="C1", type_id=2, direction="credit", amount="50", tax_amount="1", reason=WHY)
        await A.post(db, i, "boss")
        assert await bal(db, a) == 0
        with pytest.raises(No, match="Unpost it instead"):
            await A.correct(db, i, WHY, "boss")
        await on_bill(db, i)
        [f] = await A.correct(db, i, WHY, "boss")
        x = await entry(db, f)
        assert (x["amount"], x["tax_amount"], x["status"], x["corrects_entry_id"]) == (M("50.00"), M("1.00"), "posted", i)
        assert WHY not in (x["description"] or "")
        assert await bal(db, a) == 30                         # what the credit took, not its face amount
        with pytest.raises(No, match="stays posted"):
            await A.unpost(db, f, WHY, "boss")
    run(body, monkeypatch)


def test_waive_late_fee(monkeypatch):
    from controllers import account_ledger as L, adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        a = await account(db)
        fee = (await L.insert_entry(db, esi_id="E1", account_number="C1", entry_type="late_fee", amount=20,
                                    entry_date=D, posted_date=D, status="posted", reference="B-1", entered_by="s"))["id"]
        await db.commit()

        async def left():
            return (await A.late_fees(db, "C1"))[0]["left"]
        p = await A.waive_late_fee(db, "ann", fee_entry_id=fee, amount="5", reason=WHY)
        assert await left() == 15
        with pytest.raises(No, match=r"Only \$15.00"):
            await A.waive_late_fee(db, "ann", fee_entry_id=fee, amount="15.01", reason=WHY)
        await A.edit(db, p, "ann", direction="credit", amount="8", reason=WHY)
        with pytest.raises(No, match=r"Only \$20.00"):
            await A.edit(db, p, "ann", direction="credit", amount="20.01", reason=WHY)
        with pytest.raises(No, match="always a credit"):
            await A.edit(db, p, "ann", direction="charge", amount="8", reason=WHY)
        rest = await A.waive_late_fee(db, "ann", fee_entry_id=fee, amount="12", reason=WHY)
        with pytest.raises(No, match="in full"):
            await A.waive_late_fee(db, "ann", fee_entry_id=fee, amount="1", reason=WHY)
        await A.post(db, rest, "boss")
        assert await bal(db, a) == 288
        await A.unpost(db, rest, WHY, "boss")                 # a waiver can be unposted
        assert await bal(db, a) == 300
        await A.void(db, rest, WHY, "ann")
        assert await left() == 12
        await A.post(db, p, "boss")
        await on_bill(db, p)
        await A.correct(db, p, WHY, "boss")                   # the fee is owed again
        assert await left() == 20
        assert (await entry(db, fee))["amount"] == M("20.00")
        with pytest.raises(No, match="posted late fee"):
            await A.waive_late_fee(db, "ann", fee_entry_id=p, amount="1", reason=WHY)
    run(body, monkeypatch)


def test_cancel_rebill_items(monkeypatch):
    from controllers import adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        async def item(i, edi, kind, esi, bp, new=None, old=None):
            await db.execute(text(
                "INSERT INTO cancel_rebill_queue (id, edi_type, kind, esi_id, service_start, service_end,"
                " document_tracking_number, document_amount, old_charge_amount, target_billing_period_id, status)"
                " VALUES (:i, :t, :k, :e, :s, '2026-12-01', :d, :n, :o, :b, 'to_adjustment')"),
                {"i": i, "s": date(2026, bp, 1), "t": edi, "k": kind, "e": esi, "d": f"T{i}", "n": new, "o": old, "b": bp})
        await db.execute(text("SET SESSION sql_mode = ''"))    # only the columns that matter here
        for bp, esi in ((1, "E1"), (2, "E2"), (3, "E2"), (4, "E1"), (5, "E1"), (6, "E1")):
            await db.execute(text("INSERT INTO billing_periods (id, esi_id, service_start, service_end)"
                                  " VALUES (:b, :e, :s, '2026-12-01')"),
                             {"b": bp, "e": esi, "s": date(2026, bp, 1)})
        await db.execute(text("INSERT INTO invoices (id, billing_period_id, invoice_number, esi_id, account_number, status)"
                              " VALUES (1, 1, 'B1', 'E1', 'C1', 'posted'), (2, 2, 'B2', 'E2', 'OLD', 'sent')"))
        await item(1, "810", "replace", "E1", 1, 90, 100)     # 10 back
        await item(2, "810", "cancel", "E2", 2, 0, 30)        # the bill says which customer
        await item(3, "867", "replace", "E1", 1)              # usage only
        await item(4, "810", "cancel", "E2", 3, 0, 30)        # two customers, no bill
        await item(5, "810", "cancel", "E1", 4, 0, 50)        # both sent: only the difference counts
        await item(6, "810", "replace", "E1", 4, 60, 50)
        await item(7, "810", "replace", "E1", 5, 50, 50)      # nothing changed
        await db.commit()

        r = await A.bring_in_rebills(db)
        got = {x["cancel_rebill_id"]: (x["account_number"], x["amount"], x["status"]) for x in (await db.execute(text(
            "SELECT d.cancel_rebill_id, l.account_number, l.amount, l.status FROM adjustment_details d"
            " JOIN account_ledger l ON l.id = d.ledger_entry_id"))).mappings()}
        assert got == {1: ("C1", M("-10.00"), "pending"), 2: ("OLD", M("-30.00"), "pending"),
                       6: ("C1", M("10.00"), "pending")}
        assert r["made"] == 3 and {x["id"] for x in r["need_amount"]} == {3, 4}
        again = await A.bring_in_rebills(db)
        assert again["made"] == 0 and {x["id"] for x in again["need_amount"]} == {3, 4}

        one_id = (await one(db, "SELECT ledger_entry_id i FROM adjustment_details WHERE cancel_rebill_id = 1"))["i"]
        await A.void(db, one_id, WHY, "ann")                  # voided: not made again
        assert (await A.bring_in_rebills(db))["made"] == 0

        await A.close_rebill(db, 3, WHY, "boss")              # no adjustment needed: off the list for good
        assert {x["id"] for x in (await A.bring_in_rebills(db))["need_amount"]} == {4}
        with pytest.raises(No):
            await A.close_rebill(db, 3, WHY, "boss")
        await db.rollback()

        with pytest.raises(No, match="does not belong"):
            await A.add(db, "ann", customer_id="C1", direction="credit", amount="30", reason=WHY, cancel_rebill_id=4)
        await A.add(db, "ann", customer_id="NEW", direction="credit", amount="30", reason=WHY, cancel_rebill_id=4)
        with pytest.raises(No, match="already settled"):
            await A.add(db, "ann", customer_id="NEW", direction="credit", amount="30", reason=WHY, cancel_rebill_id=4)

        # The cancel was already credited when its replacement came: a person says how much.
        await item(8, "810", "cancel", "E1", 6, 0, 70)
        await db.commit()
        assert (await A.bring_in_rebills(db))["made"] == 1
        await item(9, "810", "replace", "E1", 6, 80, 70)
        await db.commit()
        r = await A.bring_in_rebills(db)
        assert r["made"] == 0 and next(x for x in r["need_amount"] if x["id"] == 9)["amount"] is None
    run(body, monkeypatch)


def test_types(monkeypatch):
    from controllers import adjustments as A
    from controllers.payments_waiting import PaymentRefused as No

    async def body(db):
        i = await A.save_type(db, "boss", name=" Meter  Test ", direction="charge", usual_amount="30")
        assert next(t for t in await A.list_types(db) if t["id"] == i)["name"] == "Meter Test"
        with pytest.raises(No, match="already a type"):
            await A.save_type(db, "boss", name="nsf", direction="charge")
        await db.rollback()
        await A.save_type(db, "boss", type_id=i, name="Meter Test", direction="charge", active=False)
        with pytest.raises(No, match="no longer used"):
            await A.add(db, "ann", customer_id="C1", type_id=i, direction="charge", amount="1", reason=WHY)
    run(body, monkeypatch)


def test_only_an_admin_posts():
    import asyncio
    from middleware.auth import require_admin
    from routers import account_ledger as B
    from routers.payment import router

    def admin(r):
        return require_admin in [d.call for d in r.dependant.dependencies]
    ours = [r for r in router.routes if "/adjustments" in r.path]
    for r in ours:
        posts = r.path.endswith(("/post", "/unpost", "/correct", "/close")) or ("/types" in r.path and r.methods != {"GET"})
        assert admin(r) == posts, (r.path, r.methods)
    paths = [r.path for r in router.routes]
    assert paths.index("/api/payments/adjustments") < paths.index("/api/payments/{payment_id}")
    assert admin(next(r for r in B.router.routes if r.path.endswith("/entries/{entry_id}/post")))
    asyncio.run(B._admin_to_post(False, {"role": "2"}))
    asyncio.run(B._admin_to_post(True, {"role": "1"}))
    with pytest.raises(HTTPException):
        asyncio.run(B._admin_to_post(True, {"role": "2"}))
