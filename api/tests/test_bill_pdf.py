"""Bill PDF (engine step 4). Pure: builds the data dict by hand, renders it,
and reads the text back out of the PDF. No database."""
import io
from datetime import date
from decimal import Decimal as D

import pdfplumber

from controllers import bill_pdf as B

OLD_NAME = "Ameri" + "Power"   # the old company name must never appear on a bill (spelled in parts on purpose)


def _data(draft=False, notice=""):
    return {
        "invoice": {"invoice_number": "B2612220001", "account_number": "1000000001",
                    "esi_id": "10443720000000011", "invoice_date": "2026-12-22",
                    "due_date": "2027-01-07", "status": "draft" if draft else "posted"},
        "draft": draft,
        "period": {"service_start": date(2026, 11, 1), "service_end": date(2026, 11, 30),
                   "billing_days": 29, "usage_kwh": D("1000"), "kw_demand": None,
                   "contract_rate": D("0.08000"), "energy_charge": D("80.00"), "meter_fee": D("5.00"),
                   "meter_number": "M1", "meter_type": "KH", "tdsp_name": "TEXAS-NEW MEXICO POWER CO", "is_estimated": 0,
                   "tdsp_bill_name": "TNMP", "outage_phone": "1-888-866-7456"},
        "charges": [
            {"charge_source": "tdsp", "charge_category": "distribution", "charge_code": "D", "description": "",
             "amount": D("20.00"), "is_taxable": 1},
            {"charge_source": "tdsp", "charge_category": "surcharge", "charge_code": "S", "description": "",
             "amount": D("1.50"), "is_taxable": 0},
            {"charge_source": "supplier", "charge_category": "addon", "charge_code": "TCRF",
             "description": "TCRF", "amount": D("2.00"), "is_taxable": 1},
            {"charge_source": "tax", "charge_category": "tax", "charge_code": "STATE_TAX",
             "description": "", "amount": D("6.88"), "is_taxable": 0},
        ],
        "contract": {"company_name": "Test Customer LLC", "billing_address": "1 Main St",
                     "billing_city": "Dallas", "billing_state": "TX", "billing_zip": "75001",
                     "premise_address": "2 Side St", "premise_city": "Dallas", "premise_state": "TX",
                     "premise_zip": "75002", "contract_start_date": date(2026, 1, 1),
                     "contract_end_date": date(2027, 12, 31)},
        "balance": {"previous_balance": D("100.00"), "payments_total": D("100.00"),
                    "adjustments_total": D("3.00"), "current_charges": D("115.38"),
                    "amount_due": D("118.38")},
        "lines": [{"posted_date": date(2026, 12, 5), "entry_type": "payment", "description": None,
                   "amount": D("-100.00")},
                  {"posted_date": date(2026, 12, 10), "entry_type": "late_fee", "description": None,
                   "amount": D("3.00")}],
        "late_fee_pct": D("5"),
        "amount_after_due": D("124.13"),
        "usage_history": [{"service_end": date(2026, 10, 31), "usage_kwh": D("900")},
                          {"service_end": date(2026, 11, 30), "usage_kwh": D("1000")}],
        "company": {"brand": "ORBIC", "legal_name": "ORBIC Energy LLC", "address": "PO Box 1, Austin TX",
                    "phone": "555-0100", "website": "www.example.com", "puc_license": "99999",
                    "disconnect_notice": B.DEFAULT_DISCONNECT_NOTICE, "complaint_notice": B.DEFAULT_COMPLAINT_NOTICE,
                    "donation_note": "", "bill_notice": notice},
    }


def _pages(pdf: bytes) -> int:
    with pdfplumber.open(io.BytesIO(pdf)) as p:
        return len(p.pages)


def _text(pdf: bytes) -> str:
    with pdfplumber.open(io.BytesIO(pdf)) as p:
        return "\n".join(pg.extract_text() or "" for pg in p.pages)


def test_charge_sections():
    s = B.charge_sections(_data())
    assert s["electric"][0] == ("Energy charge 1,000 kWh @ $0.08000 per kWh", D("80.00"))
    assert ("Monthly charge", D("5.00")) in s["electric"]
    assert ("TCRF", D("2.00")) in s["electric"]
    assert s["tdsp"] == [("TDSP pass-through charges - taxable", D("20.00")),
                         ("TDSP pass-through charges - non-taxable", D("1.50"))]
    assert s["taxes"] == [("State Sales Tax", D("6.88"))]


