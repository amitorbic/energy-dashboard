"""One-line deals: read by fixed rules, unclear values stay open, and the MWh given are checked. No database, no AI."""
from datetime import date

import pytest

from controllers.deal_entry import find_problems
from utils.deal_shorthand import read_shorthand
from utils.deal_values import to_location, to_month

JULY4 = {date(2021, 7, 5)}


def one(text):
    got = read_shorthand(text, JULY4)
    assert len(got["lines"]) == 1
    return got["lines"][0], got["notes"]


def test_a_trader_line_is_read():
    line, notes = one("NLZ 20MW 7x24 Cal'21--14880.00 MWhs-- 50.25")
    assert (line["location"], line["volume_mw"], line["block_type"], line["price"]) == ("LZ_NORTH", 20, "7x24", 50.25)
    assert (line["delivery_start"], line["delivery_end"]) == (date(2021, 1, 1), date(2021, 12, 31))
    assert line["unread"] == {}
    assert "one month (Jan, May, Jul, Aug, Oct, Dec)" in notes


def test_what_the_line_does_not_say_must_be_settled():
    got = read_shorthand("NLZ 20MW 7x24 Cal'21 50.25", JULY4)
    missing = {p["field"] for p in find_problems("BLOCKS", [{**r, "left_out": 0} for r in got["lines"]], set(), set(), JULY4)}
    assert missing == {"deal_number", "trade_date", "buy_sell"}


def test_many_lines_each_a_deal():
    got = read_shorthand("HB_NORTH 10 MW 5x16 Jul'21 3,360 MWh $62.50/MWh buy\n\nWLZ 2MW 7x8 Cal 2022 20 sold", JULY4)
    assert [(r["line_no"], r["deal_key"], r["location"], r["buy_sell"], r["price"]) for r in got["lines"]] == [
        (1, 1, "HB_NORTH", "Buy", 62.5), (3, 2, "LZ_WEST", "Sell", 20)]
    assert "fit the whole delivery period (line 1)" in got["notes"]


def test_mwh_of_the_whole_year_fit():
    assert "fit the whole" in one("NLZ 20MW 7x24 Cal'21 175,200 MWh 50")[1]


def test_mwh_that_do_not_fit_open_the_mw():
    line, _ = one("WLZ 2MW 7x16 Jul-21 1000 MWh 50")
    assert line["volume_mw"] is None and "992.00 MWh" in line["unread"]["volume_mw"]


@pytest.mark.parametrize("text,field", [
    ("North 5MW 7x24 Jul'21 40", "location"),
    ("NLZ 5MW 7x24 Jul'21 40 41", "price"),
    ("NLZ 5MW 7x24 Jul'21 8.5 HR", "price"),
    ("NLZ 5MW 7x24 Jul-Dec'21 40", "delivery_start"),
    ("NLZ 5MW 7x24 Jul'21 Aug'21 40", "delivery_start"),
    ("NLZ 5MW 7x24 Jul 15 2021 40", "delivery_start"),
    ("NLZ 5MW 7x24 July 10-11 40", "delivery_start"),
])
def test_unclear_is_left_open(text, field):
    line, _ = one(text)
    assert line[field] is None and line["unread"][field]


def test_spreadsheet_rows_end_in_price_mwh_and_sleeve_fee():
    got = read_shorthand("NLZ 20MW 7x24 Cal'21\tLZ\t 50.25 \t14880.00\t0.40\r\n"
                         "SLZ 5MW 7x24 Jul'21\tLZ\t$ 48.00\t3,720.00\t-\r\n"
                         "WLZ 5MW 7x24 Jul'21\tLZ\t47.00\t\t0.30", JULY4)
    assert [(r["price"], r["sleeve_fee"], r["unread"]) for r in got["lines"]] == [
        (50.25, 0.4, {}), (48, None, {}), (47, 0.3, {})]
    assert "one month (Jan, May, Jul, Aug, Oct, Dec), not for the whole delivery period (line 1)" in got["notes"]
    assert "fit the whole delivery period (line 2)" in got["notes"]


def test_spreadsheet_row_without_a_price_does_not_take_the_mwh_for_it():
    line, _ = one("NLZ 20MW 7x24 Jul'21\tLZ\t\t14880.00\t0.40")
    assert (line["price"], line["sleeve_fee"], line["volume_mw"]) == (None, 0.4, 20)


def test_spreadsheet_row_in_another_order_is_left_open():
    line, _ = one("NLZ 20MW 7x24 Jul'21\tLZ\t14880.00\t50.25\t0.40")
    assert line["volume_mw"] is None and "50.25 MWh was given" in line["unread"]["volume_mw"]
    line, _ = one("NLZ 20MW 7x24 Jul'21\tLZ\t50.25\t14880.00\t0.40\t7")
    assert line["price"] is None and line["unread"]["price"]


def rows(*lines):
    return read_shorthand("\n".join("\t".join(r) for r in lines), JULY4)


