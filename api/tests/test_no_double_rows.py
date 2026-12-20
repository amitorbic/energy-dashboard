"""
Re-uploading must replace, never double, even on a database whose tables have
lost their unique keys; and new-tenant setup must refuse to copy such a database.

Runs in a throwaway local database (created and dropped here) so no real table is
touched.
"""
import uuid
from datetime import date

import aiomysql
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

import ingest_load
import populate_customer_forecast_dates as rebuild
from routers.admin_portfolio_contracts import _sync_forecast_tables_bulk
from scripts import provision_tenant as prov
from utils import database

pytestmark = pytest.mark.asyncio(loop_scope="module")

DB = f"zz_test_keys_{uuid.uuid4().hex[:8]}"
TABLES = ("customer_forecast_dates", "future_forecast_dates", "ercot_load_history")


async def _connect(db=""):
    return await aiomysql.connect(
        host=prov._DB_HOST, port=prov._DB_PORT, user=prov._DB_USER,
        password=prov._DB_PASSWORD, db=db or None, autocommit=True,
    )


async def _all(conn, sql):
    async with conn.cursor() as cur:
        await cur.execute(sql)
        return list(await cur.fetchall())


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def conn():
    assert prov._DB_HOST in ("localhost", "127.0.0.1"), "local database only"
    c = await _connect()
    await _all(c, f"CREATE DATABASE `{DB}` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci")
    try:
        await _all(c, f"USE `{DB}`")
        for t in TABLES:
            # AS SELECT copies the columns without any key, like the bad import did.
            await _all(c, f"CREATE TABLE {t} AS SELECT * FROM `{prov._SOURCE_DB}`.{t} WHERE 1=0")
        await _all(c, "CREATE TABLE contract_renewal AS "
                      f"SELECT * FROM `{prov._SOURCE_DB}`.contract_renewal WHERE 1=0")
        yield c
    finally:
        await _all(c, f"DROP DATABASE `{DB}`")
        c.close()


@pytest_asyncio.fixture(autouse=True, loop_scope="module")
async def empty(conn):
    for t in (*TABLES, "contract_renewal"):
        await _all(conn, f"DELETE FROM {t}")
    yield


def _row(i, kwh, kind="Fix"):
    return {"esi_id": f"ZZ{i}", "load_profile": "BUSLOLF_COAST_IDR_WS_NOTOU", "annual_volume": str(kwh),
            "contract_type": kind, "contract_start_date": date(2026, 1, 1), "contract_end_date": date(2030, 1, 1)}


async def _upload(rows):
    engine = create_async_engine(database._build_url(DB), poolclass=NullPool)
    async with AsyncSession(engine) as session:
        await _sync_forecast_tables_bulk(session, rows)
        await session.commit()
    await engine.dispose()


async def test_second_upload_replaces_without_a_unique_key(conn):
    await _upload([_row(i, 100) for i in range(700)])
    await _upload([_row(i, 200, "Future" if i < 10 else "Fix") for i in range(700)])
    assert await _all(conn, "SELECT COUNT(*), COUNT(DISTINCT esid), SUM(annual_kwh) FROM customer_forecast_dates") \
        == [(690, 690, 690 * 200)]
    assert await _all(conn, "SELECT COUNT(*), COUNT(DISTINCT esid) FROM future_forecast_dates") == [(10, 10)]


async def test_rebuild_script_twice_keeps_one_row_per_customer(conn):
    cols = {r[0] for r in await _all(conn, "SHOW COLUMNS FROM contract_renewal")}
    assert {"premise_id", "contract_renewal_usage"} <= cols
    await _all(conn, "SET SESSION sql_mode=''")
    for usage, esid in ((5, "ZZ1"), (7, "ZZ1"), (3, "ZZ2")):
        await _all(conn, "INSERT INTO contract_renewal (premise_id, load_profile, contract_renewal_usage, "
                         f"contract_end_date) VALUES ('{esid}', 'BUSLOLF_COAST_IDR_WS_NOTOU', '{usage}', '01/01/2031')")
    await rebuild.populate(conn)
    await rebuild.populate(conn)
    assert sorted(await _all(conn, "SELECT esid, COUNT(*) FROM customer_forecast_dates GROUP BY esid")) \
        == [("ZZ1", 1), ("ZZ2", 1)]


async def test_loading_an_ercot_file_twice_adds_nothing_and_keeps_the_repeated_hour(conn):
    rows = [(date(2025, 11, 2), h, flag, *[1.0] * 9) for h, flag in ((1, None), (2, None), (2, "Y"), (3, None))]
    assert await ingest_load.insert_batch(conn, rows) == 4
    assert await ingest_load.insert_batch(conn, rows) == 0
    assert await _all(conn, "SELECT COUNT(*) FROM ercot_load_history") == [(4,)]


async def test_setup_sees_lost_keys_and_passes_a_complete_database(conn):
    async with conn.cursor() as cur:
        missing = await prov.find_missing_keys(cur)
    assert "customer_forecast_dates: unique key (esid)" in missing
    assert any(m.startswith("ercot_load_history: ") for m in missing)

    source = await _connect(prov._SOURCE_DB)
    async with source.cursor() as cur:
        assert await prov.find_missing_keys(cur) == []
    source.close()
