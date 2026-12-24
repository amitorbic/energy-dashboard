"""After-billing exceptions (the old system's 36 checks) on draft bills."""
import asyncio
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import text

TMP_DB = "postbill_exceptions_test_tmp"


def _bill(**kw):
    b = dict(id=1, billing_period_id=11, esi_id="E1", account_number="CUST1",
             service_start=date(2026, 3, 1), service_end=date(2026, 3, 31), billing_days=30,
             usage_kwh=Decimal("1000"), energy_charge=Decimal("80"), meter_fee=Decimal("5"),
             contract_rate=Decimal("0.08"), tdsp_total=Decimal("40"), total_amount=Decimal("130"),
             tax_total=Decimal("5"), previous_balance=Decimal("0"), payments_total=Decimal("0"),
             amount_due=Decimal("130"), purpose="ORIGINAL", flags=None)
    b.update(kw)
    return b


def test_postbill_checks():
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db
    from controllers import postbill_exceptions as P

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in ("contract_renewal", "billing_period_charges", "edi_810_line_items",
                              "enrollment_masterroll", "invoices"):
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                # E1: commercial, fixed rate, clean. E2: residential LMP sub whose master differs.
                # E3: residential sub with no master, going final.
                await db.execute(text(
                    "INSERT INTO contract_renewal (cust_id, premise_id, status, account_type, plan_group, contract_type,"
                    " contract_rate, contract_start_date, contract_end_date, cust_type, master_customer_id, bill_mode,"
                    " auto_pay_type, due_days, puc_tax_exempt) VALUES"
                    " ('CUST1', 'E1', 'active', 'standalone', 'C1', 'Fix', '0.08', '2026-01-01', '2027-01-01',"
                    "  'StandAlone', NULL, 'Email', NULL, 16, NULL),"
                    " ('CUST2', 'E2', 'active', 'standalone', 'R1', 'LMP', '0.08', '2026-01-01', '2027-01-01',"
                    "  'Sub', 'M1', 'Paper', 'C', 20, '100'),"
                    " ('M1', 'EM', 'active', 'standalone', 'C1', 'Fix', '0.08', '2026-01-01', '2027-01-01',"
                    "  'Master', NULL, 'Email', NULL, 16, NULL),"
                    " ('CUST3', 'E3', 'active', 'standalone', 'R1', 'Fix', '0.08', '2026-01-01', '2027-01-01',"
                    "  'Sub', 'NOPE', 'Email', NULL, 16, NULL)"))
                await db.execute(text(
                    "INSERT INTO billing_period_charges (billing_period_id, charge_source, charge_category, charge_code, amount)"
                    " VALUES (11, 'tax', 'tax', 'STATE_TAX', 5), (11, 'tax', 'tax', 'MGRT', 1), (11, 'tax', 'tax', 'PUCA', 1)"))
                await db.execute(text(
                    "INSERT INTO edi_810_line_items (billing_period_id, esi_id, charge_unit, charge_quantity, status)"
                    " VALUES (22, 'E2', 'KH', 900, 'active')"))
                await db.execute(text(
                    "INSERT INTO enrollment_masterroll (esi_id, customer_id, status) VALUES"
                    " ('E1', 'CUST1', 'active'), ('E2', 'CUST2', 'active'), ('E3', 'CUST3', 'going_final')"))
                await db.execute(text(
                    "INSERT INTO invoices (id, invoice_number, billing_period_id, esi_id, account_number, invoice_date,"
                    " due_date, total_amount, status) VALUES (900, 'OLD1', 10, 'E1', 'CUST1', '2026-03-01', '2026-03-17', 100, 'posted')"))
                await db.commit()

                got = await P.exceptions_for(db, [
                    _bill(),
                    _bill(id=2, billing_period_id=22, esi_id="E2", account_number="CUST2",
                          energy_charge=Decimal("30"), tdsp_total=Decimal("10"), total_amount=Decimal("45"),
                          tax_total=Decimal("0"), previous_balance=Decimal("100"), payments_total=Decimal("40"),
                          amount_due=Decimal("105"), contract_rate=Decimal("0.09")),
                    _bill(id=3, billing_period_id=33, esi_id="E3", account_number="CUST3", billing_days=1,
                          usage_kwh=Decimal("0"), energy_charge=Decimal("0"), meter_fee=Decimal("0"),
                          total_amount=Decimal("50"), amount_due=Decimal("50")),
                ])

                assert got[1] == []   # commercial, priced 8c, TDSP 50% of energy, taxes billed, not first

                e2 = set(got[2])
                assert {"tax_is_zero", "rated_usage_differs", "residential_grt_or_puc_missing",
                        "residential_tax_exempt", "mcpe_bill", "lmp_rate_out_of_range",
                        "residential_price_low", "partial_payment", "first_bill", "state_tax_missing",
                        "autopay_with_balance", "rate_differs_from_contract", "autopay_previous_not_paid",
                        "master_sub_due_days_differ", "master_sub_autopay_differs",
                        "master_sub_bill_mode_differs"} <= e2
                assert "sub_without_master" not in e2 and "final_bill" not in e2

                e3 = set(got[3])
                assert {"sub_without_master", "zero_usage", "zero_meter_fee", "final_bill",
                        "master_sub_final", "first_bill_going_final", "one_day_period"} <= e3
                assert "short_period" not in e3                 # final bills are expected to be short
                assert "usage_billed_no_energy_charge" not in e3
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


def test_every_old_check_is_listed_once():
    from controllers import postbill_exceptions as P
    assert [n for _, n, _ in P.CHECKS] == list(range(1, 37))
    assert len({k for k, _, _ in P.CHECKS}) == 36
    assert set(P.OPEN) <= set(P.LABELS)
