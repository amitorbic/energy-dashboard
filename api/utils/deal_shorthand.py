"""Reads deals written on one line each, the way traders write them, by fixed rules and without AI:

    NLZ 20MW 7x24 Cal'21--14880.00 MWhs-- 33.18

A row pasted from a spreadsheet may have the columns deal number, deal, HB or LZ, price, MWh, side and sleeve fee, in
that order. The deal number, HB or LZ, the side and what is missing at the end may be left out:

    1234567 | NLZ 20MW 7x24 May'21-Aug'21 | LZ | 33.18 | 14880.00 | Buy | 0.85

A line needs at least the MW and the block. What is unclear stays open with the reason beside it, and words that were
not used are told. The MWh, when given, only check the MW: they must be MW x hours of the whole term or of one month in it.
"""
import re
from datetime import date, timedelta

from utils.deal_reader import number_deals, read_line
from utils.delivery_hours import block_hours

_N = r"\d[\d,]*(?:\.\d+)?"
_ZONE = r"(?:HOUSTON|NORTH|SOUTH|WEST)"
_MONTH = (r"(?:JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?|SEP(?:T(?:EMBER)?)?|OCT(?:OBER)?"
          r"|NOV(?:EMBER)?|DEC(?:EMBER)?)")
# In this order: each takes its words out of the line, so MWh is gone before MW is looked for, and the price is what is left.
_PARTS = [(name, re.compile(pattern, re.I)) for name, pattern in (
    ("mwh", rf"(?<![\w.])({_N})\s*MWHS?\b"),
    ("volume_mw", rf"(?<![\w.])({_N})\s*MWS?\b"),
    ("block_type", r"\b(\d\s?[x×]\s?\d{1,2}|ATC|RTC)\b"),
    ("delivery_month", rf"\b((?:CAL(?:ENDAR)?|{_MONTH})[\s'’\-]*(?:20)?\d\d)\b(?![.,]?\d|[\s,\-]+20\d\d\b)"),
    ("location", rf"\b([NHSW](?:LZ|HUB)|(?:HB|HUB|LZ)[\s_\-]?{_ZONE}|{_ZONE}(?:[\s_\-](?:HB|HUB|LZ|LOAD\s+ZONE|ZONE))?)\b"),
    ("buy_sell", r"\b(BUYS?|BOUGHT|PURCHASE|SELLS?|SOLD|SALE)\b"),
)]
_PRICE = re.compile(rf"((?:(?<=\s)|^)-(?=\d))?(?<![\w.]){_N}(?![\w])")
_NOT_FIXED = re.compile(r"HR|HEAT|RATE|GAS|BASIS|INDEX|HSC|HH|MMBTU", re.I)  # the number is then not a plain $/MWh price
_ONE_MONTH = "The MWh given are for one month"
_USUAL = (_ONE_MONTH, "The MWh given fit", "The last columns", "Not used")  # told after what needs a look
_COLUMNS = ("price", "mwh", "sleeve_fee")  # the order of the number columns at the end of a spreadsheet row
_DEAL_NUMBER = re.compile(r"(?=[\w\-]*\d{5})[\w\-]+")
_SIDE = re.compile(r"BUY|SELL", re.I)
_YEAR = r"(?:\s*'\s*(?:20)?|[\s\-]*20)(\d\d)"  # 'yy or 20yy: two bare digits could be a day
_MONTHS = re.compile(rf"\b({_MONTH}){_YEAR}\s*(?:-|\bTO\b)\s*({_MONTH})[\s'\-]*(?:20)?(\d\d)\b(?![.,]?\d)", re.I)
_SUMMER = re.compile(rf"\bSUM(?:MER)?{_YEAR}\s*\(\s*({_MONTH})\s*-\s*({_MONTH})\s*\)", re.I)
_DAYS = re.compile(rf"\b({_MONTH})\s+(\d\d?)\s*(?:-|\bTO\b)\s*(\d\d?)\b(?![.,]\d)(?:,?\s*(?:'|20)(\d\d)\b)?", re.I)
_MONTH_NUMBERS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_CELL = re.compile(rf"\$?\s*(-?{_N})|-?")  # a number, or a blank (accounting format shows a dash)
_SAID = {"mwh": "MWh", "volume_mw": "MW", "block_type": "block", "delivery_month": "delivery period",
         "location": "location", "buy_sell": "side", "price": "price", "sleeve_fee": "sleeve fee"}