def test_render_posted_bill():
    t = _text(B.render_bill(_data(notice="If you believe this bill is wrong, call us.")))
    for want in ["ORBIC", "PUC License # 99999", "Bill #: B2612220001", "Acct #: 1000000001",
                 "Test Customer LLC", "1 Main St", "2 Side St", "Bill Period 11/01/26 thru 11/30/26",
                 "$115.38", "$118.38", "01/07/27", "-$97.00",
                 "Energy charge 1,000 kWh @ $0.08000 per kWh", "TDSP pass-through charges - taxable",
                 "State Sales Tax", "$6.88", "Payment on 12/05/26", "-$100.00", "Late fee on 12/10/26",
                 "Total Amount Due", "Amount Due After 01/07/27: $124.13", "Make check payable to: ORBIC Energy LLC",
                 "For Outages / Emergencies Call: TNMP 1-888-866-7456", "may result in disconnection",
                 "Public Utility Commission", "(888)782-8477", "Manage your account at www.example.com",
                 "If you believe this bill is wrong", "11.538"]:
        assert want in t, want
    assert "DRAFT" not in t
    assert OLD_NAME not in t
    d = _data(notice="If you believe this bill is wrong, call us.")
    d["usage_history"] = [{"service_end": date(2025, m, 28), "usage_kwh": D("900")} for m in range(1, 13)] \
        + d["usage_history"]                                     # a full 13 months still fits one page
    assert _pages(B.render_bill(d)) == 1


def test_notice_lines():
    d = _data()
    assert B.notice_lines(d)[0] == "For Outages / Emergencies Call: TNMP 1-888-866-7456"
    d["period"].update(tdsp_bill_name=None, outage_phone=None)       # utility not in tdsp_contacts
    d["company"].update(website="", complaint_notice="")
    lines = B.notice_lines(d)
    assert lines[0] == "For Outages / Emergencies Call: TEXAS-NEW MEXICO POWER CO"
    assert not any("Manage your account" in x or "Commission" in x for x in lines)


def test_render_draft_and_blank_notice():
    d = _data(draft=True)
    d["amount_after_due"] = d["balance"]["amount_due"]       # 0% late fee: no "after" line
    t = _text(B.render_bill(d))
    assert "DRAFT" in t
    assert "Amount Due After" not in t
    assert "If you believe this bill is wrong" not in t


# ── database: the data side, in a throwaway database ─────────────────────────

import asyncio
import pytest
from sqlalchemy import text
from controllers import account_ledger as L
from controllers import invoice_engine as IE
from controllers import late_fee as LF
from controllers import bill_exceptions as BX
from routers import invoice_engine as IR
from fastapi import HTTPException

TMP_DB = "billpdf_test_tmp"
TABLES = ["enrollment_masterroll", "invoices", "account_ledger", "contract_renewal", "billing_periods",
          "billing_period_charges", "payments", "user_log", "invoice_sequence_tracker",
          "gros_tax_rates", "puca_tax_rates", "tax_jurisdiction_rates", "edi_867_usage", "tdsp_contacts"]
ESI = "10443720000000021"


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
        return get_engine_for_db(TMP_DB)

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready: {e}")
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


def test_bill_data_draft_then_posted(db_session):
    loop, db = db_session
    today = date.today()

    async def flow():
        await db.execute(text(
            "INSERT INTO contract_renewal (premise_id, cust_id, status, company_name, contract_rate, "
            "contract_start_date, contract_end_date, due_days, late_fee_pct) VALUES "
            f"('{ESI}', 'C9', 'active', 'Test Customer LLC', '0.08', '2025-01-01', '2027-12-31', NULL, NULL)"))
        await db.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES " f"('T', '{ESI}', 'C9', 'active')"))
        await db.execute(text(
            "INSERT INTO billing_periods (id, esi_id, service_start, service_end, billing_days, "
            "usage_kwh, contract_rate, meter_fee, energy_charge, status) VALUES "
            f"(400, '{ESI}', '2026-06-01', '2026-06-30', 29, 900, 0.08, 0, 72.00, 'invoiced'), "
            f"(500, '{ESI}', '2026-07-01', '2026-08-01', 31, 1000, 0.08, 0, 80.00, 'approved')"))
        await L.insert_entry(db, esi_id=ESI, account_number="C9", entry_type="opening_balance",
                             amount="50.00", entry_date=date(2026, 7, 1), posted_date=date(2026, 7, 1),
                             status="posted", entered_by="t")
        await L.insert_entry(db, esi_id=ESI, account_number="C9", entry_type="payment",
                             amount="-50.00", entry_date=date(2026, 7, 20), posted_date=date(2026, 7, 20),
                             status="posted", entered_by="t")
        await db.commit()
        g = await IE.generate_invoice(500, db)
        assert g["status"] == "ok", g
        inv_id = g["invoice_id"]
        await db.commit()

        d = await B.bill_data(db, inv_id)
        assert d["draft"] is True
        b = d["balance"]
        assert (b["previous_balance"], b["payments_total"], b["current_charges"]) == \
            (D("50.00"), D("50.00"), D("80.00"))
        assert b["amount_due"] == D("80.00")
        assert [(x["entry_type"], x["amount"]) for x in d["lines"]] == [("payment", D("-50.00"))]
        assert d["amount_after_due"] == D("84.00")                    # company default 5%
        assert d["contract"]["company_name"] == "Test Customer LLC"
        assert [h["usage_kwh"] for h in d["usage_history"]] == [D("900.0000"), D("1000.0000")]
        assert "DRAFT" in _text(B.render_bill(d))

        await L.post_invoice_to_ledger(db, inv_id, "t")
        await db.execute(text("UPDATE invoices SET status='posted' WHERE id=:i"), {"i": inv_id})
        await db.commit()
        d = await B.bill_data(db, inv_id)
        assert d["draft"] is False
        assert d["balance"]["amount_due"] == D("80.00")
        assert [(x["entry_type"], x["amount"]) for x in d["lines"]] == [("payment", D("-50.00"))]
        name, pdf = await B.bill_pdf(db, inv_id)
        t = _text(pdf)
        assert name.endswith(".pdf") and "DRAFT" not in t and "$80.00" in t

        await db.execute(text("UPDATE invoices SET status='void' WHERE id=:i"), {"i": inv_id})
        await db.commit()
        with pytest.raises(B.BillPdfError):
            await B.bill_data(db, inv_id)

    loop.run_until_complete(flow())


