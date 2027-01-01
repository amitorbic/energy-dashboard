"""Reads deals out of a sheet. No AI and no database: headings are matched by name, and a value that is unclear
is left empty with the reason next to it (`unread`), for a person to settle.

Three layouts:
  blocks        one row per deal: delivery dates (or a month), block, location, MW, price
  hourly        one row per hour: date, hour ending, location, MW, price
  hours across  one row per deal and day, 01 to 24 across, with a "Prices:" row under it or one price column
"""
import csv
import io
import re

from utils.deal_values import READERS, blank, clean, to_month

FIELDS = tuple(READERS)
LONGEST_SHEET = 20000
_HEADINGS = {
    "deal_number": "dealnumber deal dealno dealnum dealid dealname tradeid tradenumber tradeno confirmationnumber",
    "trade_date": "tradedate dealdate executiondate tradeday",
    "delivery_start": "start startdate deliverystart deliverystartdate begin begindate termstart flowstart from",
    "delivery_end": "end enddate deliveryend deliveryenddate stop stopdate termend flowend to",
    "delivery_month": "month deliverymonth contractmonth term",
    "block_type": "block blocktype product shape",
    "oper_date": "date operdate operday operatingday operatingdate flowdate flowday deliverydate deliveryday day",
    "hour_ending": "he hour hourending",
    "location": "location hub zone settlementpoint deliverypoint deliverylocation",
    "volume_mw": "mw volume volumemw qty quantity quantitymw",
    "volume_mwh": "mwh volumemwh quantitymwh",
    "price": "price fixedprice dealprice damprice contractprice pricemwh",
    "buy_sell": "buysell side direction bs",
    "instrument_type": "instrument instrumenttype",
    "hr_value": "heatrate",
    "gas_price": "gasprice",
    "sleeve_fee": "sleevefee sleevefees blockfee blockfees",
    "counterparty": "counterparty cp supplier",
    "source": "source",
    "notes": "notes note comment comments",
}
_FIELD_OF = {word: field for field, words in _HEADINGS.items() for word in words.split()}
_HOUR_HEADING = re.compile(r"(?i)(?:he|hour ?ending|hour|hr)?[ _]*0*([1-9]|1\d|2[0-4])(?:\.0)?")
_TOTAL = re.compile(r"(?i)(grand |sub[ -]?)?totals?:?")


class NeedsColumns(Exception):
    """The headings are not clear enough: `ask` says what the person has to point at."""

    def __init__(self, message: str, ask: dict):
        super().__init__(message)
        self.ask = {"message": message, **ask}


def sheets_of(contents: bytes, filename: str) -> dict[str, list[tuple]]:
    """Sheet name -> rows, visible sheets only."""
    name = filename.lower()
    if name.endswith(".csv"):
        try:
            words = contents.decode("utf-8-sig")
        except UnicodeDecodeError:
            words = contents.decode("cp1252", errors="replace")
        sheets = {"Sheet": [tuple(r) for r in csv.reader(io.StringIO(words))]}
    elif name.endswith((".xlsx", ".xlsm")):
        import openpyxl
        try:
            book = openpyxl.load_workbook(io.BytesIO(contents), data_only=True, read_only=True)
        except Exception:
            raise ValueError("This file could not be opened as an Excel workbook")
        sheets = {}
        for ws in book.worksheets:
            if ws.sheet_state != "visible":
                continue
            ws.reset_dimensions()
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append(tuple(row))
                if len(rows) > LONGEST_SHEET + 100:
                    break
            sheets[ws.title] = rows
        book.close()
    else:
        raise ValueError("Give an .xlsx or .csv file. An older .xls file has to be saved as .xlsx first")
    sheets = {n: rows for n, rows in sheets.items() if any(not blank(c) for r in rows for c in r)}
    if not sheets:
        raise ValueError("There is nothing in this file")
    return sheets


def _field_of(heading) -> str | None:
    t = str(heading or "").strip().lower()
    if t.replace(" ", "") == "$/mwh":
        return "price"
    in_mwh = "mwh" in t and "$" not in t
    word = re.sub(r"[^a-z0-9]", "", re.sub(r"\(.*?\)|\[.*?\]", "", t))
    field = _FIELD_OF.get(word) or _FIELD_OF.get(re.sub(r"[^a-z0-9]", "", t))
    return "volume_mwh" if field == "volume_mw" and in_mwh else field


