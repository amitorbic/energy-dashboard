"""Account Bills tab: Master Bill No, Posted Date and Market on each bill."""
import asyncio

import pytest
from sqlalchemy import text

TMP_DB = "bills_by_esi_test_tmp"


def test_bill_list_columns():
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db
    from routers.invoice_engine import api_list_invoices_by_esi

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in ("invoices", "billing_periods", "account_ledger", "contract_renewal", "esi_id_master"):
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                # M = master meter, S = its sub, A = a meter on its own.
                await db.execute(text(
                    "INSERT INTO contract_renewal (cust_id, premise_id, status, cust_type, master_customer_id,"
                    " contract_start_date) VALUES"
                    " ('MC', 'M', 'active', 'Master', NULL, '2026-01-01'),"
                    " ('SC', 'S', 'active', 'Sub', 'MC', '2026-01-01'),"
                    " ('AC', 'A', 'active', 'StandAlone', NULL, '2026-01-01')"))
                await db.execute(text("INSERT INTO esi_id_master (esi_id, state) VALUES ('S', 'TX')"))
                await db.execute(text(
                    "INSERT INTO invoices (id, invoice_number, billing_period_id, esi_id, account_number,"
                    " invoice_date, due_date, total_amount, status) VALUES"
                    " (1, 'BM1', 1, 'M', 'MC', '2026-02-07', '2026-02-24', 10, 'posted'),"
                    " (2, 'BS1', 2, 'S', 'SC', '2026-02-07', '2026-02-24', 10, 'posted'),"
                    " (3, 'BS2', 3, 'S', 'SC', '2026-03-07', '2026-03-24', 10, 'draft'),"
                    " (4, 'BA1', 4, 'A', 'AC', '2026-02-07', '2026-02-24', 10, 'posted')"))
                await db.execute(text(
                    "INSERT INTO account_ledger (account_number, esi_id, entry_type, amount, entry_date,"
                    " posted_date, status, invoice_id, created_at) VALUES"
                    " ('SC', 'S', 'invoice', 10, '2026-02-07', '2026-02-07', 'posted', 2, '2026-02-09 10:00:00')"))
                await db.commit()

                s = {r["invoice_number"]: r for r in await api_list_invoices_by_esi("S", db)}
                assert s["BS1"]["master_bill_number"] == "BM1"     # master's bill on the same bill date
                assert s["BS2"]["master_bill_number"] is None      # no master bill that day yet
                assert s["BS1"]["posted_date"] == "2026-02-09"     # the day it was posted
                assert s["BS2"]["posted_date"] is None             # draft
                assert s["BS1"]["market"] == "TX"

                m = await api_list_invoices_by_esi("M", db)
                assert m[0]["master_bill_number"] == "BM1"         # master meter: its own number
                a = await api_list_invoices_by_esi("A", db)
                assert a[0]["master_bill_number"] is None and a[0]["market"] is None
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