def _lines(numbers: list[int]) -> str:
    """1-3, 5"""
    runs = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def _columns(line: str) -> tuple[str, dict]:
    """The words of a spreadsheet row, and its columns by name. Any other line comes back as it is."""
    cells = [c.strip() for c in line.split("\t")]
    named = {}
    if len(cells) > 1 and _DEAL_NUMBER.fullmatch(cells[0]):
        named["deal_number"] = cells.pop(0)
        line = "\t".join(cells)
    sides = [i for i, c in enumerate(cells) if i and _SIDE.fullmatch(c)]
    if len(sides) == 1:
        named["buy_sell"] = cells.pop(sides[0])
    first = len(cells)
    while first and _CELL.fullmatch(cells[first - 1]):
        first -= 1
    numbers = [_CELL.fullmatch(c).group(1) for c in cells[first:]]
    while numbers and numbers[-1] is None:
        numbers.pop()
    if not first or not numbers or len(numbers) > len(_COLUMNS):
        return line, {k: v for k, v in named.items() if k == "deal_number"}
    if first > 1 and cells[first - 1].upper() in ("HB", "LZ"):
        first -= 1
        named["place"] = cells[first].upper()
    return " ".join(cells[:first]), {**named, "price": None, **{n: v for n, v in zip(_COLUMNS, numbers) if v is not None}}


