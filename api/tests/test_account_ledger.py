"""Account ledger (billing engine step 1).

Pure balance math runs without a database. The database tests build a
throwaway database (ledger_test_tmp) holding only the tables the ledger
touches, and drop it afterwards; the dev database is not touched.
"""
import asyncio
import pathlib
from datetime import date, datetime
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from controllers import account_ledger as L

ESI = "10443720000000001"
ESI2 = "10443720000000002"


def row(id, t, amount, status="posted", posted=date(2026, 1, 10), billed=None, tax=0):
    return {"id": id, "entry_type": t, "amount": D(str(amount)), "tax_amount": D(str(tax)),
            "status": status, "posted_date": posted, "billed_invoice_id": billed}


# ── pure math ────────────────────────────────────────────────────────────────

def test_due_rule_and_what_a_bill_picks_up():
    rows = [
        row(1, "opening_balance", 100, posted=date(2025, 12, 31)),
        row(2, "payment", -60),
        row(3, "adjustment", 5, tax=0.4),
        row(4, "returned_payment", 60),
        row(5, "adjustment", 9, status="pending"),            # not posted: ignored
        row(6, "payment", -20, posted=date(2026, 2, 5)),       # after bill date: next bill
        row(7, "adjustment", 3, status="void"),
    ]
    f = L.bill_figures(rows, date(2026, 1, 31), "80.00")
    assert f["previous_balance"] == D("100.00")
    assert f["payments_total"] == D("60.00")
    assert f["adjustments_total"] == D("65.40")
    assert f["amount_due"] == D("100.00") + D("80.00") + D("65.40") - D("60.00")
    assert sorted(f["picked_ids"]) == [2, 3, 4]


def test_balance_carries_from_bill_to_bill():
    """Next bill's previous balance = last bill's amount due, as on every iSigma pair."""
    rows = [row(1, "opening_balance", 50)]
    dues = []
    charges = [D("120.00"), D("95.50"), D("101.25")]
    pays = [D("-50.00"), D("-120.00"), D("0")]
    next_id = 2
    for n, (chg, pay) in enumerate(zip(charges, pays), start=1):
        bill_day = date(2026, n, 28)
        if pay:
            rows.append(row(next_id, "payment", pay, posted=date(2026, n, 15))); next_id += 1
        f = L.bill_figures(rows, bill_day, chg)
        if dues:
            assert f["previous_balance"] == dues[-1]
        dues.append(f["amount_due"])
        for r in rows:
            if r["id"] in f["picked_ids"]:
                r["billed_invoice_id"] = 1000 + n
        rows.append(row(next_id, "invoice", chg, posted=bill_day, billed=1000 + n)); next_id += 1
        assert L.balance(rows) == f["amount_due"]
    assert dues == [D("120.00"), D("95.50"), D("196.75")]


def test_money_rounds_half_up():
    assert L.money("1.005") == D("1.01")
    assert L.money(None) == D("0.00")


# ── database ─────────────────────────────────────────────────────────────────

TMP_DB = "ledger_test_tmp"
MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "migrations" / "077_create_account_ledger.sql"

