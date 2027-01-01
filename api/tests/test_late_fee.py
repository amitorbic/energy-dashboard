"""Due days and late fees (billing engine step 3).

Pure math runs without a database. The database test builds a throwaway
database (latefee_test_tmp) with the structure of the tables it touches and
drops it afterwards; the dev database is not touched.
"""
import asyncio
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from controllers import account_ledger as L
from controllers import invoice_engine as IE
from controllers import late_fee as LF

TMP_DB = "latefee_test_tmp"
TABLES = ["enrollment_masterroll", "invoices", "account_ledger", "contract_renewal", "billing_periods",
          "billing_period_charges", "payments", "user_log", "invoice_sequence_tracker",
          "gros_tax_rates", "puca_tax_rates", "tax_jurisdiction_rates"]
E1, E2, E3 = "10443720000000011", "10443720000000012", "10443720000000013"


def row(id, t, amount, posted=date(2026, 1, 10), billed=None, status="posted"):
    return {"id": id, "entry_type": t, "amount": D(str(amount)), "tax_amount": D("0"),
            "status": status, "posted_date": posted, "billed_invoice_id": billed}


# ── pure math ────────────────────────────────────────────────────────────────

def test_unpaid_leaves_out_late_fees_and_counts_payments_since():
    rows = [
        row(1, "late_fee", 3, billed=10),                     # inside the bill: not charged again
        row(2, "invoice", 50, billed=10),
        row(3, "payment", -40, posted=date(2026, 2, 5)),       # since the bill
        row(4, "returned_payment", 40, posted=date(2026, 2, 8)),   # bounced: adds back
        row(5, "payment", -10, posted=date(2026, 2, 9)),
        row(6, "adjustment", 7, posted=date(2026, 2, 9)),      # new charge: not this bill's
        row(7, "adjustment", -2, posted=date(2026, 2, 9)),     # credit: counts
        row(8, "payment", -5, posted=date(2026, 3, 1)),        # after the run day
        row(9, "payment", -5, status="pending", posted=None),
    ]
    assert LF.unpaid_amount(rows, 2, "113.00", date(2026, 2, 20)) == D("98.00")   # 113-3-40+40-10-2
    assert LF.fee_for(D("110.00"), D("5")) == D("5.50")
    assert LF.fee_for(D("0.00"), D("5")) == D("0.00")
    assert LF.fee_for(D("-4.00"), D("5")) == D("0.00")
    assert LF.fee_for(D("100.00"), D("0")) == D("0.00")
    assert LF.due_date_for(date(2026, 1, 31), 16) == date(2026, 2, 16)


def test_waived_late_fee_does_not_lower_the_base():
    def base(*rows, due):
        return LF.unpaid_amount([row(2, "invoice", 50, billed=10), *rows], 2, due, date(2026, 2, 20))

    def waiver(id, amount, fee, billed=None, status="posted"):
        return {**row(id, "adjustment", amount, billed=billed, status=status), "corrects_entry_id": fee}

    fee = row(1, "late_fee", 3, billed=10)
    assert base(fee, due="53.00") == D("50.00")
    assert base(fee, waiver(3, -3, 1, billed=10), due="50.00") == D("50.00")      # both on the bill
    assert base(fee, waiver(3, -2, 1, billed=10), due="51.00") == D("50.00")      # part of it
    assert base(fee, waiver(3, -3, 1), due="53.00") == D("50.00")                 # waived since the bill
    assert base(row(1, "late_fee", 3), waiver(3, -3, 1), due="50.00") == D("50.00")
    assert base(fee, waiver(3, -3, 1, status="pending"), due="53.00") == D("50.00")
    # a waiver that was itself corrected, and a credit that corrects something else
    assert base(fee, waiver(3, -3, 1, billed=10), waiver(4, 3, 3, billed=10), due="53.00") == D("50.00")
    assert base(fee, row(5, "adjustment", 9, billed=10), waiver(6, -9, 5), due="62.00") == D("50.00")


# ── database ─────────────────────────────────────────────────────────────────