def _headings(row) -> tuple[dict, dict, set]:
    """field -> column, hour -> column, fields that two columns claim."""
    fields, hours, twice = {}, {}, set()
    for i, cell in enumerate(row):
        if blank(cell):
            continue
        m = _HOUR_HEADING.fullmatch(str(cell).strip())
        if m:
            hours.setdefault(int(m.group(1)), i)
            continue
        field = _field_of(cell)
        if field in fields:
            twice.add(field)
        elif field:
            fields[field] = i
    return fields, hours if len(hours) == 24 else {}, twice


def _find(rows) -> tuple[int, dict, dict, set] | None:
    best, top = None, 2
    for i, row in enumerate(rows[:40]):
        fields, hours, twice = _headings(row)
        score = len(fields) + (3 if hours else 0)
        if score > top:
            best, top = (i, fields, hours, twice), score
    return best


def _kind(fields: dict, hours: dict) -> str | None:
    if hours or "hour_ending" in fields:
        return "HOURLY"
    if {"delivery_start", "delivery_month", "block_type"} & set(fields):
        return "BLOCKS"
    return None


def _ask(message, sheet, sheets, rows, at, fields, only_sheet=False):
    """What the page needs to let a person say which column is which."""
    if at is None:
        at = next((i for i, r in enumerate(rows) if sum(not blank(c) for c in r) >= 3), 0)
    below = rows[at + 1] if at + 1 < len(rows) else ()
    return NeedsColumns(message, {
        "sheet": sheet, "sheets": list(sheets), "only_sheet": only_sheet, "header_row": at + 1,
        "headings": [{"column": i, "heading": str(c).strip(), "example": "" if i >= len(below) or blank(below[i]) else str(below[i])[:40]}
                     for i, c in enumerate(rows[at]) if not blank(c)],
        "columns": {f: c for f, c in fields.items() if f in FIELDS or f == "delivery_month"}})


def read_line(raw: dict) -> dict:
    """One line's values, with the reason beside each one that could not be used."""
    line, unread = {}, {}
    for field in FIELDS:
        try:
            line[field] = clean(field, raw.get(field))
        except ValueError as e:
            line[field] = None
            unread[field] = str(e)[:300]
    if not blank(raw.get("delivery_month")) and blank(raw.get("delivery_start")) and blank(raw.get("delivery_end")):
        try:
            line["delivery_start"], line["delivery_end"] = to_month(raw["delivery_month"])
        except ValueError as e:
            unread["delivery_start"] = unread["delivery_end"] = str(e)[:300]
    line["unread"] = unread
    return line


def number_deals(kind: str, lines: list[dict]) -> None:
    """A block row is a deal of its own. Hours belong together by deal number, or by location and side without one."""
    keys: dict = {}
    for i, line in enumerate(lines):
        own = (line["deal_number"],) if line["deal_number"] else (None, line["location"], line["buy_sell"])
        line["deal_key"] = keys.setdefault(own if kind == "HOURLY" else i, len(keys) + 1)