SCHEMA = [
    """CREATE TABLE enrollment_masterroll (id INT AUTO_INCREMENT PRIMARY KEY, batch_no VARCHAR(50),
         esi_id VARCHAR(50), customer_id VARCHAR(10), status VARCHAR(20),
         updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    """CREATE TABLE contract_renewal (id INT AUTO_INCREMENT PRIMARY KEY,
         premise_id VARCHAR(50), cust_id VARCHAR(50), contract_start_date DATE)""",
    """CREATE TABLE payments (id INT AUTO_INCREMENT PRIMARY KEY, esiid VARCHAR(30),
         account_number VARCHAR(100), payment_date DATE, received_date DATE, amount DOUBLE,
         method VARCHAR(20), reference_number VARCHAR(100), source VARCHAR(20),
         entered_by VARCHAR(100), status VARCHAR(20), is_bounced TINYINT DEFAULT 0,
         bounced_at DATETIME NULL, bounce_reason VARCHAR(255))""",
    """CREATE TABLE invoices (id INT AUTO_INCREMENT PRIMARY KEY, invoice_number VARCHAR(20),
         esi_id VARCHAR(30), account_number VARCHAR(100), invoice_date DATE,
         total_amount DECIMAL(12,2), tax_total DECIMAL(12,2) DEFAULT 0,
         previous_balance DECIMAL(12,2) DEFAULT 0, payments_total DECIMAL(12,2) DEFAULT 0,
         adjustments_total DECIMAL(12,2) DEFAULT 0, amount_due DECIMAL(12,2) DEFAULT 0)""",
]


def _ledger_ddl() -> str:
    sql = MIGRATION.read_text(encoding="utf-8")
    start = sql.index("CREATE TABLE IF NOT EXISTS account_ledger")
    return sql[start:sql.index(";", start)]


# 081 adds the late fee type and link to account_ledger.
LATE_FEE_DDL = (
    "ALTER TABLE account_ledger MODIFY COLUMN entry_type ENUM('opening_balance','invoice',"
    "'payment','returned_payment','adjustment','transfer','rebill','late_fee') NOT NULL, "
    "ADD COLUMN late_fee_invoice_id INT NULL DEFAULT NULL AFTER invoice_id, "
    "ADD UNIQUE KEY uq_late_fee_invoice (late_fee_invoice_id)")


@pytest.fixture(scope="module")
def db_session():
    from utils.database import get_engine_for_db, _DEFAULT_DB
    from sqlalchemy.ext.asyncio import AsyncSession

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
        eng = get_engine_for_db(TMP_DB)
        async with eng.begin() as c:
            for s in SCHEMA + [_ledger_ddl(), LATE_FEE_DDL]:
                await c.execute(text(s))
            await c.execute(text(
                "INSERT INTO contract_renewal (premise_id, cust_id, contract_start_date) VALUES "
                f"('{ESI}', 'C100', '2025-01-01'), ('{ESI2}', 'C200', '2025-01-01')"))
            await c.execute(text(
                "INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES "
                f"('T', '{ESI}', 'C100', 'active'), ('T', '{ESI2}', 'C200', 'active')"))
        return eng

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:  # no local MySQL
        loop.close()
        pytest.skip(f"local database not reachable: {e}")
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


def run(db_session, coro_fn):
    loop, s = db_session
    return loop.run_until_complete(coro_fn(s))


def test_db_full_flow(db_session):
    async def flow(s):
        # opening balance: dry run writes nothing, then commit, then duplicate refused
        ob = [{"esi_id": ESI, "amount": "250.00", "as_of_date": "2025-12-31"}]
        r = await L.import_opening_balances(s, ob, "tester", dry_run=True)
        assert r["valid"] == 1 and not r["written"]
        r = await L.import_opening_balances(s, ob, "tester", dry_run=False)
        assert r["written"]
        await s.commit()
        r = await L.import_opening_balances(s, ob, "tester", dry_run=True)
        assert r["errors"][0]["reason"] == "Account already has an opening balance"

        # payments: one posted, one bounced, one reversed (left out)
        await s.execute(text("""INSERT INTO payments
            (esiid, account_number, payment_date, received_date, amount, method, source,
             entered_by, status, is_bounced, bounced_at) VALUES
            (:e, '', '2026-01-05', '2026-01-06', 100, 'ACH', 'PAYMENT_SHEET', 'sheet', 'POSTED', 0, NULL),
            (:e, '', '2026-01-07', '2026-01-08', 40, 'CHECK', 'MANUAL', 'clerk', 'BOUNCED', 1, '2026-01-12 10:00:00'),
            (:e, '', '2026-01-09', '2026-01-09', 15, 'CARD', 'MANUAL', 'clerk', 'REVERSED', 0, NULL)"""),
            {"e": ESI})
        r = await L.sync_payments(s, ESI)
        assert (r["payments_added"], r["returned_added"], r["left_out"]) == (2, 1, 1)
        r = await L.sync_payments(s, ESI)
        assert (r["payments_added"], r["returned_added"]) == (0, 0)

        # adjustment pending -> edited -> posted; posted can't be edited
        a = await L.add_adjustment(s, esi_id=ESI, account_number=None, amount=12.5,
                                   tax_amount=1.0, entry_date=date(2026, 1, 15),
                                   entered_by="clerk", reference="Late Payment Charges")
        await L.edit_pending(s, a["id"], {"amount": "12.00"}, "boss")
        await L.post_entry(s, a["id"], "boss", date(2026, 1, 16))
        with pytest.raises(L.LedgerError):
            await L.edit_pending(s, a["id"], {"amount": "1"}, "boss")
        e = await L.get_entry(s, a["id"])
        assert e["account_number"] == "C100" and e["modified_by"] == "boss"
        assert e["entry_no"].startswith("AJ260115")

        # a pending one that is voided never counts
        v = await L.add_adjustment(s, esi_id=ESI, account_number=None, amount=99,
                                   entry_date=date(2026, 1, 15), entered_by="clerk",
                                   reference="Service Fee")
        await L.void_entry(s, v["id"], "boss")
        await s.commit()

        # first invoice: 250 prev, pay 140, adj 40 returned + 13 adjustment, current 80
        await s.execute(text("""INSERT INTO invoices (id, invoice_number, esi_id, account_number,
            invoice_date, total_amount) VALUES (1, 'INV-1', :e, 'C100', '2026-01-31', 80)"""),
            {"e": ESI})
        f = await L.post_invoice_to_ledger(s, 1, "system")
        assert f["previous_balance"] == "250.00"
        assert f["payments_total"] == "140.00"
        assert f["adjustments_total"] == "53.00"
        assert f["amount_due"] == "243.00"
        with pytest.raises(L.LedgerError):
            await L.post_invoice_to_ledger(s, 1, "system")
        await s.commit()

        # second invoice carries the first one's amount due
        await s.execute(text("""INSERT INTO invoices (id, invoice_number, esi_id, account_number,
            invoice_date, total_amount) VALUES (2, 'INV-2', :e, 'C100', '2026-02-28', 70)"""),
            {"e": ESI})
        f2 = await L.post_invoice_to_ledger(s, 2, "system")
        assert f2["previous_balance"] == "243.00"
        assert f2["amount_due"] == "313.00"
        rows = await L.account_rows(s, ESI, "C100")
        assert L.balance(rows) == D("313.00")
        r = await s.execute(text("SELECT amount_due FROM invoices WHERE id = 2"))
        assert r.scalar() == D("313.00")

        # transfer: zero-sum, posted together
        t = await L.add_transfer(s, from_esi=ESI, from_account=None, to_esi=ESI2,
                                 to_account=None, amount=30, entry_date=date(2026, 3, 1),
                                 entered_by="clerk")
        await L.post_entry(s, t["to_id"], "boss", date(2026, 3, 1))
        a1 = await L.account_rows(s, ESI, "C100")
        a2 = await L.account_rows(s, ESI2, "C200")
        assert L.balance(a1) == D("283.00") and L.balance(a2) == D("30.00")

        # correction of a posted adjustment: new opposite row, original untouched, only once
        c = await L.correct_entry(s, a["id"], "boss", post_now=True)
        corr = await L.get_entry(s, c["id"])
        assert corr["amount"] == D("-12.00") and corr["tax_amount"] == D("-1.00")
        assert corr["corrects_entry_id"] == a["id"]
        assert (await L.get_entry(s, a["id"]))["amount"] == D("12.00")
        with pytest.raises(L.LedgerError):
            await L.correct_entry(s, a["id"], "boss")
        await s.commit()

    run(db_session, flow)
