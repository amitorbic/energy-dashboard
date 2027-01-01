"""One payment of a master account goes to the meters on its last bill, and is
unposted, bounced and reversed as a whole (user, 2026-12-26)."""
import os
from datetime import date
from decimal import Decimal as M

import pytest
from sqlalchemy import text

import tests.test_payments_waiting as PW
from tests.test_payments_waiting import account, add, bal, one, seen

BILL = date(2026, 11, 20)
METERS = {"MM": "EM", "S1": "ES1", "S2": "ES2", "S3": "ES3"}
WHY = "entered on the wrong day"


def run(body, monkeypatch, owes=(100, 200, 50, 0)):
    """A master MM with subs S1, S2 and S3 (which has left), all on the bill of 11/20."""
    monkeypatch.setattr(PW, "TMP_DB", f"payments_split_test_tmp_{os.getpid()}")
    monkeypatch.setattr(PW, "TABLES", tuple(PW.TABLES) + ("payment_posting_runs", "adjustment_types"))

    async def with_master(db):
        for c, e in METERS.items():
            await home(db, c, e, "closed" if c == "S3" else "active", "Master" if c == "MM" else "Sub")
            await bill(db, c)
        for c, amt in zip(METERS, owes):
            await owe(db, c, amt)
        await body(db)
    PW.run(with_master)


async def go(db, sql, **p):
    await db.execute(text(sql), p)
    await db.commit()


async def home(db, c, e, status="active", kind="Sub", master="MM", start=None):
    await go(db, "INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, cust_type, master_customer_id,"
                 " company_name, service_start) VALUES ('1', :e, :c, :s, :k, :m, :n, :st)",
             e=e, c=c, s=status, k=kind, m=None if kind == "Master" else master, n=f"Site {c}", st=start)


async def bill(db, c, day=BILL, status="posted"):
    await go(db, "INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, invoice_date, status)"
                 " SELECT CONCAT('T', COALESCE(MAX(id), 0) + 1), COALESCE(MAX(id), 0) + 1, :e, :c, :d, :s FROM invoices",
             e=METERS.get(c, "E" + c), c=c, d=day, s=status)


async def owe(db, c, amt, kind="opening_balance", billed=1):
    from controllers import account_ledger as L
    if amt:
        e = await L.insert_entry(db, esi_id=METERS.get(c, "E" + c), account_number=c, entry_type=kind, amount=M(str(amt)),
                                 entry_date=BILL, status="posted", entered_by="t")
        await go(db, "UPDATE account_ledger SET billed_invoice_id = :b WHERE id = :i", b=billed, i=e["id"])


async def owed(db):
    from controllers import account_ledger as L
    await db.commit()
    return [float(L.balance(await L.account_rows(db, e, c))) for c, e in METERS.items()]


async def n(db, table, where="1=1"):
    return (await one(db, f"SELECT COUNT(*) n FROM {table} WHERE {where}"))["n"]


def shares_of(w):
    return [float(m["share"]) for m in w["split"]["meters"]]


def body_of(w, *amounts):
    return [{"customer_id": m["customer_id"], "owed": m["owed"], "amount": M(str(a))}
            for m, a in zip(w["split"]["meters"], amounts or shares_of(w))]


async def post(db, wid, shares=None, admin=False, cust="MM", **kw):
    from controllers import payments_waiting as W
    r = await W.post_many(db, [{"id": wid, "customer_id": cust, "shares": shares}], "bob", admin=admin, **kw)
    return r["posted"][0]["payment_id"] if r["posted"] else r["skipped"][0]["reason"]


def meters(*owed_fees):
    return [{"customer_id": f"C{i}", "owed": M(str(o)), "late_fees": M(str(f))} for i, (o, f) in enumerate(owed_fees)]


