"""Payments wait until a person posts them to a customer ID; bounce, unpost and
reverse put back only that payment (user, 2026-12-25)."""
import asyncio
import os
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text

TMP_DB = f"payments_waiting_test_tmp_{os.getpid()}"      # own database per run, so parts can run side by side
TABLES = ("enrollment_masterroll", "payments", "account_ledger", "invoices", "payments_waiting",
          "payments_history", "collections_accounts", "collections_timeline", "collections_payment_plans",
          "payment_plan_installments", "payment_imports",
          "payment_split_parts", "payment_split_credits", "contract_renewal", "enrollment_history", "adjustment_details")
D = date(2026, 12, 1)


def run(body):
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    async def go():
        admin, eng = get_engine_for_db(_DEFAULT_DB), None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in TABLES:
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text(
                    "INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, service_end) VALUES"
                    " ('1','E1','C1','active',NULL),"
                    " ('1','E2','OLD','going_final',NULL), ('1','E2','NEW','active',NULL),"
                    " ('1','E3','GONE1','closed','2025-01-01'), ('1','E3','GONE2','closed','2026-01-01'),"
                    " ('1','E4','TWICE','active',NULL), ('1','E5','TWICE','active',NULL)"))
                await db.commit()
                await body(db)
        finally:
            if eng:
                await eng.dispose()
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            finally:
                await admin.dispose()

    skipped = asyncio.run(go())
    if skipped:
        pytest.skip(skipped)


async def add(db, cust=None, esi=None, amount="100.00", day="2026-12-01", **kw):
    from controllers import payments_waiting as W
    wid = await W.add_waiting(db, "ann", source="PAYMENT_SHEET", customer_id=cust, esi_id=esi,
                              amount=amount, payment_date=day, received_date=D, **kw)
    await db.commit()
    return wid


async def seen(db, wid):
    from controllers import payments_waiting as W
    return next(x for x in (await W.list_waiting(db, limit=500))["results"] if x["id"] == wid)


async def one(db, sql, **p):
    return (await db.execute(text(sql), p)).mappings().first()


async def account(db, **kw):
    from models.collections import CollectionsAccount
    v = dict(esiid="E1", account_number="C1", customer_name="One", track="ACTIVE", stage="REMINDER",
             usage_balance=300, etf_amount=0, days_overdue=5)
    a = CollectionsAccount(**{**v, **kw})
    db.add(a)
    await db.commit()
    return a


async def bal(db, a):
    await db.commit()
    await db.refresh(a)
    return round(float(a.usage_balance), 2)


def test_reading_dates_and_amounts():
    from controllers.payments_waiting import read_amount, read_date
    assert read_date("12/1/2026") == read_date("2026-12-01 00:00:00") == D
    for bad in ("", "nan", "12", "Dec 2026", "someday", "1/1/1900", None):
        assert read_date(bad) is None, bad
    assert read_amount("$1,234.5") == Decimal("1234.50")
    for bad in ("", "abc", "nan", "inf", "1e20", None):
        assert read_amount(bad) is None, bad


def test_customer_id_rule_and_flags():
    from controllers import payments_waiting as W

    async def body(db):
        r = await seen(db, await add(db, "C1", "E1"))
        assert r["ready"] and r["home"]["esi_id"] == "E1"
        r = await seen(db, await add(db, None, "E1", "2"))
        assert r["ready"] and r["suggested_customer_id"] == "C1" and r["customer_id"] is None
        r = await seen(db, await add(db, None, "E2", "3"))
        assert not r["ready"] and r["suggested_customer_id"] is None
        assert {c["customer_id"] for c in r["choices"]} == {"OLD", "NEW"}
        assert (await seen(db, await add(db, None, "E3", "4")))["suggested_customer_id"] == "GONE2"
        for args, words in ((("NOPE", None, "5"), "not found"), (("C1", "E2", "6"), "does not belong"),
                            ((None, None, "7"), "No customer ID and no ESI ID"), ((None, "E9", "8"), "no home"),
                            (("TWICE", None, "9"), "more than one ESI ID"), (("C1", None, "abc"), "could not be read"),
                            (("C1", None, "0"), "more than zero"), (("C1", None, "-5"), "more than zero"),
                            (("C1", None, "10", "whenever"), "date could not be read"),
                            (("C1", None, "11", ""), "date is missing")):
            wid = await add(db, *args)
            r = await seen(db, wid)
            assert not r["ready"] and any(words in f for f in r["flags"]), (args, r["flags"])
            got = await W.post_many(db, [{"id": wid, "customer_id": args[0] or "C1"}], "bob")
            if args[0]:
                assert not got["posted"] and words in got["skipped"][0]["reason"]
        assert (await one(db, "SELECT COUNT(*) n FROM payments"))["n"] == 1  # only the row with no IDs, given C1
    run(body)