def _month_end(year: int, month: int) -> date:
    return (date(year, month, 28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def _term(text: str, found: dict, is_row: bool) -> str:
    """Takes a delivery period of several months or some days out of the text, into found."""
    if (m := _MONTHS.search(text)) or (s := _SUMMER.search(text)):
        first, y1, last, y2 = m.groups() if m else (s[2], s[1], s[3], s[1])
        m = m or s
        found["delivery_start"] = [date(2000 + int(y1), _MONTH_NUMBERS[first[:3].upper()], 1)]
        found["delivery_end"] = [_month_end(2000 + int(y2), _MONTH_NUMBERS[last[:3].upper()])]
    elif m := _DAYS.search(text):
        if not is_row and not m[4]:  # Jul 21-30 can also be July 2021 at 30
            found["days"] = None
            return text
        found["days"] = (_MONTH_NUMBERS[m[1][:3].upper()], int(m[2]), int(m[3]), m[4] and 2000 + int(m[4]), " ".join(m[0].split()))
    return text[:m.start()] + "  " + text[m.end():] if m else text


def _split(line: str) -> tuple[dict, list[str]]:
    """{part: [what the line says]} and the words that belong to none of them."""
    found = {}
    line = re.sub("[\u2018\u2019`]", "'", re.sub("[\u2013\u2014]", "-", line))
    rest, columns = _columns(line)
    is_row = "price" in columns
    rest = _term(re.sub(rf"\b({_ZONE})\s+(?=\1\b)", "", rest, flags=re.I), found, is_row)
    for name, pattern in _PARTS:
        found[name] = list(dict.fromkeys(" ".join(m.split()) for m in pattern.findall(rest)))
        rest = pattern.sub("  ", rest)
    rest = re.sub(r"\$?\s*/\s*MWH\b|\$", " ", rest, flags=re.I)
    found["price"] = [m.group(0) for m in _PRICE.finditer(rest)]
    if is_row:  # the price is in its column: a number among the words is only told
        price = columns.pop("price")
        found["other"] = [p for p in found["price"] if p != columns.get("deal_number")
                          and (price is None or float(p.replace(",", "")) != float(price.replace(",", "")))]
        found["price"] = [price] if price else []
        found["place"] = columns.pop("place", None)
    for name, value in columns.items():
        if value.upper() not in (v.upper() for v in found.setdefault(name, [])):
            found[name].append(value)
    return found, re.findall(r"[^\W\d_][\w']*", _PRICE.sub(" ", rest))


def _check_mwh(line: dict, mwh: float, holidays: set) -> str:
    """What to tell about the MWh given. When they do not fit, the MW is opened for a person to settle."""
    start, end, mw, block = (line[f] for f in ("delivery_start", "delivery_end", "volume_mw", "block_type"))
    if not (start and end and mw and block):
        return "The MWh given were not checked, because the MW, the block or the delivery period is not clear"
    hours = block_hours(block, start, end, holidays)
    if abs(mw * hours - mwh) < 0.5:
        return "The MWh given fit the whole delivery period"
    first = start
    months = []
    while first <= end:
        last = _month_end(first.year, first.month)
        if abs(mw * block_hours(block, first, min(last, end), holidays) - mwh) < 0.5:
            months.append(f"{first:%b}")
        first = last + timedelta(days=1)
    if months:
        return f"{_ONE_MONTH} ({', '.join(dict.fromkeys(months))}), not for the whole delivery period"
    line["volume_mw"] = None
    line["unread"]["volume_mw"] = (f"{mwh:,.2f} MWh was given, but {mw:g} MW x {hours:,} hours is {mw * hours:,.2f} MWh"
                                   f"{', and no single month fits' if (start.year, start.month) != (end.year, end.month) else ''}"
                                   ". Enter the right MW")
    return ""


def _set_days(line: dict, days: tuple | None, mwh: list[str], years: set, holidays: set) -> str:
    """Dates written like July 12-16. Without a year, the year is the only one in the other deals that the MWh fit."""
    line["delivery_start"] = line["delivery_end"] = None
    why = "the line has days that could not be read. Enter the dates"
    if days:
        month, d1, d2, year, said = days
        fit = []
        for y in [year] if year else sorted(years):
            try:
                start, end = date(y, month, d1), date(y, month, d2)
            except ValueError:
                continue
            if year or (len(mwh) == 1 and line["volume_mw"] and line["block_type"] and abs(
                    line["volume_mw"] * block_hours(line["block_type"], start, end, holidays) - float(mwh[0].replace(",", ""))) < 0.5):
                fit.append((start, end))
        if len(fit) == 1:
            line["delivery_start"], line["delivery_end"] = fit[0]
            return "" if year else f"No year is written: {fit[0][0].year} was taken, the only year in the other deals that the MWh fit"
        if year:
            why = f'"{said}" are not dates. Enter the dates'
        else:
            why = f'"{said}" has no year' + (f", and the {mwh[0]} MWh do not settle it. Check the MW and the MWh, and enter the dates"
                                             if len(mwh) == 1 else ". Enter the dates")
    line["unread"]["delivery_start"] = line["unread"]["delivery_end"] = why
    return ""


def read_shorthand(text: str, holidays: set) -> dict | None:
    """{kind, lines, notes}, or None when the text is not written this way (then it is a confirmation)."""
    rows = [(n, r.strip(" ")) for n, r in enumerate(text.splitlines(), 1) if r.strip()]
    split = [(n, r, *_split(r)) for n, r in rows]
    short = [bool(found["volume_mw"] and found["block_type"] and ("other" in found or len(words) <= 3)) for _, _, found, words in split]
    if not rows or sum(short) * 2 < len(rows):
        return None
    for (n, r, _, _), ok in zip(split, short):
        if not ok:
            raise ValueError(f'Line {n} could not be read: "{r[:80]}". Write each deal on one line, '
                             "such as: NLZ 20MW 7x24 Cal'21 33.18")
    lines, said = [], {}
    for n, _, found, words in split:
        parts = {f: v for f, v in found.items() if f not in ("mwh", "days", "other", "place")}
        line = read_line({f: v[0] for f, v in parts.items() if len(v) == 1})
        for field, values in parts.items():
            if len(values) > 1:
                for f in ("delivery_start", "delivery_end") if field == "delivery_month" else (field,):
                    line["unread"][f] = f"the line has more than one {_SAID[field]}: {', '.join(values)}"[:300]
        if found.get("place") and line["location"] and not line["location"].startswith(found["place"]):
            line["unread"]["location"] = f"the deal says {line['location']}, but its column says {found['place']}"
            line["location"] = None
        if any(re.fullmatch(_MONTH, w, re.I) for w in words) or (
                found["delivery_month"] and (found.get("delivery_start") or found.get("days"))):
            found.pop("days", None)
            for f in ("delivery_start", "delivery_end"):
                line[f], line["unread"][f] = None, "the line has a month or days that could not be read. Enter the dates"
        if any(_NOT_FIXED.fullmatch(w) for w in words):
            line["price"], line["unread"]["price"] = None, "this does not look like a fixed price. Set the instrument and its values"
        line["line_no"] = n
        lines.append(line)
    years = {y for r in lines if r["delivery_start"] and r["delivery_end"]
             for y in range(r["delivery_start"].year, r["delivery_end"].year + 1)}
    for line, (n, _, found, words) in zip(lines, split):
        if "days" in found:
            told = _set_days(line, found["days"], found["mwh"], years, holidays)
            said.setdefault(told, []).append(n)
        if found.get("other"):
            said.setdefault("The words also have another number: the price column was used", []).append(n)
        if "sleeve_fee" in found:
            said.setdefault("The last columns were read as price, MWh, sleeve fee", []).append(n)
        if len(found["mwh"]) == 1 and (line["delivery_start"] or "days" not in found):
            told = _check_mwh(line, float(found["mwh"][0].replace(",", "")), holidays)
            said.setdefault(told, []).append(n)
        elif len(found["mwh"]) > 1:
            said.setdefault("The MWh were not checked, because there is more than one figure", []).append(n)
        if words:
            said.setdefault(f"Not used: {' '.join(words)}", []).append(n)
    number_deals("BLOCKS", lines)
    said.pop("", None)
    months = [told for told in said if told.startswith(_ONE_MONTH)]
    if len(months) > 1:  # many deals: which months is left out, so that the note stays short
        said[f"{_ONE_MONTH}, not for the whole delivery period"] = sorted(n for told in months for n in said.pop(told))
    notes = [f"{told} (line {_lines(at)})." for told, at in sorted(said.items(), key=lambda s: s[0].startswith(_USUAL))]
    return {"kind": "BLOCKS", "lines": lines, "notes": " ".join(notes)}