def test_who_gets_what():
    from controllers.payments_split import share_out

    def s(amount, *m, **kw):
        r = share_out(M(str(amount)), meters(*m), **kw)
        assert sum(x["share"] for x in r["meters"]) == M(str(amount)) and all(x["share"] >= 0 for x in r["meters"])
        return [float(x["share"]) for x in r["meters"]], r["reason"], [(c["from_customer_id"], c["to_customer_id"], float(c["amount"])) for c in r["credits"]]

    assert s(350, (100, 0), (200, 0), (50, 0)) == ([100, 200, 50], None, [])
    assert s(340, (105, 5), (205, 5), (30, 0)) == ([105, 205, 30], None, [])
    assert s(330, (105, 5), (205, 5), (30, 0)) == ([100, 200, 30], None, [])          # without the late fees
    got, why, _ = s(100, (100, 0), (100, 0), (100, 0))
    assert got == [33.34, 33.33, 33.33] and "in proportion" in why
    got, why, _ = s(400, (100, 0), (200, 0), (50, 0))
    assert got == [150, 200, 50] and "extra stays" in why
    # C2's 60 credit pays part of the largest debt; the exact rest is still for an admin.
    got, why, moved = s(240, (100, 0), (200, 0), (-60, 0))
    assert got == [100, 140, 0] and moved == [("C2", "C1", 60)] and "admin" in why
    # More credit than is owed: only what is needed moves, the payment stays on the master.
    got, _, moved = s(10, (0, 0), (20, 0), (-60, 0))
    assert got == [10, 0, 0] and moved == [("C2", "C1", 20)]
    assert s(100, (100, 0), (200, 0), problem="ask") == ([100, 0], "ask", [])
    assert s(5, (0, 0), (0, 0))[0] == [5, 0]


def test_exact_payment_posts_by_itself_and_comes_back_whole(monkeypatch):
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        a = await account(db, esiid="ES1", account_number="S1", usage_balance=200)
        wid = await add(db, "MM", amount="350", reference_number="CHK9")
        w = await seen(db, wid)
        assert w["ready"] and shares_of(w) == [100, 200, 50, 0]                 # the closed sub is there too
        r = await P.run_daily(db)
        assert (r["posted_count"], r["posted_amount"]) == (1, 350)
        assert await owed(db) == [0, 0, 0, 0] and await bal(db, a) == 0
        assert await n(db, "payments") == await n(db, "payment_split_parts") == 3
        assert await n(db, "payments_history", f"action='posted' AND waiting_id={wid}") == 3
        # The same payment again is noticed, though no share has its amount.
        again = await seen(db, await add(db, "MM", amount="350", reference_number="CHK9"))
        assert not again["ready"] and again["duplicate_of"]
        await W.remove(db, again["id"], WHY, "bob")

        part = (await one(db, "SELECT payment_id p FROM payment_split_parts WHERE customer_id='S2'"))["p"]
        assert await W.unpost(db, part, WHY, "boss") == wid                      # any share takes back all of it
        assert await owed(db) == [100, 200, 50, 0] and await bal(db, a) == 200
        assert [await n(db, t) for t in ("payments", "payment_split_parts")] == [0, 0]
        assert (await seen(db, wid))["ready"]
        assert isinstance(await post(db, wid), int)
    run(body, monkeypatch)


def test_a_person_for_part_and_over_and_changed_shares(monkeypatch):
    from controllers import payments_daily as P

    async def body(db):
        wid = await add(db, "MM", amount="70")
        w = await seen(db, wid)
        assert not w["ready"] and shares_of(w) == [20, 40, 10, 0]
        assert (await P.run_daily(db))["posted_count"] == 0
        assert "Open Split" in await post(db, wid)
        assert "add up to" in await post(db, wid, body_of(w, 20, 40, 9, 0))
        assert "below zero" in await post(db, wid, body_of(w, 80, -10, 0, 0))
        assert "changed since" in await post(db, wid, body_of(w)[:3])
        await owe(db, "S1", 5)
        assert "changed since" in await post(db, wid, body_of(w))
        w = await seen(db, wid)
        assert isinstance(await post(db, wid, body_of(w, 0, 70, 0, 0)), int)      # one meter: an ordinary payment
        assert await owed(db) == [100, 135, 50, 0] and await n(db, "payment_split_parts") == 0
        p = await one(db, "SELECT account_number a, amount FROM payments")
        assert (p["a"], float(p["amount"])) == ("S1", 70)

        wid = await add(db, "MM", amount="300")
        w = await seen(db, wid)
        assert shares_of(w) == [115, 135, 50, 0] and "extra stays" in w["split"]["reason"]
        assert isinstance(await post(db, wid, body_of(w)), int) and await owed(db) == [-15, 0, 0, 0]
        # Paid to a sub's own customer ID: that sub only.
        wid = await add(db, "S2", amount="12")
        assert (await seen(db, wid))["split"] is None
        assert isinstance(await post(db, wid, cust="S2"), int) and await owed(db) == [-15, 0, -12, 0]
    run(body, monkeypatch)


