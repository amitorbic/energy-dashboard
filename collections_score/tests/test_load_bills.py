import sys
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import load_bills as b  # noqa: E402


def test_values():
    assert b.as_date(41653.0) == "2014-01-14"
    assert b.as_date("'01/14/2014") == b.as_date("2014-01-14 00:00:00.0") == b.as_date("20140114") == "2014-01-14"
    assert b.as_date("") is None and b.as_date("99/99/9999") is None
    assert b.as_money("(1,250.50)") == -1250.5 and b.as_money("") is None
    assert b.as_text(1234567890.0) == b.as_text("'1234567890") == "1234567890"


def test_read_maps_columns_by_name(tmp_path):
    wb = openpyxl.Workbook()
    wb.active.append(["Bill No.", "Cust ID", "Cust Email", "Pay Amount", "Bill Date"])
    wb.active.append(["B1", "C1", "secret@x.com", "-20.5", "01/14/2014"])
    wb.active.append(["", "", "", "", ""])
    p = tmp_path / "2014-01-14__billing extract.xlsx"
    wb.save(p)
    rows, _, err = b.read(p)
    assert err == "" and len(rows) == 1
    rec = dict(zip(b.WANT, rows[0]))
    assert (rec["bill_no"], rec["cust_id"], rec["pay"], rec["bill_date"]) == ("B1", "C1", -20.5, "2014-01-14")
    assert "secret@x.com" not in rows[0]
