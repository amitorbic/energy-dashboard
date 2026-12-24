"""One going-final + one active home on an ESI ID (Assignment, move-out,
switch): the bill's service period picks the home (user, 2026-12-24)."""
import asyncio
from datetime import date

import pytest
from sqlalchemy import text

TMP_DB = "assignment_home_test_tmp"


def test_customer_id_for_period():
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db
    from controllers import account_ledger as L

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in ("enrollment_masterroll", "payments", "account_ledger"):
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                # A: old home ends 15 Mar, new home starts 15 Mar.
                # C: going final + active, new home's start not saved and old home's end not saved.
                await db.execute(text(
                    "INSERT INTO enrollment_masterroll (esi_id, customer_id, status, service_start, service_end) VALUES"
                    " ('A', 'OLD', 'going_final', '2025-01-01', '2026-03-15'),"
                    " ('A', 'NEW', 'active', '2026-03-15', NULL),"
                    " ('C', 'C1', 'going_final', '2025-01-01', NULL), ('C', 'C2', 'active', NULL, NULL)"))
                await db.commit()
                f = lambda e, a, b: L.customer_id_for_period(db, e, date.fromisoformat(a), date.fromisoformat(b))

                assert await f("A", "2026-02-13", "2026-03-15") == "OLD"   # final bill
                assert await f("A", "2026-03-15", "2026-04-14") == "NEW"   # first bill of the new customer
                assert await f("A", "2026-03-01", "2026-03-30") is None    # spans the change: fits neither
                assert await f("A", "2024-12-01", "2024-12-31") is None    # before either home
                assert await f("C", "2026-04-01", "2026-04-30") is None    # fits both
                assert await f("Z", "2026-04-01", "2026-04-30") is None    # no home

                # Blank end on the going-final home is flagged.
                assert await L.going_final_without_end(db, "C") is True
                assert await L.going_final_without_end(db, "A") is False

                # Entries, payments and transfers: the home whose service covers the day.
                on = lambda e, d: L.account_for_esi(db, e, date.fromisoformat(d))
                assert await on("A", "2026-03-14") == "OLD"
                assert await on("A", "2026-03-15") == "NEW"                # the new home's first day
                assert await on("A", "2024-06-01") is None                 # before either home
                assert await on("C", "2026-04-01") is None                 # both cover it

                # Payments after the change: one names the old customer ID; one names none (not guessed).
                await db.execute(text(
                    "INSERT INTO payments (esiid, account_number, payment_date, received_date, amount, method,"
                    " source, entered_by, status, is_bounced) VALUES"
                    " ('A', 'OLD', '2026-04-01', '2026-04-01', 30, 'ACH', 'MANUAL', 't', 'POSTED', 0),"
                    " ('A', '', '2026-04-02', '2026-04-02', 20, 'ACH', 'MANUAL', 't', 'POSTED', 0)"))
                await L.sync_payments(db, "A")
                got = (await db.execute(text("SELECT account_number, amount FROM account_ledger"
                                             " WHERE entry_type = 'payment' ORDER BY amount"))).fetchall()
                assert [(a, float(m)) for a, m in got] == [("OLD", -30.0), (None, -20.0)]
        finally:
            if eng:
                await eng.dispose()
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            except Exception:
                pass
            await admin.dispose()

    skip = asyncio.run(go())
    if skip:
        pytest.skip(skip)