# ── master bill ───────────────────────────────────────────────────────────────

def _meter(esi, draft=False):
    d = _data(draft=draft)
    d["invoice"] = dict(d["invoice"], esi_id=esi)
    return d


def test_master_figures_and_pages():
    bills = [_meter("10443720000000011"), _meter("10443720000000012"), _meter("10443720000000013")]
    m = B.master_figures(bills, "MC1")
    assert m["bill_number"] == "B2612220001" and m["draft"] is False
    assert m["balance"]["current_charges"] == D("346.14")             # 3 x 115.38
    assert m["balance"]["amount_due"] == D("355.14")                  # 3 x 118.38
    assert m["amount_after_due"] == D("372.39")                       # 3 x 124.13
    r = m["rows"][0]
    assert (r["energy"], r["other"], r["passthru"], r["taxes"]) == (D("80.00"), D("7.00"), D("21.50"), D("6.88"))
    assert r["energy"] + r["other"] + r["passthru"] + r["taxes"] == r["current_charges"]
    assert m["row_total"]["amount_due"] == m["balance"]["amount_due"]
    assert [h["usage_kwh"] for h in m["usage_history"]] == [D("2700"), D("3000")]  # by month, all meters

    pdf = B.render_master_bill(m)
    with pdfplumber.open(io.BytesIO(pdf)) as p:
        pages = [pg.extract_text() or "" for pg in p.pages]
    assert len(pages) == 5            # summary, master meter, charge summary, 2 subs
    assert "Master Summary" in pages[0] and "Account Summary (3 Accounts)" in pages[0]
    assert "$355.14" in pages[0] and "$372.39" in pages[0] and "For Outages" in pages[0]
    assert "10443720000000011" in pages[1] and "Charge Summary" in pages[2]
    assert "Total - 3 accounts" in pages[2] and "10443720000000013" in pages[4]
    assert sum(t.count("Please return this portion") for t in pages) == 1
    assert all("Bill # B2612220001" in t for t in pages)
    assert not any("DRAFT" in t for t in pages)
    assert OLD_NAME not in "".join(pages)

    m = B.master_figures([_meter("10443720000000011"), _meter("10443720000000012", draft=True)], "MC1")
    assert m["draft"] is True                                          # one draft meter makes it a draft


