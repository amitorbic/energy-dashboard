"""Billing Review → Ready to generate → Generate: each period is approved (same
checks as approving one) and its bill is made; one that can't go is skipped
with a reason and the rest still go.

Uses a throwaway database (bulk_generate_test_tmp); the dev database is not
touched. Making the bill itself (generate_invoice) has its own tests, so here
it is replaced by a stand-in that marks the period invoiced.
"""
import asyncio

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from controllers import invoice_engine
from routers import billing_engine as R

TMP_DB = "bulk_generate_test_tmp"


@pytest.mark.parametrize("body", [{}, {"billing_period_ids": []}, {"billing_period_ids": 5},
                                  {"billing_period_ids": ["x"]}, {"billing_period_ids": [None]}])
def test_bad_input(body):
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.bulk_generate_periods(body, None))
    assert e.value.status_code == 422


def test_bulk_generate(monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    made = []

    async def fake_generate(bp_id, db):
        status = (await db.execute(text("SELECT status FROM billing_periods WHERE id = :i"), {"i": bp_id})).scalar()
        if status != "approved":
            return {"status": "error", "reason": f"billing_period {bp_id} is '{status}'"}
        if bp_id == 9:
            return {"status": "error", "reason": "Invoice already exists for billing_period 9"}
        await db.execute(text("UPDATE billing_periods SET status = 'invoiced' WHERE id = :i"), {"i": bp_id})
        await db.commit()
        made.append(bp_id)
        return {"status": "ok", "invoice_id": 100 + bp_id, "invoice_number": f"INV{bp_id}"}

    monkeypatch.setattr(invoice_engine, "generate_invoice", fake_generate)

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in ("billing_periods", "edi_867_usage", "edi_files", "edi_810_line_items",
                              "enrollment_masterroll", "invoices"):
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                rows = [(1, "draft", None), (2, "reviewed", '["multi_contract_period"]'), (3, "approved", None),
                        (4, "invoiced", None), (5, "draft", '["expired_contract"]'),
                        (6, "reviewed", '["contract_coverage_gap"]'), (7, "cancelled", None),
                        (8, "draft", None), (9, "draft", None), (10, "draft", None)]
                for i, s, f in rows:
                    await db.execute(text(
                        "INSERT INTO billing_periods (id, esi_id, service_start, service_end, status, flags, has_810)"
                        " VALUES (:i, :e, '2026-01-01', '2026-01-31', :s, :f, 1)"),
                        {"i": i, "e": f"1044372000000{i:04d}", "s": s, "f": f})
                await db.execute(text("UPDATE billing_periods SET has_810 = 0 WHERE id = 10"))
                await db.commit()

                out = await R.bulk_generate_periods({"billing_period_ids": [1, 2, 3, 4, 5, 6, 7, 9, 10, 99, 1]}, db)
                assert [r["id"] for r in out["results"]] == [1, 2, 3, 4, 5, 6, 7, 9, 10, 99]
                assert (out["succeeded"], out["skipped"]) == (3, 7)
                ok = {r["id"]: r["invoice_number"] for r in out["results"] if r["success"]}
                assert ok == {1: "INV1", 2: "INV2", 3: "INV3"}
                why = {r["id"]: r["reason"] for r in out["results"] if not r["success"]}
                assert why[4] == "Already invoiced" and why[7] == "Already cancelled"
                assert "expired contract" in why[5] and "contract coverage gap" in why[6]
                assert why[10].startswith("Waiting for the 810")
                assert why[9].startswith("Approved, but the bill wasn't made")
                assert "not found" in why[99]
            assert made == [1, 2, 3]
            # a new connection sees what was committed: period 9 stays approved
            # (its bill can be made again), the skipped ones are untouched
            async with eng.connect() as c:
                got = dict((await c.execute(text("SELECT id, status FROM billing_periods"))).fetchall())
            assert got == {1: "invoiced", 2: "invoiced", 3: "invoiced", 4: "invoiced", 5: "draft",
                           6: "reviewed", 7: "cancelled", 8: "draft", 9: "approved", 10: "draft"}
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


def test_ready_to_generate_and_unknown_lists():
    """Ready to generate: periods not billed yet whose 867 was received in the
    date range (default the last 12 months), each with its before-billing
    exceptions; the filter picks rows, counts cover the range. Unknown: 810s
    with no 867, and active ESI IDs with no 867 for N days."""
    from datetime import date, timedelta
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    today = date.today()
    recent, old = today - timedelta(days=10), today - timedelta(days=400)

    async def go():
        admin = get_engine_for_db(_DEFAULT_DB)
        eng = None
        try:
            try:
                async with admin.begin() as c:
                    await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
                    await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
                    for t in ("billing_periods", "edi_867_usage", "edi_files", "edi_810_line_items",
                              "enrollment_masterroll", "invoices"):
                        await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
            except Exception as e:
                return f"local database not ready: {e}"
            eng = get_engine_for_db(TMP_DB)
            async with AsyncSession(eng, expire_on_commit=False) as db:
                await db.execute(text("SET SESSION sql_mode=''"))
                q = lambda sql, **p: db.execute(text(sql), p)
                await q("INSERT INTO edi_files (id, interchange_control, edi_type, file_date, status)"
                        " VALUES (1, 'X1', '867', :d, 'ok'), (2, 'X2', '867', :o, 'ok'), (3, 'X3', '810', :d, 'ok')", d=recent, o=old)
                # ESI A: billed before for C1 (period 1 invoiced), now period 2 (ORIGINAL)
                #        and period 3 (later, 810 waiting); period 2 is prior to 3
                # ESI B: home going final, period 4 ORIGINAL_FINAL usage, never billed
                # ESI C: period 5 received over a year ago (outside the default range)
                # ESI D: period 6 with a coverage gap
                usage = [(1, "A", "ORIGINAL", 1), (2, "A", "ORIGINAL", 1), (3, "A", "ORIGINAL", 1),
                         (4, "B", "ORIGINAL_FINAL", 1), (5, "C", "ORIGINAL", 2), (6, "D", "ORIGINAL", 1)]
                for i, e, pur, f in usage:
                    await q("INSERT INTO edi_867_usage (id, edi_file_id, esi_id, purpose, status, document_tracking_number,"
                            " service_start, service_end) VALUES (:i, :f, :e, :p, 'matched', CONCAT('U', :i),"
                            " DATE_ADD('2026-01-01', INTERVAL :i MONTH), DATE_ADD('2026-01-20', INTERVAL :i MONTH))", i=i, f=f, e=e, p=pur)
                periods = [(1, "A", "2026-01-01", "invoiced", 1, None), (2, "A", "2026-02-01", "draft", 1, None),
                           (3, "A", "2026-03-01", "draft", 0, None), (4, "B", "2026-02-01", "reviewed", 1, None),
                           (5, "C", "2026-02-01", "draft", 1, None),
                           (6, "D", "2026-02-01", "draft", 1, '["contract_coverage_gap"]')]
                for i, e, st, s, h, fl in periods:
                    await q("INSERT INTO billing_periods (id, esi_id, edi_867_id, service_start, service_end,"
                            " status, has_810, flags) VALUES (:i, :e, :i, :st, DATE_ADD(:st, INTERVAL 27 DAY),"
                            " :s, :h, :fl)", i=i, e=e, st=st, s=s, h=h, fl=fl)
                await q("INSERT INTO enrollment_masterroll (esi_id, customer_id, status) VALUES"
                        " ('A', 'C1', 'active'), ('B', 'C2', 'going_final'), ('D', 'C4', 'active'),"
                        " ('E', 'C5', 'active'), ('F', 'C6', 'closed')")
                await q("INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, status)"
                        " VALUES ('B1', 1, 'A', 'C1', 'posted'), ('B9', 99, 'D', 'OLDCUST', 'posted')")
                await q("INSERT INTO edi_810_line_items (edi_file_id, esi_id, document_tracking_number,"
                        " charge_amount, status) VALUES (3, 'G', 'T1', 10, 'mapped'), (3, 'G', 'T1', 5, 'mapped'),"
                        " (3, 'A', 'T2', 7, 'mapped')")
                await q("UPDATE edi_810_line_items SET billing_period_id = 2 WHERE document_tracking_number = 'T2'")
                await db.commit()

                out = await R.review_ready_to_generate(None, None, None, 2000, db)
                exc = {r["id"]: r["exceptions"] for r in out["rows"]}
                assert sorted(exc) == [2, 3, 4, 6] and out["all"] == 4
                assert exc[2] == []                                     # billed before for C1, its 810 is in
                assert exc[3] == ["waiting_for_810", "prior_usage_not_billed"]
                assert exc[4] == ["first_bill", "final_bill"]
                assert exc[6] == ["contract_coverage_gap", "first_bill"]  # earlier bill was another customer
                assert out["counts"] == {"none": 1, "waiting_for_810": 1, "prior_usage_not_billed": 1,
                                         "first_bill": 2, "final_bill": 1, "contract_coverage_gap": 1}
                assert "waiting_for_810" in out["cant_generate"]

                f = await R.review_ready_to_generate(None, None, "first_bill", 1, db)
                assert f["total"] == 2 and len(f["rows"]) == 1 and f["counts"] == out["counts"]
                assert [r["id"] for r in (await R.review_ready_to_generate(None, None, "none", 50, db))["rows"]] == [2]
                wide = await R.review_ready_to_generate(old.isoformat(), None, None, 50, db)
                assert sorted(r["id"] for r in wide["rows"]) == [2, 3, 4, 5, 6]
                with pytest.raises(HTTPException):
                    await R.review_ready_to_generate("2026-02-30", None, None, 50, db)
                with pytest.raises(HTTPException):
                    await R.review_ready_to_generate(today.isoformat(), old.isoformat(), None, 50, db)

                u = await R.review_810_without_867(None, None, 500, db)
                assert u["total"] == 1 and u["rows"][0]["esi_id"] == "G" and float(u["rows"][0]["charge_total"]) == 15

                n = await R.review_no_transactions(30, 500, db)
                assert [(r["esi_id"], r["last_867"]) for r in n["rows"]] == [("E", None)]
                n = await R.review_no_transactions(5, 500, db)
                assert [r["esi_id"] for r in n["rows"]] == ["E", "A", "B", "D"]
                assert n["rows"][1]["days_since"] == 10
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
