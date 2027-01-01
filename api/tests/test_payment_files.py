"""Payment files: count and total before loading, unreadable shown as unreadable,
the same file once; old history of a new REP is kept apart from the ledger (user, 2026-12-27)."""
import os
import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi import HTTPException

import tests.test_payments_waiting as base
from tests.test_payments_waiting import one

USER = {"username": "ann"}
HEAD = "Adj Date,Posted On,Cust ID,Cust Name,Reference,Adj Amount,Adj. Comments,PayId,Adjustment Approval"


@pytest.fixture(autouse=True)
def tables(monkeypatch):
    monkeypatch.setattr(base, "TABLES", base.TABLES + ("loaded_files", "account_history", "column_mappings"))


def saved(content: str) -> dict:
    """The file as the upload step leaves it."""
    from routers.imports import TEMP_UPLOAD_DIR
    key = str(uuid.uuid4())
    with open(os.path.join(TEMP_UPLOAD_DIR, key + ".csv"), "w", encoding="utf8") as f:
        f.write(content)
    return {"file_key": key, "filename": "x.csv"}


def payments(content, **kw):
    return {**saved(content), "file_type": "PAYMENT_SHEET",
            "mapping": {"ID": "account_number", "AMT": "amount", "DAY": "payment_date"}, **kw}


def history(*lines, head=HEAD):
    from controllers.payment_files import history_mapping
    return {**saved("\n".join((head,) + lines)), "file_type": "HISTORY_SHEET", "mapping": history_mapping(head.split(","))}


async def refused(work, words, code=409):
    with pytest.raises(HTTPException) as e:
        await work
    assert e.value.status_code == code and words in e.value.detail, e.value.detail


def drop(*files):
    from routers.imports import TEMP_UPLOAD_DIR
    for f in files:
        p = os.path.join(TEMP_UPLOAD_DIR, f["file_key"] + ".csv")
        if os.path.exists(p):
            os.remove(p)


def test_payment_sheet_is_checked_then_loaded_once():
    from routers.imports import check_file, commit_import
    sheet = "ID,AMT,DAY\nC1,\"$1,000.50\",12/01/2026\nC1,abc,12/01/2026\n,5,someday\n,,\nC1,0,12/01/2026\n"

    async def body(db):
        f, again = payments(sheet), payments(sheet)
        got = await check_file(f, db, USER)
        assert (got["rows"], got["total"], got["refused"]) == (4, 1005.5, None)
        notes = " ".join(got["notes"])
        assert "1 amount is missing or can't be read: row 3." in notes and "row 4" in notes
        assert (await one(db, "SELECT COUNT(*) n FROM payments_waiting"))["n"] == 0     # a check saves nothing
        r = await commit_import(f, db, USER)
        assert (r["processed"], r["total"]) == (4, 1005.5)
        bad = await one(db, "SELECT amount, raw_amount FROM payments_waiting WHERE file_row = 3")
        assert bad["amount"] is None and bad["raw_amount"] == "abc"
        rec = await one(db, "SELECT * FROM loaded_files")
        assert (rec["rows_loaded"], rec["total_amount"], rec["loaded_by"]) == (4, Decimal("1005.50"), "ann")

        assert "already loaded" in (await check_file(again, db, USER))["refused"]
        await refused(commit_import(again, db, USER), "already loaded")
        assert (await one(db, "SELECT COUNT(*) n FROM payments_waiting"))["n"] == 4
        drop(again)
    base.run(body)


def test_a_file_with_nothing_in_it_can_be_tried_again():
    from routers.imports import commit_import

    async def body(db):
        r = await commit_import(payments("ID,AMT,DAY\n,,\n"), db, USER)
        assert r["processed"] == 0 and (await one(db, "SELECT COUNT(*) n FROM loaded_files"))["n"] == 0
    base.run(body)


def test_common_payment_column_names_are_matched():
    from routers.imports import auto_detect_mapping, payment_mapping
    cols = ["Account Number", "Customer Name", "Amount", "Payment Date", "Method", "Reference Number"]
    assert list(payment_mapping(cols).values()) == ["account_number", "customer_name", "amount", "payment_date",
                                                    "method", "reference_number"]
    assert payment_mapping(["Pay Amount", "Amount"]) == {"Pay Amount": "amount", "Amount": "skip"}  # a field once
    assert auto_detect_mapping(["Amount"], "AR_SHEET") == {"Amount": "skip"}                          # others as before


def test_other_sheets_read_amounts_as_before():
    from routers.imports import _apply_mapping
    m = {"A": "amount", "B": "usage_balance"}
    assert _apply_mapping([{"A": "x", "B": "$1,2"}], m, "AR_SHEET") == [{"amount": 0.0, "usage_balance": 12.0}]
    assert _apply_mapping([{"A": "x", "B": "y"}], m, "PAYMENT_SHEET") == [{"amount": "x", "usage_balance": 0.0}]


