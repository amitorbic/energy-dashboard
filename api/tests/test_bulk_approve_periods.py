"""Mass approve of billing periods (same checks as approving one, per-period results)
(Ready to generate's list is tested in test_bulk_generate_periods).

Uses a throwaway database (bulk_approve_test_tmp); the dev database is not touched.
"""
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from routers import billing_engine as R

TMP_DB = "bulk_approve_test_tmp"


@pytest.mark.parametrize("body", [{}, {"billing_period_ids": []}, {"billing_period_ids": 5},
                                  {"billing_period_ids": ["x"]}, {"billing_period_ids": [None]}])
def test_bad_input(body):
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.bulk_approve_periods(body, None))
    assert e.value.status_code == 422


def test_bulk_approve():
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    await c.execute(text(f"CREATE TABLE {TMP_DB}.billing_periods LIKE {_DEFAULT_DB}.billing_periods"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                rows = [(1, "draft", None), (2, "reviewed", "[]"), (3, "approved", None), (4, "invoiced", None),
                        (5, "draft", '["expired_contract"]'), (6, "reviewed", '["contract_coverage_gap"]'),
                        (7, "draft", '["multi_contract_period"]'), (8, "draft", None)]
                for i, s, f in rows:
                    await db.execute(text(
                        "INSERT INTO billing_periods (id, esi_id, service_start, service_end, status, flags)"
                        " VALUES (:i, :e, '2026-01-01', '2026-01-31', :s, :f)"),
                        {"i": i, "e": f"1044372000000{i:04d}", "s": s, "f": f})
                await db.commit()

                out = await R.bulk_approve_periods({"billing_period_ids": [1, 2, 3, 4, 5, 6, 7, 99, 1]}, db)
                assert (out["succeeded"], out["skipped"]) == (3, 5)
                assert [r["id"] for r in out["results"]] == [1, 2, 3, 4, 5, 6, 7, 99]
                why = {r["id"]: r["reason"] for r in out["results"] if not r["success"]}
                assert why[3] == "Already approved" and why[4] == "Already invoiced"
                assert "expired contract" in why[5] and "contract coverage gap" in why[6]
                assert "not found" in why[99]

            # a new connection sees what was committed
            async with eng.connect() as c:
                got = dict((await c.execute(text("SELECT id, status FROM billing_periods"))).fetchall())
            assert got == {1: "approved", 2: "approved", 3: "approved", 4: "invoiced",
                           5: "draft", 6: "reviewed", 7: "approved", 8: "draft"}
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
