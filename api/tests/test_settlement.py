"""Portfolio > Shadow Settlement: ERCOT files are read as they are, formulas do only arithmetic."""
import io
import json
import re
import zipfile
from collections import namedtuple
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import HTTPException

from controllers import settlement as s
from controllers.settlement_formulas import Formula, FormulaError, calculate_day

DAY = date(2021, 7, 1)


def interval(layout, header_id, seconds, values):
    start, stop = "07/01/2021 00:00:00", "07/01/2021 23:59:59"
    if layout == "MKT":
        row = ["9" + header_id, header_id, start, stop, seconds, "MW", "", "", "", "", "0", "0", "0", len(values)]
    else:
        row = ["9" + header_id, header_id, start, stop, "", "", seconds, "MWH", "", "", "", "", "0", "0", "0", len(values)]
    return ",".join(map(str, row + values)) + ",\n"


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return out.getvalue()


def market(day="20210701", header="1,RTSPP_LZ_NORTH,1,RTSPP,\n2,NSPR,1,NSPR,\n3,SWCAP,1,SWCAP,\n", rows=None, run="INITIAL1"):
    rows = rows or interval("MKT", "1", 900, [".5"] * 95 + ["-.0125"]) + interval("MKT", "2", 3600, ["2"] * 24)
    end = f"_MODE_RTM({day}_RTM_{run}).csv"
    return {
        "MKTINPUTHEADER" + end: header, "MKTINPUTINTERVAL" + end: rows,
        "MKTINPUTSCALAR" + end: "3,07/01/2021 00:00:00,07/01/2021 23:59:59,$,,2000,77,07/05/2021 00:00:00\n"}


def test_reads_intervals_hours_and_single_values_as_ercot_printed_them():
    x = s.read_extract(zipped(market()))
    assert (x["oper_date"], x["file_set"], x["duns"], x["run"]) == (DAY, "MODE", "", "RTM_INITIAL1")
    by = {r["code"]: r for r in x["records"]}
    assert by["RTSPP_LZ_NORTH"]["values"].endswith("0.5,-0.0125]") and by["RTSPP_LZ_NORTH"]["seconds"] == 900
    assert len(json.loads(by["NSPR"]["values"])) == 24
    assert (by["SWCAP"]["seconds"], by["SWCAP"]["values"]) == (None, "[2000]")


def test_own_file_keeps_its_duns_and_any_run_or_market_is_accepted():
    end = "_CODE_DAM(20210701_DAM_TRUEUP).csv"
    header = "5," + ",".join(["x"] * 10) + ",LSEGUFE_A_B_RES_LZ_NORTH_T_M,1,\n"
    x = s.read_extract(zipped({"12345-LLSOUTPUTHEADER" + end: header,
                               "12345-LLSOUTPUTINTERVAL" + end: interval("OUT", "5", 900, ["1"] * 96)}))
    assert (x["duns"], x["file_set"], x["run"]) == ("12345", "CODE", "DAM_TRUEUP")


@pytest.mark.parametrize("intervals", [92, 100])
def test_clock_change_days(intervals):
    x = s.read_extract(zipped(market(rows=interval("MKT", "1", 900, ["1"] * intervals))))
    assert x["records"][0]["count"] == intervals


@pytest.mark.parametrize("intervals", [92, 96, 100])
def test_actual_load_adds_every_item_of_a_zone(intervals):
    one, two = json.dumps([0.1] * intervals), json.dumps([2] * intervals)
    z = s.load_by_zone([("LSEGUNADJ_1_RES_LZ_NORTH_4_A", one), ("LSEGUNADJ_1_BUS_LZ_NORTH_4_A", two),
                        ("LSEGUNADJ_1_RES_LZ_WEST_4_A", one)])
    assert z == {"NORTH": [Decimal("2.1")] * intervals, "WEST": [Decimal("0.1")] * intervals}


def test_the_first_run_is_saved_under_the_position_pages_name():
    assert s.ACTUAL_RUN.get("RTM_INITIAL1") == "RTM_INITIAL"
    assert "RTM_FINAL2" not in s.ACTUAL_RUN and "RTM_TRUEUP3" not in s.ACTUAL_RUN


@pytest.mark.parametrize("files, message", [
    ({"readme.txt": "hi"}, "No ERCOT"),
    (market(rows=interval("MKT", "1", 900, ["1"] * 95)), "interval line 1"),
    (market(rows=interval("MKT", "1", 900, ["1"] * 95 + ["nan"])), "interval line 1"),
    (market(rows=interval("MKT", "8", 900, ["1"] * 96)), "no matching header"),
    (market(rows=interval("MKT", "1", 900, ["1"] * 96) * 2), "twice"),
    (market(header="1,12345,1,X,\n"), "header line 1"),
    ({**market(), **market(day="20210702")}, "more than one day"),
])
def test_a_file_that_is_not_right_is_refused_whole(files, message):
    with pytest.raises(s.FileProblem, match=message):
        s.read_extract(zipped(files))


def test_not_a_zip():
    with pytest.raises(s.FileProblem):
        s.read_extract(b"hello")


def run(formulas, items):
    return calculate_day(DAY, {n: ({"name": n}, Formula(f)) for n, f in formulas.items()}, items)


ITEMS = {"LOAD_A_NORTH": (900, [1.0] * 96), "LOAD_B_NORTH": (900, [2.0] * 96), "LOADXNORTH": (900, [50.0] * 96),
         "HOURLY": (3600, [float(h) for h in range(24)]), "CAP": (None, [7.0])}


