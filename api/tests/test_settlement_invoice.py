"""Supply from Hedging and DAM, and the invoice made from it."""
from datetime import date
from pathlib import Path
import re

import pytest

from controllers import settlement as s
from controllers.settlement_formulas import MissingData
from controllers.settlement_invoice import build_invoice
from controllers.settlement_supply import SUPPLY_NAMES, ZONES, build_supply, hours_of

D1, D2 = date(2021, 7, 2), date(2021, 7, 5)  # Friday to Monday; the 5th is the holiday


def hedge(block, mw=10, location="HB_NORTH", **more):
    return {"deal_number": f"B-{block}", "delivery_start": date(2021, 7, 1), "delivery_end": date(2021, 7, 31),
            "block_type": block, "location": location, "volume_mw": mw, "price": 30, "instrument_type": "FIXED",
            "hr_value": None, "gas_price": None, **more}


def dam(he, mw=4, side="Buy", location="LZ_HOUSTON", day=D1, **more):
    return {"oper_date": day, "hour_ending": he, "location": location, "volume_mw": mw, "dam_price": 50,
            "deal_number": "PW1", "buy_sell": side, **more}


@pytest.mark.parametrize("block, hours", [("7x24", 96), ("7x16", 64), ("5x16", 16), ("2x16", 48), ("7x8", 32)])
def test_a_block_is_spread_over_its_own_hours(block, hours):
    out = build_supply([hedge(block)], [], {D2}, D1, D2)
    assert out["trades"][0]["mwh"] == hours * 10 and out["trades"][0]["amount"] == hours * 300
    assert sum(map(sum, out["series"]["Supply HB North"].values())) == pytest.approx(hours * 10)


def test_dam_hours_buys_and_sales():
    out = build_supply([], [dam(1), dam(24, 1, "Sell"), dam(2, 2, location="HB_HOUSTON")], set(), D1, D1)
    lz = out["series"]["Supply LZ Houston"][D1]
    assert lz[:5] == [1, 1, 1, 1, 0] and lz[-4:] == [-0.25] * 4
    assert {t["location"]: (t["mwh"], t["amount"]) for t in out["trades"]} == {"HB_HOUSTON": (2, 100), "LZ_HOUSTON": (3, 150)}


def test_sleeve_fee_is_rate_times_mwh_and_never_part_of_the_price():
    out = build_supply([hedge("7x24", 10, sleeve_fee=0.5)], [dam(1, 4, sleeve_fee=2), dam(2, 1, "Sell", sleeve_fee=2), dam(3, 7)],
                       set(), D1, D1)
    fees = {t["deal"]: (t["fee"], t["no_fee_mwh"], t["amount"]) for t in out["trades"]}
    assert fees == {"B-7x24": (120, 0, 7200), "PW1": (10, 7, 500)}


def test_no_fee_entered_is_not_a_fee_of_zero():
    fees = [build_supply([], [dam(1, **more)], set(), D1, D1)["trades"][0]["fee"] for more in ({}, {"sleeve_fee": 0})]
    assert fees == [None, 0]


@pytest.mark.parametrize("deals, typed, sleeve, notes", [
    ([dam(1, sleeve_fee=2)], None, 8, 0), ([dam(1, sleeve_fee=2)], 99, 8, 1), ([dam(1)], 99, 99, 0), ([dam(1)], None, None, 0),
    ([dam(1, sleeve_fee=2), dam(2)], None, 8, 1), ([dam(1, sleeve_fee=0)], None, 0, 0)])
def test_invoice_takes_the_fees_from_the_deals_and_never_twice(deals, typed, sleeve, notes):
    charges = [] if typed is None else [{"name": "Sleeve fees", "value": typed, "problem": None}]
    supply = build_supply([], deals, set(), D1, D1)
    out = build_invoice({"charges": charges, "month": "2021-07", "run": "x", "days": 31, "days_loaded": 31}, supply)
    assert out["fees"]["sleeve"] == sleeve
    assert sum("Sleeve fees" in p for p in out["problems"]) == notes
    lines = {x["name"]: x for x in out["breakup"]}
    assert lines["Day-ahead trades with sleeve fees"]["amount"] == supply["trades"][0]["amount"] + (sleeve or 0)


def test_heat_rate_price():
    out = build_supply([hedge("7x24", instrument_type="HEAT_RATE", hr_value=10, gas_price=3.5)], [], set(), D1, D1)
    assert out["trades"][0]["amount"] == 240 * 35


def test_what_cannot_be_used_is_named_and_not_guessed():
    out = build_supply([hedge("HOURLY"), hedge("7x24", location=None)],
                       [dam(1, location="X"), dam(2, dam_price=None), dam(3, day=date(2021, 3, 14))],
                       set(), date(2021, 3, 14), D2)
    assert len(out["left_out"]) == 5 and out["trades"] == []


def test_clock_change_days():
    spring, autumn = date(2021, 3, 14), date(2021, 11, 7)
    assert len(hours_of(spring)) == 23 and 3 not in hours_of(spring)
    assert hours_of(autumn)[:4] == [1, 2, 2, 3] and len(hours_of(autumn)) == 25
    h = hedge("7x24", delivery_start=date(2021, 1, 1), delivery_end=date(2021, 12, 31))
    for d, n in ((spring, 23), (autumn, 25)):
        out = build_supply([h], [], set(), d, d)
        assert len(out["series"]["Supply HB North"][d]) == n * 4 and out["trades"][0]["mwh"] == n * 10