def test_duplicates():
    from controllers import payments_waiting as W

    async def body(db):
        a = await add(db, "C1", None, "50", reference_number="R1")
        assert (await seen(db, a))["ready"]
        b = await add(db, None, "E1", "50")                                        # same customer, amount, date
        assert (await seen(db, b))["duplicate_of"]["id"] == a
        assert (await seen(db, a))["ready"]                                        # only the later one is marked
        c = await add(db, "C1", None, "50", "2026-12-09", reference_number="R1")   # same reference, other date
        assert (await seen(db, c))["duplicate_of"]
        assert (await seen(db, await add(db, "NEW", None, "50", reference_number="R1")))["ready"]   # other customer
        assert (await seen(db, await add(db, "C1", None, "51", reference_number="R1")))["ready"]    # other amount

        assert (await W.post_many(db, [{"id": a, "customer_id": "C1"}], "bob"))["posted"]
        got = await W.post_many(db, [{"id": b, "customer_id": "C1"}], "bob")
        assert "already posted" in got["skipped"][0]["reason"]
        await W.not_duplicate(db, b, "two checks the same day", "bob")
        assert (await seen(db, b))["ready"]
        await W.edit_waiting(db, b, {"payment_date": date(2026, 12, 2)}, "bob")
        assert (await one(db, "SELECT * FROM payments_waiting WHERE id=:i", i=b))["not_duplicate_by"] is None
        assert (await seen(db, b))["ready"]                                        # other date now
    run(body)