@pytest.fixture
def db_session():
    from utils.database import get_engine_for_db, _DEFAULT_DB
    from sqlalchemy.ext.asyncio import AsyncSession

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
            for t in TABLES:
                await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
        eng = get_engine_for_db(TMP_DB)
        async with eng.begin() as c:
            # E1: no own terms -> 16 days / 5%. E2: 20 days / 3%. E3: no late fee.
            await c.execute(text(
                "INSERT INTO contract_renewal (premise_id, cust_id, status, contract_rate, "
                "contract_start_date, contract_end_date, due_days, late_fee_pct) VALUES "
                f"('{E1}', 'C1', 'active', '0.08', '2025-01-01', '12/31/2027', NULL, NULL), "
                f"('{E2}', 'C2', 'active', '0.08', '2025-01-01', '12/31/2027', 20, 3.00), "
                f"('{E3}', 'C3', 'active', '0.08', '2025-01-01', '12/31/2027', NULL, 0)"))
            await c.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES "
                f"('T', '{E1}', 'C1', 'active'), ('T', '{E2}', 'C2', 'active'), ('T', '{E3}', 'C3', 'active')"))
        return eng

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 077-081 applied): {e}")
    session = AsyncSession(eng, expire_on_commit=False)
    yield loop, session

    async def teardown():
        await session.close()
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
        await admin.dispose()
    loop.run_until_complete(teardown())
    loop.close()