def test_master_bill_data(db_session):
    loop, db = db_session
    meters = [("10443720000000031", "MC", "Master", None, 701),
              ("10443720000000032", "SC1", "Sub", "MC", 702),
              ("10443720000000033", "SC2", "Sub", "MC", 703)]

    async def flow():
        for esi, cid, typ, mst, bp in meters:
            await db.execute(text(
                "INSERT INTO contract_renewal (premise_id, cust_id, cust_type, master_customer_id, status, "
                "company_name, contract_rate, contract_start_date, contract_end_date) VALUES "
                "(:e, :c, :t, :m, 'active', 'Test Customer LLC', '0.08', '2025-01-01', '2027-12-31')"),
                {"e": esi, "c": cid, "t": typ, "m": mst})
            await db.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES (:b, :e, :c, 'active')"), {"b": "T", "e": esi, "c": cid})
            await db.execute(text(
                "INSERT INTO billing_periods (id, esi_id, service_start, service_end, billing_days, "
                "usage_kwh, contract_rate, meter_fee, energy_charge, status) VALUES "
                "(:id, :e, '2026-07-01', '2026-08-01', 31, 1000, 0.08, 0, 80.00, 'approved')"),
                {"id": bp, "e": esi})
        # master's contract says 20 days, subs' own say 10: subs must follow the master
        await db.execute(text("UPDATE contract_renewal SET due_days = 20 WHERE cust_id = 'MC'"))
        await db.execute(text("UPDATE contract_renewal SET due_days = 10 WHERE cust_id IN ('SC1','SC2')"))
        t = await LF.contract_terms(db, "10443720000000032", None)
        assert t["due_days"] == 20 and t["due_days_from_master"] == "MC"
        await db.execute(text("UPDATE contract_renewal SET master_customer_id = NULL WHERE cust_id = 'SC2'"))
        assert (await LF.contract_terms(db, "10443720000000033", None))["due_days"] == 10   # off the master
        # back on the master; SC2's own contract now agrees with the master (20)
        await db.execute(text("UPDATE contract_renewal SET master_customer_id = 'MC', due_days = 20 WHERE cust_id = 'SC2'"))
        await db.commit()
        ids = {}
        for esi, _, _, _, bp in meters[:2]:
            g = await IE.generate_invoice(bp, db)
            assert g["status"] == "ok", g
            ids[esi] = g["invoice_id"]
        await db.commit()
        master_id = ids[meters[0][0]]

        with pytest.raises(B.BillPdfError, match="10443720000000033"):     # one sub not billed yet
            await B.master_bill_data(db, master_id)
        with pytest.raises(B.BillPdfError, match="not a master"):
            await B.master_bill_data(db, ids[meters[1][0]])

        g = await IE.generate_invoice(703, db)
        assert g["status"] == "ok", g
        await db.commit()
        # SC1's own contract says 10, master says 20: held as an exception; SC2 and the master are not
        async def flags(bp):
            return (await db.execute(text("SELECT flags FROM billing_periods WHERE id = :i"), {"i": bp})).scalar()
        assert BX.open_exceptions(await flags(702)) == [BX.SUB_DUE_DAYS]
        assert BX.open_exceptions(await flags(701)) == [] and BX.open_exceptions(await flags(703)) == []
        sc1 = ids[meters[1][0]]
        with pytest.raises(HTTPException) as e:                          # can't post until decided
            await IR._post_one(db, sc1, "tester")
        assert e.value.status_code == 409 and BX.SUB_DUE_DAYS in e.value.detail
        with pytest.raises(BX.BillExceptionError):
            await BX.approve(db, sc1, "made_up_flag", {"user_id": 1, "username": "tester"})
        r = await BX.approve(db, sc1, BX.SUB_DUE_DAYS, {"user_id": 1, "username": "tester"}, "contract fixed next cycle")
        assert r["open_exceptions"] == []
        log = (await db.execute(text("SELECT COUNT(*) FROM user_log WHERE flag = 'bill_exception_approve' "
                                     "AND action LIKE '%contract fixed next cycle%'"))).scalar()
        assert log == 1
        await db.commit()
        due_sc1 = (await db.execute(text("SELECT due_date FROM invoices WHERE id = :i"), {"i": sc1})).scalar()
        due_mc = (await db.execute(text("SELECT due_date FROM invoices WHERE id = :i"), {"i": master_id})).scalar()
        assert due_sc1 == due_mc                                          # still billed on the master's due date
        assert (await IR._post_one(db, sc1, "tester"))["status"] == "posted"   # approved -> posts
        await db.rollback()

        await db.execute(text("UPDATE invoices SET due_date = '2030-01-01' WHERE billing_period_id = 703"))
        with pytest.raises(B.BillPdfError, match="not due on the master's due date"):
            await B.master_bill_data(db, master_id)
        await db.rollback()
        m = await B.master_bill_data(db, master_id)
        assert len({str(b["invoice"]["due_date"]) for b in m["bills"]}) == 1
        assert [r["esi_id"] for r in m["rows"]] == [x[0] for x in meters]
        assert m["balance"]["current_charges"] == D("240.00")
        assert m["draft"] is True
        name, pdf = await B.master_bill_pdf(db, master_id)
        assert name.startswith("MC_") and "_M_" in name and "Total - 3 accounts" in _text(pdf)

    loop.run_until_complete(flow())


def test_bill_file_name():
    assert B.bill_file_name("1102160026", "B2201180053", "2022-01-19", master=True) == "1102160026_B2201180053_M_20220119.pdf"
    assert B.bill_file_name("1102160026", "B2201180053", date(2022, 1, 19)) == "1102160026_B2201180053_20220119.pdf"