def read_sheet(contents: bytes, filename: str, layout: dict | None = None, given: dict | None = None) -> dict:
    """{kind, lines, notes}. layout: the person's own answer to NeedsColumns {sheet, header_row, columns}.
    given: values the sheet itself does not carry, such as the day of a DAM sheet."""
    sheets = sheets_of(contents, filename)
    layout, given = layout or {}, given or {}
    sheet = layout.get("sheet")
    if sheet is not None and sheet not in sheets:
        raise ValueError("That sheet is not in this file")
    if sheet is None:
        readable = [n for n, rows in sheets.items() if (f := _find(rows)) and _kind(f[1], f[2])]
        sheet = readable[0] if readable else next(iter(sheets))
        if len(readable) > 1:
            rows = sheets[sheet]
            found = _find(rows)
            raise _ask("More than one sheet here could hold deals. Which one should be read?", sheet, sheets, rows, found[0], found[1],
                       only_sheet=True)
    rows = sheets[sheet]
    if len(rows) > LONGEST_SHEET:
        raise ValueError(f"This sheet has more than {LONGEST_SHEET:,} rows. Split it and load the parts")

    at = int(layout.get("header_row") or 1) - 1
    if not 0 <= at < len(rows):
        raise ValueError(f"This sheet has {len(rows):,} rows")
    if layout.get("columns"):
        width = max(len(r) for r in rows)
        fields = {f: int(c) for f, c in layout["columns"].items() if f in FIELDS or f == "delivery_month"}
        if any(not 0 <= c < width for c in fields.values()):
            raise ValueError("Those columns are not in this sheet")
        hours, twice = _headings(rows[at])[1], set()
    elif layout.get("header_row"):
        fields, hours, twice = _headings(rows[at])
    else:
        found = _find(rows)
        if not found:
            raise _ask("The headings were not recognised. Which column holds what?", sheet, sheets, rows, None, {})
        at, fields, hours, twice = found
    kind = _kind(fields, hours)
    if kind == "HOURLY" and "volume_mwh" in fields:  # over one hour MWh and MW are the same number
        fields.setdefault("volume_mw", fields["volume_mwh"])
    missing = [n for n, there in (("volume in MW", hours or "volume_mw" in fields),
                                  ("price", hours or {"price", "hr_value"} & set(fields))) if not there]
    if kind is None or twice or missing:
        why = ("Two columns have the same heading: " + ", ".join(sorted(f.replace("_", " ") for f in twice)) if twice
               else "There is no column for " + " or ".join(missing) if missing
               else "It is not clear whether this is a block table or an hourly sheet")
        raise _ask(f"{why}. Which column holds what?", sheet, sheets, rows, at, fields)

    lines, totals, empty, orphans = [], [], 0, []
    i = at + 1
    while i < len(rows):
        row, no = rows[i], i + 1
        i += 1
        cells = [c for c in row if not blank(c)]
        if not cells:
            continue
        if _TOTAL.fullmatch(str(cells[0]).strip()):
            totals.append(no)
            continue
        raw = {**given, **{f: row[c] for f, c in fields.items() if c < len(row) and not blank(row[c])}}
        if not hours:
            line = read_line(raw)
            if kind == "HOURLY" and not line["volume_mw"] and "volume_mw" not in line["unread"]:
                empty += 1
                continue
            lines.append({**line, "line_no": no})
            continue
        if str(cells[0]).strip().lower().startswith("price"):
            orphans.append(no)
            continue
        below = rows[i] if i < len(rows) else ()
        first = next((str(c).strip().lower() for c in below if not blank(c)), "")
        prices = below if first.startswith("price") else None
        i += prices is not None
        for he, c in sorted(hours.items()):
            hour = {**raw, "hour_ending": he, "volume_mw": row[c] if c < len(row) else None}
            if prices is not None:
                hour["price"] = prices[c] if c < len(prices) else None
            line = read_line(hour)
            if not line["volume_mw"] and "volume_mw" not in line["unread"]:
                empty += 1
                continue
            lines.append({**line, "line_no": no})
    if not lines:
        raise ValueError(f'No deals were found in the sheet "{sheet}"')
    if len(lines) > LONGEST_SHEET:
        raise ValueError(f"This sheet has more than {LONGEST_SHEET:,} hours. Split it and load the parts")

    number_deals(kind, lines)
    used = set(fields.values()) | set(hours.values())
    ignored = [str(c).strip() for n, c in enumerate(rows[at]) if n not in used and not blank(c)]
    notes = [f"Sheet: {sheet}."] if len(sheets) > 1 else []
    if empty:
        notes.append(f"{empty:,} hours with no volume were not read.")
    if totals:
        notes.append(f"Total rows not read: {_some(totals)}.")
    if orphans:
        notes.append(f"Price rows without a volume row above: {_some(orphans)}.")
    if ignored:
        notes.append(f"Columns not used: {', '.join(ignored)}.")
    return {"kind": kind, "lines": lines, "notes": " ".join(notes)[:500]}


def _some(numbers: list[int]) -> str:
    return ", ".join(map(str, numbers[:10])) + (f" and {len(numbers) - 10} more" if len(numbers) > 10 else "")