def test_due_dates_and_daily_late_fees(db_session):
    loop, db = db_session
    n = {"inv": 0}

    async def bill(esi, acct, inv_day, due_day, charges, status="posted"):
        n["inv"] += 1
        await db.execute(text(
            "INSERT INTO invoices (id, invoice_number, billing_period_id, esi_id, account_number, "
            "invoice_date, due_date, total_amount, status) "
            "VALUES (:i, :no, :i, :e, :a, :d, :due, :t, 'draft')"),
            {"i": n["inv"], "no": f"INV{n['inv']}", "e": esi, "a": acct, "d": inv_day,
             "due": due_day, "t": charges})
        await L.post_invoice_to_ledger(db, n["inv"], "system")
        await db.execute(text("UPDATE invoices SET status=:s WHERE id=:i"), {"s": status, "i": n["inv"]})
        await db.commit()
        return n["inv"]

    async def pay(esi, acct, amount, day, t="payment"):
        await L.insert_entry(db, esi_id=esi, account_number=acct, entry_type=t, amount=amount,
                             entry_date=day, posted_date=day, status="posted", entered_by="t")
        await db.commit()

    async def amount_due(inv):
        return (await db.execute(text("SELECT amount_due FROM invoices WHERE id=:i"),
                                 {"i": inv})).scalar()

    async def flow():
        # terms: company default, contract's own, and no late fee
        t1, t2, t3 = [await LF.contract_terms(db, e, date(2026, 1, 31)) for e in (E1, E2, E3)]
        assert (t1["due_days"], t1["late_fee_pct"], t1["from_contract"]) == (16, D("5"), False)
        assert (t2["due_days"], t2["late_fee_pct"], t2["from_contract"]) == (20, D("3.00"), True)
        assert t3["late_fee_pct"] == D("0.00")
        none = await LF.contract_terms(db, "99999999999999999", date(2026, 1, 31))
        assert (none["contract_serial"], none["due_days"]) == (None, 16)

        # E1 bill 1: $100, due 2/16; $40 paid before the due date
        b1 = await bill(E1, "A1", date(2026, 1, 31), date(2026, 2, 16), "100.00")
        await pay(E1, "A1", "-40.00", date(2026, 2, 10))
        r = await LF.run_late_fees(db, date(2026, 2, 16))           # on the due date: not yet
        assert r["checked"] == 0
        r = await LF.run_late_fees(db, date(2026, 2, 17), dry_run=True)
        assert (r["charged"], r["fees"][0]["fee"]) == (1, "3.00")
        assert (await db.execute(text("SELECT COUNT(*) FROM account_ledger WHERE entry_type='late_fee'"))).scalar() == 0
        r = await LF.run_late_fees(db, date(2026, 2, 17))            # 5% of the $60 unpaid
        assert (r["charged"], r["charged_total"]) == (1, "3.00")
        assert r["fees"][0]["unpaid"] == "60.00"
        r = await LF.run_late_fees(db, date(2026, 2, 18))            # once per bill
        assert (r["checked"], r["charged"]) == (0, 0)

        # bill 2 picks the fee up; its own late fee leaves the $3 fee out
        b2 = await bill(E1, "A1", date(2026, 2, 28), date(2026, 3, 16), "50.00")
        assert await amount_due(b2) == D("113.00")                   # 100-40 + 3 + 50
        r = await LF.run_late_fees(db, date(2026, 3, 17))
        assert r["fees"][0]["unpaid"] == "110.00" and r["fees"][0]["fee"] == "5.50"

        # E2: 3% contract. Paid in full, then the payment bounces after the due date
        b3 = await bill(E2, "A2", date(2026, 1, 31), date(2026, 2, 20), "200.00")
        await pay(E2, "A2", "-200.00", date(2026, 2, 15))
        r = await LF.run_late_fees(db, date(2026, 2, 21))
        assert (r["charged"], r["paid_or_no_fee"]) == (0, 1)
        await pay(E2, "A2", "200.00", date(2026, 2, 23), t="returned_payment")
        r = await LF.run_late_fees(db, date(2026, 2, 24))
        assert r["fees"][0]["invoice_id"] == b3 and r["fees"][0]["fee"] == "6.00"

        # E3: late fee 0% on the contract -> never charged
        await bill(E3, "A3", date(2026, 1, 31), date(2026, 2, 16), "80.00")
        r = await LF.run_late_fees(db, date(2026, 2, 17))
        assert (r["charged"], r["paid_or_no_fee"]) == (0, 1)

        # a paid bill and a draft are not looked at
        await db.execute(text("UPDATE invoices SET status='paid' WHERE id=:i"), {"i": b2})
        await db.commit()
        assert (await LF.run_late_fees(db, date(2026, 4, 1)))["checked"] == 1   # only E3's, no fee

        # unposting a bill leaves late fees posted: its own ($5.50) and the
        # one it carried ($3.00, back to waiting for the next bill)
        await db.execute(text("UPDATE invoices SET status='posted' WHERE id=:i"), {"i": b2})
        await db.commit()
        await L.unpost_invoice_from_ledger(db, b2)
        await db.commit()
        fees = (await db.execute(text(
            "SELECT late_fee_invoice_id i, amount a, status s, billed_invoice_id b "
            "FROM account_ledger WHERE entry_type='late_fee' AND esi_id=:e ORDER BY id"),
            {"e": E1})).mappings().fetchall()
        assert [(f["i"], f["a"], f["s"], f["b"]) for f in fees] == \
            [(b1, D("3.00"), "posted", None), (b2, D("5.50"), "posted", None)]
        r = await LF.run_late_fees(db, date(2026, 4, 2))      # not charged twice
        assert all(f["invoice_id"] not in (b1, b2) for f in r["fees"])

        # a newer bill out: the older one is not charged on its own
        await db.execute(text("DELETE FROM account_ledger WHERE esi_id=:e"), {"e": E1})
        await db.execute(text("DELETE FROM invoices WHERE esi_id=:e"), {"e": E1})
        await db.commit()
        await bill(E1, "A1", date(2026, 5, 31), date(2026, 6, 16), "70.00")
        await bill(E1, "A1", date(2026, 6, 30), date(2026, 7, 16), "30.00")
        r = await LF.run_late_fees(db, date(2026, 7, 17))
        e1 = [f for f in r["fees"] if f["invoice_id"] > b3]
        assert r["newer_bill_out"] == 1 and len(e1) == 1 and e1[0]["unpaid"] == "100.00"

        # a generated bill gets its due date from the contract (E2: 20 days)
        await db.execute(text(
            "INSERT INTO billing_periods (id, esi_id, service_start, service_end, billing_days, "
            "usage_kwh, contract_rate, meter_fee, energy_charge, status) VALUES "
            f"(500, '{E2}', '2026-07-01', '2026-08-01', 31, 1000, 0.08, 0, 80.00, 'approved')"))
        await db.commit()
        g = await IE.generate_invoice(500, db)
        assert g["status"] == "ok", g
        assert (g["due_days"], g["due_date"]) == (20, LF.due_date_for(date.today(), 20).isoformat())
        due = (await db.execute(text("SELECT due_date FROM invoices WHERE id=:i"),
                                {"i": g["invoice_id"]})).scalar()
        assert due == LF.due_date_for(date.today(), 20)

    loop.run_until_complete(flow())