def test_credit_moves_with_the_payment_and_back(monkeypatch):
    from controllers import adjustments as A, payments_daily as P, payments_waiting as W

    async def body(db):
        a1, a3 = await account(db, esiid="ES1", account_number="S1", usage_balance=200), \
            await account(db, esiid="ES2", account_number="S2", usage_balance=0)
        wid = await add(db, "MM", amount="240")
        w = await seen(db, wid)
        assert shares_of(w) == [100, 140, 0, 0] and w["split"]["needs_admin"] and not w["ready"]
        assert (await P.run_daily(db))["posted_count"] == 0
        assert "admin" in await post(db, wid, body_of(w)) and await owed(db) == [100, 200, -60, 0]
        pid = await post(db, wid, body_of(w), admin=True)
        assert await owed(db) == [0, 0, 0, 0] and await bal(db, a1) == 0
        rows = (await A.list_entries(db, "posted"))["results"]
        assert len(rows) == 2 and not any(r["can_unpost"] or r["can_correct"] for r in rows)
        for r in rows:
            with pytest.raises(W.PaymentRefused, match="together with a master"):
                await A.unpost(db, r["id"], WHY, "boss")
            await db.rollback()

        await W.unpost(db, pid, WHY, "boss")
        assert await owed(db) == [100, 200, -60, 0] and (await bal(db, a1), await bal(db, a3)) == (200, 0)
        assert await n(db, "payment_split_credits") == 0 and await n(db, "account_ledger", "status='void'") == 2

        pid = await post(db, wid, body_of(await seen(db, wid)), admin=True)
        await go(db, "UPDATE account_ledger SET billed_invoice_id = 7 WHERE entry_type='transfer' AND status='posted' AND account_number='S2'")
        with pytest.raises(W.PaymentRefused, match="Reverse it instead"):
            await W.unpost(db, pid, WHY, "boss")
        await db.rollback()
        made = await W.reverse(db, pid, WHY, "boss")
        assert len(made.split(", ")) == 4 and await owed(db) == [100, 200, -60, 0] and await bal(db, a1) == 200
        assert await n(db, "payments", "status='REVERSED'") == 2
        rows = (await A.list_entries(db, "posted"))["results"]
        assert not any(r["can_unpost"] or r["can_correct"] for r in rows if r["entry_type"] == "transfer")
        with pytest.raises(ValueError, match="is reversed"):
            await W.bounce(db, pid, "NSF", "bob")
    run(body, monkeypatch, owes=(100, 200, -60, 0))


def test_bounce_is_the_whole_payment(monkeypatch):
    from controllers import payments_waiting as W

    async def body(db):
        a = await account(db, esiid="ES1", account_number="S1", usage_balance=200)
        pid = await post(db, (wid := await add(db, "MM", amount="240")), body_of(await seen(db, wid)), admin=True)
        p = await W.bounce(db, pid + 1, "NSF", "bob", "bank letter")
        assert p.id == pid + 1 and p.status.value == "BOUNCED"
        assert await n(db, "payments", "status='BOUNCED' AND notes='bank letter'") == 2
        assert await owed(db) == [100, 200, -60, 0] and await bal(db, a) == 200
        assert (await seen(db, await add(db, "MM", amount="240")))["duplicate_of"] is None    # it may be paid again
    run(body, monkeypatch, owes=(100, 200, -60, 0))


def test_a_failure_leaves_nothing_behind(monkeypatch):
    from controllers import payments_waiting as W

    async def body(db):
        wid = await add(db, "MM", amount="350")
        real, calls = W.post_payment, []

        async def third_fails(**kw):
            calls.append(1)
            if len(calls) == 3:
                raise W.PaymentRefused("no")
            return await real(**kw)
        monkeypatch.setattr(W, "post_payment", third_fails)
        assert await post(db, wid) == "no"
        assert await owed(db) == [100, 200, 50, 0]
        assert await n(db, "payments") == await n(db, "payment_split_parts") == 0
    run(body, monkeypatch)


