"""Bundled contracts: the rate already includes the TDSP's charges, so an 810
line is linked to the period but never charged to the customer.

Uses a throwaway database (bundled_test_tmp); the dev database is not touched.
"""
import asyncio
import json
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from controllers import bill_exceptions as X
from controllers import billing_engine as B

TMP_DB = "bundled_test_tmp"
TABLES = ["contract_renewal", "billing_periods", "billing_period_charges", "edi_867_usage",
          "edi_810_line_items", "tdsp_charge_mappings", "contract_addon_charges", "addon_charge_types",
          "addon_charge_type_rates", "invoices", "edi_files"]
ESI = "10443720000000031"


def seg(a, b, bundled):
    return {"rate_str": "0.10", "other": "0", "c_start": a, "ov_start": a, "ov_end": b,
            "seg_days": (b - a).days, "serial": 1, "bundled": bundled}


def test_flags():
    a, m, z = date(2026, 1, 1), date(2026, 1, 16), date(2026, 1, 31)
    f = lambda *s: B._compute_energy_from_segments(list(s), 30, D("1000"))["flags"]
    assert f(seg(a, z, False)) == [] and f(seg(a, z, True)) == [X.BUNDLED]
    assert X.BUNDLED in f(seg(a, m, True), seg(m, z, True))
    assert X.BUNDLED_MIXED in f(seg(a, m, True), seg(m, z, False))
    assert X.BUNDLED not in X.HOLD and X.BUNDLED_MIXED in X.HOLD and X.BUNDLED_MIXED not in X.REVERT_ONLY


@pytest.mark.parametrize("bundled", [0, 1])
def test_tdsp_charges(bundled):
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            async with admin.begin() as c:
                await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                for t in TABLES:
                    await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                a, z = date(2026, 1, 1), date(2026, 1, 31)
                await db.execute(text("SET SESSION sql_mode=''"))
                await db.execute(text("SET FOREIGN_KEY_CHECKS=0"))
                await db.execute(text(
                    "INSERT INTO contract_renewal (premise_id, cust_id, status, contract_rate, other_charge, bundled,"
                    " contract_start_date, contract_end_date) VALUES (:e, 'C1', 'active', '0.10', '0', :b, '2025-06-01', '06/01/2027')"),
                    {"e": ESI, "b": bundled})
                m = (await db.execute(text(
                    "INSERT INTO tdsp_charge_mappings (charge_code, billing_category, is_taxable)"
                    " VALUES ('BAS001', 'tdsp_delivery', 1)"))).lastrowid
                await db.execute(text(
                    "INSERT INTO edi_810_line_items (edi_file_id, esi_id, service_start, service_end, charge_code,"
                    " charge_amount, mapping_id, status) VALUES (1, :e, :a, :z, 'BAS001', 25, :m, 'mapped')"),
                    {"e": ESI, "a": a, "z": z, "m": m})
                u = (await db.execute(text(
                    "INSERT INTO edi_867_usage (edi_file_id, esi_id, service_start, service_end, billing_days, usage_kwh, status)"
                    " VALUES (1, :e, :a, :z, 30, 1000, 'pending')"), {"e": ESI, "a": a, "z": z})).lastrowid
                bp = (await B.build_period_from_usage(db, u))["billing_period_id"]

                async def state():
                    r = (await db.execute(text(
                        "SELECT flags, has_810, energy_charge,"
                        " (SELECT COUNT(*) FROM billing_period_charges WHERE billing_period_id = bp.id AND charge_source='tdsp'),"
                        " (SELECT COUNT(*) FROM edi_810_line_items WHERE billing_period_id = bp.id)"
                        " FROM billing_periods bp WHERE id = :i"), {"i": bp})).one()
                    return json.loads(r[0] or "[]"), r[1], r[2], r[3], r[4]
                want = ([X.BUNDLED] if bundled else [], 1, D("100.00"), 1 - bundled, 1)
                assert await state() == want
                # revert and bill again gives the same result
                await db.execute(text("DELETE FROM billing_period_charges"))
                await B.recompute_billing_period(db, bp)
                assert await state() == want
                await db.rollback()
        finally:
            if eng:
                await eng.dispose()
            async with admin.begin() as c:
                await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await admin.dispose()
    asyncio.run(go())