def test_full_spreadsheet_rows():
    got = rows(("9000001", "NHUB 10MW 7x24 Cal'21", "HB", " 51.25 ", "7440.00", "Buy", "1.2"),
               ("9000002", "HHUB 5MW 5x16 Jun'20 to May 23", "HB", "52.00", "1680.00", "Sell", "1.2"),
               ("9000003", "NHUB 10MW 5x16 May\u201921-Aug \u201821", "HB", "53.00", "3360.00", "Buy", "0.4"),
               ("9000004", "NHUB 10 MW 7x16 Apr\u201921 \u2013 Sept\u201921 @ $44.15 \u2013 ticket: 9000004", "HB", "44.15", "4960.00", "Buy", "0.4"),
               ("9000005", "5MW Sum\u201921 (Jul-Aug) North North Load Zone 7x16 @ $61.10 ", "LZ", "61.10", "2480.00", "Buy", "0.4"),
               ("9000006", "HHUB 5MW 7x16 Jul\u201921-Aug\u201921 @ 21.05", "HB", "63.15", "2480.00", "Buy", "0.4"))
    assert [(r["deal_number"], r["location"], r["delivery_start"], r["delivery_end"], r["price"], r["buy_sell"], r["sleeve_fee"])
            for r in got["lines"]] == [
        ("9000001", "HB_NORTH", date(2021, 1, 1), date(2021, 12, 31), 51.25, "Buy", 1.2),
        ("9000002", "HB_HOUSTON", date(2020, 6, 1), date(2023, 5, 31), 52, "Sell", 1.2),
        ("9000003", "HB_NORTH", date(2021, 5, 1), date(2021, 8, 31), 53, "Buy", 0.4),
        ("9000004", "HB_NORTH", date(2021, 4, 1), date(2021, 9, 30), 44.15, "Buy", 0.4),
        ("9000005", "LZ_NORTH", date(2021, 7, 1), date(2021, 8, 31), 61.1, "Buy", 0.4),
        ("9000006", "HB_HOUSTON", date(2021, 7, 1), date(2021, 8, 31), 63.15, "Buy", 0.4)]
    assert not any(r["unread"] for r in got["lines"])
    assert "another number: the price column was used (line 6)" in got["notes"]
    assert "for one month, not for the whole delivery period (line 1-6)" in got["notes"]


def test_days_without_a_year_take_the_year_the_mwh_fit():
    year = ("9000001", "NHUB 10MW 7x24 Jun'20 to May'23", "HB", "51", "7440", "Buy", "1")
    got = rows(year, ("9000002", "NHUB 10 MW 5x16 July 12-16  $70", "HB", "70", "800", "Buy", "1"),
               ("9000003", "NHUB 5MW 2x16 July 10-11", "HB", "57", "400", "Buy", "1"))
    fits, not_fits = got["lines"][1:]
    assert (fits["delivery_start"], fits["delivery_end"]) == (date(2021, 7, 12), date(2021, 7, 16))
    assert "2021 was taken" in got["notes"]
    assert not_fits["delivery_start"] is None and "has no year" in not_fits["unread"]["delivery_start"]
    alone = rows(("9000002", "NHUB 10 MW 5x16 July 12-16", "HB", "70", "800", "Buy", "1"))["lines"][0]
    assert alone["delivery_start"] is None
    written = rows(("9000002", "NHUB 10 MW 5x16 July 12-16, 2021", "HB", "70", "800", "Buy", "1"))["lines"][0]
    assert written["delivery_end"] == date(2021, 7, 16)


@pytest.mark.parametrize("words,place,field", [
    ("NHUB 10MW 7x24 Jul'21", "LZ", "location"),
    ("NHUB 10MW 7x24 Jul'21-Aug'21 Oct'21", "HB", "delivery_start"),
    ("NHUB 10MW 7x24 July 30-41 2021", "HB", "delivery_start"),
])
def test_a_row_that_disagrees_with_itself_is_left_open(words, place, field):
    line = rows(("9000001", words, place, "50", "", "Buy", "1"))["lines"][0]
    assert line[field] is None and line["unread"][field]


def test_a_confirmation_is_not_taken_for_short_lines():
    assert read_shorthand("Seller agrees to sell and Buyer agrees to buy\n20 MW 7x24 at HB_NORTH\nPrice: 40", set()) is None


def test_a_line_that_cannot_be_read_stops_the_load():
    with pytest.raises(ValueError, match="Line 2"):
        read_shorthand("NLZ 20MW 7x24 Cal'21 50\nhello\nSLZ 1MW 7x8 Cal'22 20", JULY4)


def test_short_names():
    assert [to_location(z) for z in ("NLZ", "hlz", "SLZ", "WLZ")] == ["LZ_NORTH", "LZ_HOUSTON", "LZ_SOUTH", "LZ_WEST"]
    assert [to_location(z) for z in ("NHUB", "HHUB")] == ["HB_NORTH", "HB_HOUSTON"]
    assert to_month("Sept'21") == (date(2021, 9, 1), date(2021, 9, 30))
    for text in ("Cal'21", "Cal’21", "CAL 21", "Cal-2021", "Cal21"):
        assert to_month(text) == (date(2021, 1, 1), date(2021, 12, 31))
    assert to_month("Jul'21") == (date(2021, 7, 1), date(2021, 7, 31))