def test_history_loads_once_and_stays_off_the_account():
    from controllers import payment_files as P
    from routers.imports import check_file, commit_import
    a = "6/1/2021,6/2/2021,C1,One,Late Payment Charges,12.50,,P1,0"
    b = "6/3/2021,6/3/2021,C1,One,Returned Payment,100,bank,P2,1000"
    c = "6/4/2021,,999,Gone,Account Transfer Credit,-40.25,,P3,"
    total = ",,,,,72.25,,,"

    async def body(db):
        f = history(a, b, c, total, ",,,,,,,,")
        got = await check_file(f, db, USER)
        assert (got["rows"], got["total"]) == (3, 72.25)
        assert {n["name"] for n in got["names"]} == {"Late Payment Charges", "Returned Payment", "Account Transfer Credit"}
        assert "1 row is for 1 customer we don't have" in " ".join(got["notes"]) and "row 5" in " ".join(got["notes"])
        r = await commit_import(f, db, USER)
        assert (r["processed"], r["left_out"], r["skipped"]) == (3, 1, 0)
        for t in ("account_ledger", "payments", "payments_waiting"):
            assert (await one(db, f"SELECT COUNT(*) n FROM {t}"))["n"] == 0, t

        h = await P.customer_history(db, "C1")
        assert (h["total_rows"], h["total_amount"], h["customer"]["esi_id"]) == (2, 112.5, "E1")
        assert [x["made_by"] for x in h["results"]] == ["manual", "system"] and h["results"][0]["entry_date"] == date(2021, 6, 3)
        assert (await one(db, "SELECT made_by FROM account_history WHERE old_id='P3'"))["made_by"] is None

        # another file: one row seen before, one new, one that reuses an ID for something else
        r = await commit_import(history(a, a.replace("P1", "P4"), b.replace("100,", "101,")), db, USER)
        assert (r["processed"], r["skipped"], len(r["errors"])) == (1, 1, 1) and r["errors"][0]["row"] == 4
    base.run(body)


def test_history_rows_without_an_id():
    from controllers.payment_files import _sort_history, load_history, mark_loaded, read_history
    row = {"account_number": "C1", "entry_date": "6/1/2021", "entry_name": "Fee", "entry_amount": "5"}

    async def body(db):
        fid = await mark_loaded(db, "HISTORY_SHEET", "a" * 64, "f", "ann")
        assert (await load_history(db, [row, dict(row)], fid))["processed"] == 2      # two equal entries are two
        new, before, _ = await _sort_history(db, read_history([row, dict(row), dict(row)])[0])
        assert (len(new), len(before)) == (1, 2)
        [e], _ = read_history([{**row, "entry_amount": "n/a", "entry_date": "June"}])
        assert (e["amount"], e["raw_amount"], e["entry_date"], e["raw_date"]) == (None, "n/a", None, "June")
    base.run(body)


def test_a_person_matches_old_customers_we_do_not_have():
    from controllers import payment_files as P
    from controllers.account_ledger import LedgerError
    from routers.imports import commit_import
    line = "6/1/2021,,{},{},Fee,{},,{},0"

    async def body(db):
        await commit_import(history(line.format("77", "A", 1, "a"), line.format("77", "A", 2, "b"),
                                    line.format("", "B", 4, "c"), line.format("", "C", 8, "d"),
                                    line.format("C1", "One", 16, "e")), db, USER)
        g = await P.history_waiting(db)
        assert [(x["old_customer_id"], x["n"]) for x in g] == [("77", 2), (None, 1), (None, 1)]
        for kw, words in ((dict(customer_id="NOPE", old_customer_id="77"), "not found"),
                          (dict(customer_id="C1"), "which"),
                          (dict(customer_id="NEW", old_customer_id="C1"), "already belongs"),
                          (dict(customer_id="NEW", old_customer_id="78"), "No old history")):
            with pytest.raises(LedgerError, match=words):
                await P.assign_history(db, "bob", **kw)
        assert await P.assign_history(db, "bob", customer_id="NEW", old_customer_id="77") == 2
        assert await P.assign_history(db, "bob", customer_id="NEW", row_id=g[1]["id"]) == 1
        assert (await P.customer_history(db, "NEW"))["total_amount"] == 7
        assert await P.assign_history(db, "bob", customer_id="OLD", old_customer_id="77") == 2     # corrected
        assert (await P.customer_history(db, "NEW"))["total_amount"] == 4
        assert len(await P.history_waiting(db)) == 1
        # the next file of the same old customer goes where the person said
        await commit_import(history(line.format("77", "A", 32, "z")), db, USER)
        assert (await P.customer_history(db, "OLD"))["total_amount"] == 35
    base.run(body)


def test_workbook_with_a_summary_sheet_first(tmp_path):
    import pandas as pd
    from routers.imports import _read_table
    p = str(tmp_path / "h.xlsx")
    with pd.ExcelWriter(p) as w:
        pd.DataFrame({"S": [1]}).to_excel(w, sheet_name="Summary", index=False)
        pd.DataFrame({"Cust ID": ["1", "2", "3"]}).to_excel(w, sheet_name="All", index=False)
    assert list(_read_table(p, "HISTORY_SHEET").columns) == ["Cust ID"]
    assert list(_read_table(p, "PAYMENT_SHEET").columns) == ["S"]                     # as before


def test_history_keeps_the_sheets_codes_and_the_audit_checks_the_file(monkeypatch):
    from controllers import payment_audit as U, payment_files as P
    from routers.imports import commit_import
    monkeypatch.setattr(base, "TABLES", base.TABLES + ("cancel_rebill_queue", "cancel_rebill_closed", "adjustment_types",
                                                       "payment_posting_runs", "payment_audit_marks", "payment_agent_rules"))
    head = HEAD + ",Trans Type,Charge Code,Charge Desc,Tax Code,Tax Desc,Adj Qty"

    async def body(db):
        await commit_import(history("6/1/2021,6/2/2021,C1,One,Service Fee,5,,P1,0,ADJ,SF1,Service,T1,City tax,1", head=head), db, USER)
        [r] = (await P.customer_history(db, "C1"))["results"]
        assert [r[k] for k in ("trans_type", "charge_code", "charge_desc", "tax_code", "tax_desc", "quantity")] == \
            ["ADJ", "SF1", "Service", "T1", "City tax", "1"]

        async def off():
            return next(c["open"] for c in (await U.checks(db))["checks"] if c["key"] == "file_total")
        assert await off() == 0
        await db.execute(base.text("UPDATE account_history SET amount = 6"))
        await db.commit()
        assert await off() == 1
    base.run(body)
