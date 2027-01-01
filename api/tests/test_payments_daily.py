"""Daily posting: only confirmed customer IDs with nothing to check (user, 2026-12-26)."""
import asyncio
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

import tests.test_payments_waiting as base
from tests.test_payments_waiting import account, add, bal, one, run, seen


@pytest.fixture(autouse=True)
def _runs_table(monkeypatch):
    monkeypatch.setattr(base, "TABLES", base.TABLES + ("payment_posting_runs",))


def test_posts_only_confirmed_and_leaves_the_rest_with_a_reason():
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        mine = await account(db)
        good = await add(db, "C1", None, "100")
        chosen = await add(db, None, "E2", "20")
        await W.edit_waiting(db, chosen, {"customer_id": "NEW"}, "ann")            # a person saved it
        guess = await add(db, None, "E1", "30")
        later = await add(db, "C1", None, "40", date.today() + timedelta(1))
        await add(db, "C1", None, "secret words")
        await add(db, "C1", None, "100")                                           # duplicate of the first
        await add(db, None, "E2", "60")

        dry = await P.run_daily(db, dry_run=True)
        assert dry["posted_count"] == 2 and dry["posted_amount"] == Decimal("120")
        assert (await one(db, "SELECT COUNT(*) n FROM payments"))["n"] == 0 and await P.last_run(db) is None

        r = await P.run_daily(db)
        assert (r["status"], r["posted_count"], r["posted_amount"], r["left_count"], r["failed_count"], r["problem"]) \
            == ("done", 2, 120.0, 5, 0, None)
        assert r["left_reasons"] == dry["left_reasons"] == {
            "The customer ID is only suggested": 1, "The payment date is in the future": 1,
            "Amount could not be read": 1, "Looks like a duplicate of another waiting payment": 1,
            "This ESI ID has more than one customer": 1}
        assert await bal(db, mine) == 200
        for wid, cust in ((good, "C1"), (chosen, "NEW")):
            w = await one(db, "SELECT * FROM payments_waiting WHERE id=:i", i=wid)
            assert (w["status"], w["customer_id"]) == ("posted", cust)
            h = (await W.history(db, waiting_id=wid))[-1]
            assert (h["action"], h["actor"]) == ("posted", P.RUN_BY)
        assert (await one(db, "SELECT COUNT(*) n FROM account_ledger"))["n"] == 2
        assert (await seen(db, guess))["person_only"] and (await seen(db, later))["person_only"]

        r = await P.run_daily(db)                                                  # again: nothing twice
        assert r["posted_count"] == 0 and await bal(db, mine) == 200
        assert (await W.post_many(db, [{"id": guess, "customer_id": "C1"}], "bob"))["posted"]   # a person still can
    run(body)


def test_unposted_payment_is_not_posted_straight_back():
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        wid = await add(db, "C1")
        await P.run_daily(db)
        pid = (await one(db, "SELECT * FROM payments"))["id"]
        await W.unpost(db, pid, "posted to the wrong customer", "boss")
        r = await P.run_daily(db)
        assert r["posted_count"] == 0 and r["left_reasons"] == {"It was unposted before": 1}
        assert (await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "bob"))["posted"]
    run(body)


def test_changed_between_the_list_and_the_save():
    """The rule is checked again once the row is locked."""
    from controllers import payments_waiting as W

    async def body(db):
        wid = await add(db, None, "E1")
        got = await W.post_many(db, [{"id": wid, "customer_id": "C1"}], "x", daily=True)
        assert not got["posted"] and "only suggested" in got["skipped"][0]["reason"]
    run(body)


def test_one_bad_payment_does_not_stop_the_others(monkeypatch):
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        bad, good = await add(db, "C1", None, "1"), await add(db, "C1", None, "2")
        real = W.post_one

        async def flaky(db, wid, *a):
            if wid == bad:
                raise RuntimeError("boom")
            return await real(db, wid, *a)
        monkeypatch.setattr(W, "post_one", flaky)
        r = await P.run_daily(db)
        assert (r["posted_count"], r["failed_count"]) == (1, 1) and "unexpected error" in r["problem"]
        assert (await one(db, "SELECT status s FROM payments_waiting WHERE id=:i", i=good))["s"] == "posted"
        assert (await seen(db, bad))["ready"]
    run(body)


def test_two_runs_cannot_overlap_and_problems_are_told(monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        await add(db, "C1")
        real, inside, go = W.post_one, asyncio.Event(), asyncio.Event()

        async def slow(*a):
            inside.set()
            await go.wait()
            return await real(*a)
        monkeypatch.setattr(W, "post_one", slow)
        first = asyncio.create_task(P.run_daily(db))
        await inside.wait()
        async with AsyncSession(db.bind) as other:
            with pytest.raises(ValueError, match="already running"):
                await P.run_daily(other)
        go.set()
        assert (await first)["posted_count"] == 1

        for change, words in (
                ("started_at = UTC_TIMESTAMP() - INTERVAL 26 HOUR", "did not run"),
                ("status = 'running', started_at = UTC_TIMESTAMP() - INTERVAL 2 HOUR", "did not finish"),
                ("status = 'failed'", "failed")):
            await db.execute(text(f"UPDATE payment_posting_runs SET {change}"))
            await db.commit()
            assert words in (await P.last_run(db))["problem"]
        await db.execute(text("UPDATE payment_posting_runs SET status = 'running'"))
        await db.commit()
        await P.run_daily(db)                                                      # the dead run is closed
        assert (await one(db, "SELECT * FROM payment_posting_runs ORDER BY id LIMIT 1"))["error"] == "Stopped before it finished"
    run(body)


def test_a_run_that_breaks_is_recorded(monkeypatch):
    from controllers import payments_daily as P, payments_waiting as W

    async def body(db):
        async def boom(*a, **k):
            raise RuntimeError("boom")
        monkeypatch.setattr(W, "check", boom)
        r = await P.run_daily(db)
        assert r["status"] == "failed" and r["error"] == "Unexpected error (RuntimeError)"
    run(body)
