"""Deal entry: reading sheets, what stops an approval, and how delivery hours are counted. No database."""
import io
from datetime import date

import openpyxl
import pytest

from controllers.dam import dam_hour
from controllers.deal_entry import deals_of, find_doubles, find_problems
from utils.deal_confirmation import lines_from
from utils.deal_reader import NeedsColumns, read_sheet
from utils.deal_values import clean
from utils.delivery_hours import block_hours, hours_of

JULY4 = {date(2021, 7, 5)}  # Independence Day 2021 is kept on Monday the 5th
BLOCK_HEAD = ["Deal No", "Trade Date", "Start", "End", "Block", "Location", "Buy/Sell", "MW", "Price ($/MWh)"]
BLOCK_ROW = ["T1", date(2021, 5, 3), date(2021, 7, 1), date(2021, 7, 31), "5x16", "HB_HOUSTON", "Buy", 5, 40]
HOUR_HEAD = ["Deal No", "Date", "HE", "Location", "Buy/Sell", "MW", "Price"]


def book(*sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for n, rows in enumerate(sheets, 1):
        ws = wb.create_sheet(f"S{n}")
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def read(*sheets, **kw):
    return read_sheet(book(*sheets), "deals.xlsx", **kw)


def ready(got):
    return [{**r, "left_out": 0} for r in got["lines"]]


def messages(got, hedges=(), dam=(), holidays=JULY4):
    return [p["message"] for p in find_problems(got["kind"], ready(got), set(hedges), set(dam), holidays)]


def test_block_hours_of_july_2021():
    a, b = date(2021, 7, 1), date(2021, 7, 31)
    assert block_hours("5x16", a, b, JULY4) == 336
    assert block_hours("7x24", a, b, JULY4) == 744
    assert sum(block_hours(x, a, b, JULY4) for x in ("5x16", "2x16", "7x8")) == 744


def test_clock_change_days():
    assert len(list(hours_of(date(2021, 3, 14)))) == 23
    assert 3 not in hours_of(date(2021, 3, 14))


def test_block_table():
    got = read([["Our deals"], [], BLOCK_HEAD, BLOCK_ROW, ["Total", None, None, None, None, None, None, 5]])
    assert got["kind"] == "BLOCKS" and len(got["lines"]) == 1
    assert got["lines"][0]["unread"] == {} and messages(got) == []
    assert "Total rows not read: 5" in got["notes"]
    deal, = deals_of("BLOCKS", ready(got), JULY4)
    assert (deal["hours"], deal["mwh"], deal["dollars"]) == (336, 1680, 67200)


def test_a_sale_counts_as_minus():
    row = [*BLOCK_ROW]
    row[6] = "Sell"
    deal, = deals_of("BLOCKS", ready(read([BLOCK_HEAD, row])), JULY4)
    assert deal["mwh"] == -1680 and deal["price"] == 40


def test_missing_values_are_asked_for_never_filled():
    got = read([BLOCK_HEAD, ["T1", None, date(2021, 7, 1), date(2021, 7, 31), "5x16", "Houston", None, 5, None]])
    said = " | ".join(messages(got))
    for name in ("Trade date is missing", "Price is missing", "Buy/Sell is missing", "Location: "):
        assert name in said


def test_duplicates_and_wrong_dates_stop_it():
    late = [*BLOCK_ROW]
    late[2], late[3] = date(2021, 7, 31), date(2021, 7, 1)
    said = " | ".join(messages(read([BLOCK_HEAD, BLOCK_ROW, late]), hedges={"T1"}))
    assert "used more than once" in said and "already in Hedging" in said and "ends before it starts" in said


def test_left_out_deals_are_not_checked():
    lines = ready(read([BLOCK_HEAD, BLOCK_ROW]))
    lines[0]["left_out"] = 1
    assert [p["message"] for p in find_problems("BLOCKS", lines, {"T1"}, set(), JULY4)] == ["Every deal is left out"]


def test_same_terms_under_another_number_is_only_said():
    other = ["T2", *BLOCK_ROW[1:]]
    got = read([BLOCK_HEAD, BLOCK_ROW, other])
    assert messages(got) == [] and len(find_doubles(ready(got), [])) == 1


def test_hourly_sheet():
    d = date(2021, 7, 1)
    got = read([HOUR_HEAD, ["D1", d, 1, "LZ_HOUSTON", "Buy", 3, 20], ["D1", d, 2, "LZ_HOUSTON", "Buy", 0, 25],
                ["D1", d, 3, "LZ_HOUSTON", "Buy", 4, -5]])
    assert got["kind"] == "HOURLY" and len(got["lines"]) == 2 and "1 hours with no volume" in got["notes"]
    assert messages(got) == []
    deal, = deals_of("HOURLY", ready(got), set())
    assert (deal["hours"], deal["mwh"], deal["dollars"]) == (2, 7, 40)
    assert any("already in DAM" in m for m in messages(got, dam={("D1", d, 1, "LZ_HOUSTON", "Buy")}))


def test_same_hour_twice_and_hour_that_does_not_exist():
    d = date(2021, 3, 14)
    said = " | ".join(messages(read([HOUR_HEAD, ["D1", d, 3, "LZ_WEST", "Buy", 3, 20], ["D1", d, 4, "LZ_WEST", "Buy", 3, 20],
                                     ["D1", d, 4, "LZ_WEST", "Buy", 3, 20]])))
    assert "no hour ending 3" in said and "same hour twice" in said


def test_hours_across_with_price_row():
    head = ["Deal No", "Location"] + [f"{h:02d}" for h in range(1, 25)]
    got = read([head, ["D1", "LZ_NORTH"] + [2] * 24, ["Prices:", None] + list(range(1, 25))],
               given={"oper_date": "2021-07-01"})
    assert got["kind"] == "HOURLY" and len(got["lines"]) == 24
    assert got["lines"][23]["hour_ending"] == 24 and got["lines"][23]["price"] == 24
    assert messages(got) and all("Buy/Sell" in m for m in messages(got))


def test_unknown_headings_are_asked_then_used():
    rows = [["Ref", "Day", "Interval", "Point", "Way", "Size", "Rate"], ["D1", date(2021, 7, 1), 1, "LZ_WEST", "Buy", 3, 20]]
    with pytest.raises(NeedsColumns) as e:
        read(rows)
    assert [h["heading"] for h in e.value.ask["headings"]][:2] == ["Ref", "Day"]
    got = read(rows, layout={"sheet": "S1", "header_row": 1, "columns": {
        "deal_number": 0, "oper_date": 1, "hour_ending": 2, "location": 3, "buy_sell": 4, "volume_mw": 5, "price": 6}})
    assert messages(got) == []


def test_two_possible_sheets_are_asked():
    with pytest.raises(NeedsColumns, match="More than one sheet"):
        read([BLOCK_HEAD, BLOCK_ROW], [BLOCK_HEAD, BLOCK_ROW])


def test_old_excel_is_refused():
    with pytest.raises(ValueError, match="xlsx"):
        read_sheet(b"x", "deals.xls")


def test_ai_values_must_be_in_the_text():
    text = "Trade C-77 dated 05/03/2021. 50 MW of 5x16 at HB_NORTH, $40.25 per MWh. Seller: Acme"
    empty = dict.fromkeys(("delivery_start", "delivery_end", "delivery_month", "hr_value", "gas_price", "buyer"))
    line, = lines_from([{**empty, "deal_number": "C-77", "trade_date": "05/03/2021", "block_type": "5x16",
                         "location": "HB_NORTH", "volume_mw": "5", "price": "40.25", "seller": "Acme"}], text)
    assert line["price"] == 40.25 and line["notes"] == "Seller: Acme"
    assert line["volume_mw"] is None and "not in the text" in line["unread"]["volume_mw"]


def test_dam_hour():
    good = {"oper_date": "2021-07-01", "hour_ending": 1, "location": "LZ_WEST", "volume_mw": 2, "price": -3}
    assert dam_hour(good)["price"] == -3 and dam_hour(good)["buy_sell"] == "Buy"
    for wrong in ({"price": None}, {"price": ""}, {"volume_mw": -2}, {"hour_ending": 25}):
        with pytest.raises(ValueError):
            dam_hour({**good, **wrong})


def test_values():
    assert clean("price", "$1,250.50") == 1250.5
    assert clean("block_type", "ATC") == "7x24"
    assert clean("price", "") is None


def test_a_deal_without_all_its_prices_shows_no_price():
    rows = [["D1", date(2021, 7, 1), he, "HB_HOUSTON", "Sell", 2, price] for he, price in ((1, 20), (2, None))]
    lines = ready(read([["Deal No", "Date", "HE", "Location", "Buy/Sell", "MW", "Price"], *rows]))
    assert deals_of("HOURLY", lines, set())[0]["price"] is None
    assert deals_of("HOURLY", lines[:1], set())[0]["price"] == 20