def seeded():
    """The formulas of migrations 102, 107 and 108, with round terms and prices."""
    folder = Path(s.__file__).parents[1] / "migrations"
    sql = folder.joinpath("102_settlement_invoice_formulas.sql").read_text(encoding="utf8")
    rows = [(n, f) for n, f in re.findall(r"^ \(\d+, '([^']*)', '[^']*', '[^']*', 'sum', '([^']*)'\)", sql, re.M)]
    assert len(rows) == 21
    sql = folder.joinpath("107_settlement_one_supplier_adder.sql").read_text(encoding="utf8")
    changes = re.findall(r"SET formula = '([^']*)'\s+WHERE name = '([^']*)'\s+AND formula = '([^']*)'", sql)
    assert len(changes) == 8 and all((name, old) in rows for _, name, old in changes)
    sql = folder.joinpath("108_settlement_fixed_as_adder_name.sql").read_text(encoding="utf8")
    old, new = re.search(r"REPLACE\(formula, '([^']*)', '([^']*)'\)", sql).groups()
    rows = [*({**dict(rows), **{name: f.replace(old, new) for f, name, _ in changes}}).items()]
    rows += [("Load total", "+".join(f"{{Load {z}}}" for z in ZONES)), ("Load before losses", "[UNADJ]"), ("Shared charges", "2"),
             ("Credit fee rate", "0.5"), ("Fixed AS adder", "1")]
    for z in ZONES:
        rows += [(f"Load {z}", "[LOAD]"), (f"Price LZ {z}", "40")]
    return [{"id": i, "name": n, "description": None, "unit": "$", "formula": f, "month_total": "sum",
             "effective_from": date(2000, 1, 1), "effective_to": None, "sort_order": i} for i, (n, f) in enumerate(rows)]


def invoice(hedges, dams, rows=None):
    supply = build_supply(hedges, dams, set(), D1, D1)
    items = {D1: {"LOAD": (900, [1.0] * 96), "UNADJ": (900, [3.8] * 96)}}
    given = {D1: {n: v[D1] if supply["trades"] else MissingData("no deals") for n, v in supply["series"].items()}}
    charges = {"month": "2021-07", "run": "R", "days": 31, "days_loaded": 1, "charges": s.summarise(rows or seeded(), items, given)}
    return build_invoice(charges, supply)


def test_the_invoice_adds_up():
    # Each zone uses 96 MWh. North has 240 (long 144), the others are short or excess against 0 or 48.
    out = invoice([hedge("7x24")], [dam(h, 2) for h in range(1, 25)])
    assert [r["mwh"] for r in out["excess"]] == pytest.approx([48, 0, 96, 96, 240])
    assert out["excess"][-1]["amount"] == pytest.approx(240 * 43)
    assert out["deficiency"][-1]["mwh"] == pytest.approx(-144) and out["deficiency"][-1]["amount"] == pytest.approx(-144 * 43)
    assert out["ancillary"][-1]["amount"] == pytest.approx(288 * 2) and out["fees"]["due"] == pytest.approx(120)
    lines = {x["name"]: x for x in out["breakup"]}
    assert lines["Resettlement"]["mwh"] == pytest.approx(96) and lines["Resettlement"]["amount"] == pytest.approx(96 * 43)
    whole = lines["Total with losses"]
    assert out["average_buying_rate"] == pytest.approx(whole["amount"] / whole["mwh"])
    assert lines["Resettlement with charges"]["amount"] == pytest.approx(96 * 43 + 576 + 120)
    assert lines["Losses"]["mwh"] == pytest.approx(3.8 * 96 - 384)
    whole = lines["Total with losses"]
    assert whole["mwh"] == pytest.approx(3.8 * 96)  # back to the load before losses, as in the workbook
    assert whole["amount"] == pytest.approx(240 * 43 - 144 * 43 + 576 + 120 + 48 * 50 + 240 * 30)
    assert out["problems"] == []


def test_missing_deals_or_terms_leave_blanks_and_reasons():
    out = invoice([], [])
    assert out["excess"][-1]["amount"] is None and out["breakup"][-1]["amount"] is None and any("no deals" in p.lower() for p in out["problems"])
    out = invoice([hedge("7x24")], [], [r for r in seeded() if r["name"] != "Fixed AS adder"])
    west, total = out["excess"][3], out["excess"][4]
    assert west["mwh"] == 96 and west["amount"] is None and total["amount"] is None
    assert out["deficiency"][-1]["amount"] is None
    assert any("Fixed AS adder" in p for p in out["problems"])


@pytest.mark.asyncio
async def test_a_supply_name_cannot_be_taken():
    with pytest.raises(s.HTTPException) as e:
        await s.save_formula(None, {"name": next(iter(SUPPLY_NAMES.values())), "formula": "1", "effective_from": D1, "effective_to": None}, "t")
    assert e.value.status_code == 422