def test_when_the_meters_are_not_certain(monkeypatch):
    async def body(db):
        async def why(**kw):
            wid = await add(db, "MM", amount="350", **kw)
            w = await seen(db, wid)
            assert w["split"], (kw, w["flags"])
            s = w["split"]
            await go(db, "DELETE FROM payments_waiting")
            return s["reason"], [m["customer_id"] for m in s["meters"]]
        assert await why() == (None, list(METERS))
        await home(db, "S4", "ES4", start=date(2026, 12, 1))                      # started after the bill
        await home(db, "S5", "ES5", "closed")                                      # left before it
        assert await why() == (None, list(METERS))
        await go(db, "UPDATE enrollment_masterroll SET service_start='2026-01-01' WHERE customer_id='S4'")
        reason, who = await why()
        assert "1 of the meters" in reason and "S4" in who
        await go(db, "DELETE FROM enrollment_masterroll WHERE customer_id='S4'")
        # Moved to another master after the bill: still on this bill.
        await go(db, "UPDATE enrollment_masterroll SET master_customer_id='M2' WHERE customer_id='S2'")
        await go(db, "INSERT INTO enrollment_history (esi_id, customer_id, event, note, done_by, done_at) VALUES"
                     " ('ES2','S2','master_set','Billed under master account M2 (was under MM)','t','2026-12-01')")
        assert await why() == (None, list(METERS))
        await go(db, "UPDATE enrollment_history SET note='Billed under master account MM'")
        await go(db, "UPDATE enrollment_masterroll SET master_customer_id='MM' WHERE customer_id='S2'")
        assert "after its last bill" in (await why())[0]
        await go(db, "DELETE FROM enrollment_history")
        # A link on the contract only counts too.
        await go(db, "UPDATE enrollment_masterroll SET master_customer_id=NULL WHERE customer_id='S1'")
        assert (await why())[1] == ["MM", "S2", "S3"]
        await go(db, "INSERT INTO contract_renewal (cust_id, premise_id, status, cust_type, bill_to_id) VALUES ('S1','ES1','active','Sub','MM')")
        assert await why() == (None, list(METERS))
        # Early termination fee: a person, and one meter.
        assert "early termination" in (await why(applied_to="ETF"))[0]
        w = await seen(db, wid := await add(db, "MM", amount="350", applied_to="ETF"))
        assert "one meter" in await post(db, wid, body_of(w, 100, 250, 0, 0))
        await go(db, "DELETE FROM payments_waiting")
        await go(db, "UPDATE invoices SET status='void' WHERE esi_id='EM'")
        assert "no posted bill" in (await why())[0]
        await go(db, "UPDATE invoices SET status='posted'")
        await go(db, "DELETE FROM contract_renewal")
        await go(db, "UPDATE enrollment_masterroll SET master_customer_id=NULL")
        assert "No meters are linked" in (await why())[0]
        await go(db, "UPDATE enrollment_masterroll SET cust_type='Single' WHERE customer_id='MM'")
        assert (await seen(db, await add(db, "MM", amount="350")))["split"] is None
    run(body, monkeypatch)


def test_shown_as_one_payment(monkeypatch):
    from routers import payment as R

    async def body(db):
        async def listed(**kw):
            v = dict.fromkeys(("esiid", "account_number", "customer_name", "status_filter", "source", "method",
                               "date_from", "date_to"))
            return await R.list_payments(**{**v, "page": 1, "page_size": 50, "bounced_only": False, "etf_flag_only": False, **kw}, db=db)
        await post(db, await add(db, "S1", amount="5"), cust="S1")
        await owe(db, "S1", 5)
        pid = await post(db, await add(db, "MM", amount="350"))
        r = await listed()
        assert r.total == 2 and [x.amount for x in r.results] == [350, 5]
        assert [p["amount"] for p in r.results[0].parts] == [100, 200, 50] and r.results[1].parts is None
        for kw, count in (({"account_number": "S2"}, 1), ({"account_number": "S1"}, 2), ({"account_number": "MM"}, 1),
                          ({"account_number": "S3"}, 0), ({"esiid": "ES2"}, 1), ({"esiid": "EM"}, 1),
                          ({"customer_name": "site s2"}, 1), ({"customer_name": "site mm"}, 1), ({"status_filter": "BOUNCED"}, 0),
                          ({"account_number": "MM", "status_filter": "BOUNCED"}, 0)):
            got = await listed(**kw)
            assert (got.total, len(got.results)) == (count, count), kw
            assert count != 1 or (got.results[0].id, got.results[0].amount) == (pid, 350)
    run(body, monkeypatch)