def test_codes_patterns_hours_single_values_and_other_formulas():
    r = run({"b": "{a}*2", "a": "[LOAD_*_NORTH]", "h": "[HOURLY]", "c": "-[cap]+MAX({a},1)", "i": "IF([HOURLY]>=23, 1, 0)"}, ITEMS)
    assert r["a"] == [3.0] * 96 and r["b"] == [6.0] * 96  # _ is a plain character, so LOADXNORTH stays out
    assert r["h"][:5] == [0, 0, 0, 0, 1] and r["c"][0] == -4 and sum(r["i"]) == 4


def test_a_missing_item_gives_a_reason_and_never_a_number():
    r = run({"gone": "[NOT_THERE]", "uses": "{gone}+1", "opt": "OPT([NOT_THERE])+1", "zero": "1/([HOURLY]*0)",
             "loop": "{loop2}", "loop2": "{loop}", "none": "{nobody}"}, ITEMS)
    assert r["opt"] == [1.0] * 96
    assert all(isinstance(r[n], Exception) for n in ("gone", "uses", "zero", "loop", "loop2", "none"))


@pytest.mark.parametrize("bad", ["__import__('os')", "[A1].x", "2**9", "a+1", "[*]", "1+", "OPT(1)", "MAX(1)", "'x'",
                                 "[AB for y in z", "lambda: 1", "ref_0+[AB]", "EVAL(1)"])
def test_only_arithmetic_is_accepted(bad):
    with pytest.raises(FormulaError):
        Formula(bad)


def row(i, name, formula, total="sum", start=date(2000, 1, 1), end=None):
    return {"id": i, "name": name, "description": None, "unit": "$", "formula": formula, "month_total": total,
            "effective_from": start, "effective_to": end, "sort_order": i}


def test_month_figure_short_days_missing_days_and_a_change_of_formula():
    d2, d3 = date(2021, 7, 2), date(2021, 7, 3)
    items = {DAY: {"AB": (900, [1.0] * 96)}, d2: {"AB": (900, [2.0] * 92)}, d3: {"ZZ": (900, [0.0] * 96)}}
    out = {c["name"]: c for c in s.summarise([
        row(1, "sum", "[AB]"), row(2, "avg", "[AB]", "average"),
        row(3, "rate", "1", "average", end=DAY), row(4, "rate", "5", "average", start=d2)], items)}
    assert out["sum"]["value"] == 96 + 184
    assert out["avg"]["value"] == pytest.approx(280 / 188)  # by interval, not by day
    assert out["avg"]["days_used"] == 2 and "2021-07-03" in out["avg"]["problem"]
    assert [d["value"] for d in out["rate"]["days"]] == [1, 5, 5]


class FormulaDb:
    """Only the list of formulas is read before a wrong one is refused."""
    def __init__(self, rows):
        self.rows = rows

    async def execute(self, statement, params=None):
        assert str(statement).startswith("SELECT id, name"), "nothing may be written"
        return type("R", (), {"mappings": lambda _: self.rows})()


@pytest.mark.asyncio
@pytest.mark.parametrize("change, formula_id, status", [
    ({"formula": "{nobody}"}, None, 422), ({"formula": "{New}"}, None, 422), ({"formula": "1+"}, None, 422),
    ({"name": "Base"}, None, 409), ({"name": "Renamed"}, 1, 409), ({}, 99, 404),
    ({"effective_to": date(1999, 1, 1)}, None, 422)])
async def test_a_wrong_formula_is_not_saved(change, formula_id, status):
    db = FormulaDb([row(1, "Base", "[AB]"), row(2, "User", "{ Base }*2")])
    values = {**row(0, "New", "[AB]"), **change}
    with pytest.raises(HTTPException) as e:
        await s.save_formula(db, values, "tester", formula_id)
    assert e.value.status_code == status


@pytest.mark.asyncio
async def test_a_formula_in_use_is_not_deleted():
    with pytest.raises(HTTPException) as e:
        await s.delete_formula(FormulaDb([row(1, "Base", "[AB]"), row(2, "User", "{Base}*2")]), 1)
    assert e.value.status_code == 409


def test_only_the_newest_day_ahead_run_of_a_day_counts():
    Row = namedtuple("Row", "oper_date settlement_run")
    d2 = date(2021, 7, 2)
    rows = [Row(DAY, "DAM1"), Row(DAY, "DAM10"), Row(DAY, "DAM2"), Row(d2, "DAM1"), Row(d2, "DAM1")]
    assert s.latest_run(rows) == [Row(DAY, "DAM10"), Row(d2, "DAM1"), Row(d2, "DAM1")]


def test_the_three_added_charges_are_in_shared_charges_and_the_admin_fee_has_no_gap():
    sql = (Path(__file__).parents[1] / "migrations" / "103_settlement_admin_fee_recs_make_whole.sql").read_text("utf-8")
    shared = Formula(re.search(r"formula = '(.+?)'\n WHERE", sql)[1]).names
    assert {"Day-ahead make-whole", "ERCOT admin fee", "RECs"} <= set(shared) and len(shared) == 13
    fee = re.findall(r"'ERCOT admin fee'.*?'(\d{4}-\d\d-\d\d)', (?:'([\d-]+)'|NULL), '([\d.]+)'", sql)
    assert [f[2] for f in fee] == ["0.555", "0.63", "0.61"] and fee[-1][1] == ""
    for a, b in zip(fee, fee[1:]):
        assert date.fromisoformat(a[1]) + timedelta(days=1) == date.fromisoformat(b[0])


def test_make_whole_is_spread_over_the_hours():
    r = run({"mw": "-[DAMWAMTTOT]/[HRTAMLTOT]"}, {"DAMWAMTTOT": (3600, [-50.0] + [0.0] * 23), "HRTAMLTOT": (3600, [100.0] * 24)})
    assert r["mw"][:5] == [0.5] * 4 + [0]