def test_post_writes_everything_at_once_and_unpost_undoes_it():
    from controllers import account_ledger as L, payments_waiting as W

    async def body(db):
        mine = await account(db)
        other = await account(db, account_number="C9", usage_balance=900)          # another customer, same ESI ID
        wid = await add(db, None, "E1", "100", reference_number="CHK 7", method="check")
        [p] = (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"]
        pid = p["payment_id"]
        pay = await one(db, "SELECT * FROM payments WHERE id=:i", i=pid)
        assert (pay["account_number"], pay["esiid"], pay["entered_by"], pay["method"]) == ("C1", "E1", "bob", "CHECK")
        led = await one(db, "SELECT * FROM account_ledger WHERE payment_id=:i", i=pid)
        assert (led["account_number"], led["amount"], led["status"], led["posted_date"]) == ("C1", -100, "posted", D)
        assert await bal(db, mine) == 200 and await bal(db, other) == 900
        await L.sync_payments(db, "E1")                                            # billing's sync adds nothing
        assert (await one(db, "SELECT COUNT(*) n FROM account_ledger"))["n"] == 1
        again = await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob")
        assert "already posted" in again["skipped"][0]["reason"]

        later = await add(db, "C1", None, "30", "2026-12-05")
        await W.post_many(db, [{"id": later, "customer_id": "C1"}], "bob")
        assert await bal(db, mine) == 170
        assert await W.unpost(db, pid, "posted to the wrong customer", "boss") == wid
        assert await bal(db, mine) == 270                                          # the later payment is kept
        assert round(float(mine.last_payment_amount), 2) == 30
        assert await one(db, "SELECT * FROM payments WHERE id=:i", i=pid) is None
        assert await one(db, "SELECT * FROM account_ledger WHERE payment_id=:i", i=pid) is None
        w = await one(db, "SELECT * FROM payments_waiting WHERE id=:i", i=wid)
        assert w["status"] == "waiting" and w["amount"] == 100
        await W.edit_waiting(db, wid, {"customer_id": "NEW", "esi_id": None}, "bob")
        [p2] = (await W.post_many(db, [{"id": wid, "customer_id": "NEW"}], "bob"))["posted"]
        assert (await one(db, "SELECT * FROM account_ledger WHERE payment_id=:i", i=p2["payment_id"]))["esi_id"] == "E2"
        acts = [h["action"] for h in await W.history(db, waiting_id=wid)]
        assert acts == ["added", "posted", "unposted", "edited", "posted"]
        assert acts == [h["action"] for h in await W.history(db, payment_id=pid)]
    run(body)


def test_nothing_is_saved_when_a_part_fails(monkeypatch):
    from controllers import payments_waiting as W

    async def body(db):
        a = await account(db)
        wid = await add(db, "C1")

        async def boom(*x, **k):
            raise W.ledger.LedgerError("no")
        monkeypatch.setattr(W.ledger, "insert_entry", boom)
        assert (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["skipped"]
        assert (await one(db, "SELECT COUNT(*) n FROM payments"))["n"] == 0
        assert await bal(db, a) == 300 and (await seen(db, wid))["ready"]
    run(body)


def test_closed_account_opens_again_and_installment_is_given_back():
    from controllers import payments_waiting as W
    from models.payment import PaymentPlanInstallment

    async def body(db):
        a = await account(db, usage_balance=100, is_payment_plan=True)
        db.add(PaymentPlanInstallment(payment_plan_id=1, collections_account_id=a.id, installment_number=1,
                                      due_date=D, amount_due=100, status="SCHEDULED"))
        await db.commit()
        wid = await add(db, "C1")
        [p] = (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"]
        assert await bal(db, a) == 0 and a.is_paid
        assert (await one(db, "SELECT * FROM payment_plan_installments"))["payment_id"] == p["payment_id"]
        await W.unpost(db, p["payment_id"], "entered by mistake", "boss")
        assert await bal(db, a) == 100 and not a.is_paid and a.stage.value == "REMINDER"
        assert float(a.amount_paid) == 0 and a.last_payment_date is None
        i = await one(db, "SELECT * FROM payment_plan_installments")
        assert (i["status"], i["payment_id"], float(i["paid_amount"])) == ("SCHEDULED", None, 0.0)
    run(body)


def test_bounce_adds_back_only_that_payment():
    from controllers import account_ledger as L, payments_waiting as W
    from controllers.payment import mark_bounced

    async def body(db):
        a = await account(db)
        ids = []
        for amt, day in (("100", "2026-12-01"), ("50", "2026-12-02")):
            w = await add(db, "C1", None, amt, day)
            ids.append((await W.post_many(db, [{"id": w, "customer_id": "C1"}], "bob"))["posted"][0]["payment_id"])
        # Even on a posted bill a bounce is allowed: the returned row goes on the next one.
        await db.execute(text("UPDATE account_ledger SET billed_invoice_id = 1 WHERE payment_id = :p"), {"p": ids[0]})
        await db.commit()
        p = await mark_bounced(db, ids[0], "NSF", "bob", notes="bank letter")
        assert p.status.value == "BOUNCED" and p.notes == "bank letter"
        assert await bal(db, a) == 250                                             # not 300: the 50 is kept
        r = await one(db, "SELECT * FROM account_ledger WHERE entry_type='returned_payment'")
        assert (r["account_number"], r["amount"], r["billed_invoice_id"]) == ("C1", 100, None)
        await L.sync_payments(db, "E1")
        assert (await one(db, "SELECT COUNT(*) n FROM account_ledger"))["n"] == 3
        for f in (mark_bounced(db, ids[0], "NSF", "bob"), W.unpost(db, ids[0], "entered by mistake", "boss")):
            with pytest.raises(ValueError, match="is bounced"):
                await f
            await db.rollback()
        w = await add(db, "C1")                                                    # the replacement payment
        assert (await seen(db, w))["ready"]
    run(body)


def test_reverse_when_on_a_posted_bill():
    from controllers import payments_waiting as W

    async def body(db):
        a = await account(db)
        wid = await add(db, "C1")
        pid = (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"][0]["payment_id"]
        with pytest.raises(W.PaymentRefused, match="Unpost it instead"):
            await W.reverse(db, pid, "entered by mistake", "boss")
        await db.rollback()
        await db.execute(text("UPDATE account_ledger SET billed_invoice_id = 1"))
        await db.commit()
        with pytest.raises(W.PaymentRefused, match="Reverse it instead"):
            await W.unpost(db, pid, "entered by mistake", "boss")
        await db.rollback()
        no = await W.reverse(db, pid, "entered by mistake", "boss")
        fix = await one(db, "SELECT * FROM account_ledger WHERE entry_no=:n", n=no)
        assert (fix["amount"], fix["status"], fix["account_number"], fix["billed_invoice_id"]) == (100, "posted", "C1", None)
        assert (await one(db, "SELECT status s FROM payments"))["s"] == "REVERSED" and await bal(db, a) == 300
    run(body)


def test_unpost_puts_back_the_last_payment_from_before():
    from controllers import payments_waiting as W

    async def body(db):
        a = await account(db, last_payment_date=date(2026, 10, 3), last_payment_amount=44, amount_paid=44)
        wid = await add(db, "C1")
        pid = (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"][0]["payment_id"]
        await W.unpost(db, pid, "entered by mistake", "boss")
        await bal(db, a)
        assert (str(a.last_payment_date)[:10], float(a.last_payment_amount)) == ("2026-10-03", 44)
    run(body)


def test_etf_part_comes_back():
    from controllers import payments_waiting as W

    async def body(db):
        a = await account(db, usage_balance=100, etf_amount=80, etf_status="PENDING")
        wid = await add(db, "C1", None, "180", applied_to="BOTH", applied_to_etf=80)
        pid = (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"][0]["payment_id"]
        assert await bal(db, a) == 0 and float(a.etf_amount) == 0
        await W.unpost(db, pid, "entered by mistake", "boss")
        assert await bal(db, a) == 100
        assert float(a.etf_amount) == 80 and a.etf_status.value == "PENDING" and not a.etf_flag
    run(body)


def test_unpost_payment_from_before_the_waiting_list():
    from controllers import payments_waiting as W

    async def body(db):
        await db.execute(text(
            "INSERT INTO payments (esiid, customer_name, payment_date, received_date, amount, method, source, entered_by,"
            " balance_before, balance_after, usage_balance_before, usage_balance_after)"
            " VALUES ('E1','One','2026-12-01','2026-12-01',20,'ACH','MANUAL','x',0,0,0,0)"))
        await db.commit()
        wid = await W.unpost(db, 1, "entered by mistake", "boss")
        r = await seen(db, wid)
        assert r["suggested_customer_id"] == "C1" and r["amount"] == 20 and r["ready"]
    run(body)


def test_removed_and_due_order():
    from controllers import payments_waiting as W

    async def body(db):
        today = date.today()
        await account(db, due_date=today + timedelta(20))
        await account(db, esiid="E2", account_number="NEW", due_date=today + timedelta(1))
        await account(db, esiid="E2", account_number="OLD", due_date=today - timedelta(4))
        a, b, c, d = [await add(db, x, None, str(i + 1)) for i, x in enumerate(("GONE1", "C1", "NEW", "OLD"))]
        r = await W.list_waiting(db)
        assert [x["id"] for x in r["results"]] == [d, c, b, a]
        assert [x["due"] for x in r["results"]] == ["past", "soon", None, None]
        await W.remove(db, a, "sent to us by mistake", "bob")
        assert (await W.list_waiting(db))["counts"]["waiting"] == 3
        assert [x["id"] for x in (await W.list_waiting(db, "removed"))["results"]] == [a]
        assert "already removed" in (await W.post_many(db, [{"id": a, "customer_id": "GONE1"}], "bob"))["skipped"][0]["reason"]
    run(body)


def test_upload_puts_every_row_on_the_waiting_list():
    from controllers import payments_waiting as W
    from routers.imports import _apply_mapping, _process_payment_sheet

    async def body(db):
        m = {"CUST_ID": "account_number", "AMT": "amount", "DAY": "payment_date", "REF": "reference_number"}
        raw = [{"CUST_ID": "C1", "AMT": "$1,000.50", "DAY": "12/01/2026", "REF": "A"},
               {"CUST_ID": float("nan"), "AMT": "5", "DAY": "12/01/2026", "REF": "B"},
               {"CUST_ID": "C1", "AMT": "x", "DAY": "bad", "REF": "C"},
               {"CUST_ID": float("nan"), "AMT": float("nan"), "DAY": float("nan"), "REF": float("nan")}]
        got = await _process_payment_sheet(db, _apply_mapping(raw, m, "PAYMENT_SHEET"), "ann")
        assert got["processed"] == 3 and not got["errors"]
        r = await W.list_waiting(db)
        assert r["counts"]["waiting"] == 3 and r["counts"]["ready"] == 1
        assert (await one(db, "SELECT COUNT(*) n FROM payments"))["n"] == 0
    run(body)


def test_routes_and_who_may_use_them():
    from middleware.auth import require_admin
    from routers.payment import router
    paths = [r.path for r in router.routes]
    assert "/api/payments" in paths  # the page asks without the slash; no redirect
    for p in ("/api/payments/waiting", "/api/payments/history"):
        assert paths.index(p) < paths.index("/api/payments/{payment_id}")
    for r in router.routes:
        if r.path.endswith(("/unpost", "/reverse")):
            assert require_admin in [d.call for d in r.dependant.dependencies], r.path
