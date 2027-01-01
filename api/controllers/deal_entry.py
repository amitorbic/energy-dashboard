"""
Deal entry: puts deals from a block table, an hourly sheet or a trade confirmation into Hedging and DAM.

A load is read and kept aside (PENDING). It says what is missing or wrong and never fills a gap by itself. A person
settles that, then approves: only then are the deals written, all of them together. An approved load can be undone
as a whole. deal_history keeps every step. Tables: migration 104.
"""
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from utils.deal_confirmation import pdf_text, read_confirmation
from utils.deal_reader import FIELDS, NeedsColumns, read_sheet
from utils.deal_shorthand import read_shorthand
from utils.deal_values import LOCATION_TO_ZONE, clean
from utils.delivery_hours import block_hours, hours_of, load_full_holidays, signed

BLOCK_FIELDS = ("deal_number", "trade_date", "delivery_start", "delivery_end", "block_type", "location", "buy_sell",
                "volume_mw", "price", "instrument_type", "hr_value", "gas_price", "sleeve_fee", "counterparty", "source", "notes")
HOUR_FIELDS = ("deal_number", "oper_date", "hour_ending", "location", "buy_sell", "volume_mw", "price", "sleeve_fee",
               "counterparty")
_NEEDED = {"HOURLY": ("deal_number", "oper_date", "hour_ending", "location", "buy_sell", "volume_mw", "price"),
           "BLOCKS": ("deal_number", "trade_date", "delivery_start", "delivery_end", "block_type", "location", "buy_sell", "volume_mw")}
NAMES = {"deal_number": "Deal number", "trade_date": "Trade date", "delivery_start": "Delivery start",
         "delivery_end": "Delivery end", "block_type": "Block", "oper_date": "Date", "hour_ending": "Hour ending",
         "location": "Location", "volume_mw": "MW", "price": "Price", "buy_sell": "Buy/Sell",
         "instrument_type": "Instrument", "hr_value": "Heat rate", "gas_price": "Gas price",
         "sleeve_fee": "Sleeve fee $/MWh",
         "counterparty": "Counterparty", "source": "Source", "notes": "Notes"}
_LINE_COLUMNS = ("line_no", "deal_key", *FIELDS)
_NUMBERS = ("volume_mw", "price", "hr_value", "gas_price", "sleeve_fee")


def fields_of(kind: str) -> tuple:
    return HOUR_FIELDS if kind == "HOURLY" else BLOCK_FIELDS


def is_heat_rate(line: dict) -> bool:
    return line["instrument_type"] == "HEAT_RATE"


def price_of(line: dict) -> float | None:
    """A heat rate deal costs heat rate x gas price, as on the Hedging page."""
    if is_heat_rate(line):
        return None if line["hr_value"] is None or line["gas_price"] is None else round(line["hr_value"] * line["gas_price"], 4)
    return line["price"]


def deals_of(kind: str, lines: list[dict], holidays: set) -> list[dict]:
    """One summary per deal. Hours, MWh and dollars only from lines that have what they need."""
    deals: dict[int, dict] = {}
    unpriced: set[int] = set()
    for line in lines:
        d = deals.setdefault(line["deal_key"], {
            "deal_key": line["deal_key"], "line_no": line["line_no"], "left_out": bool(line["left_out"]), "lines": 0,
            "hours": 0, "mwh": 0.0, "dollars": 0.0, "first_day": None, "last_day": None,
            **{f: line[f] for f in fields_of(kind)}})
        d["lines"] += 1
        for f in fields_of(kind):  # a value is shown for the deal only when all its lines agree
            if d[f] != line[f]:
                d[f] = None
        first, last = (line["oper_date"],) * 2 if kind == "HOURLY" else (line["delivery_start"], line["delivery_end"])
        if first and last:
            d["first_day"] = min(d["first_day"] or first, first)
            d["last_day"] = max(d["last_day"] or last, last)
        if kind == "HOURLY":
            hours = 1 if line["oper_date"] and line["hour_ending"] else 0
        else:
            hours = block_hours(line["block_type"], first, last, holidays) if first and last and first <= last else 0
        if hours and line["volume_mw"] is not None:
            mwh = signed(line["volume_mw"], line["buy_sell"]) * hours
            d["hours"] += hours
            d["mwh"] += mwh
            d["dollars"] += mwh * (price_of(line) or 0)
            if price_of(line) is None:
                unpriced.add(line["deal_key"])
    for d in deals.values():
        d["price"] = d["dollars"] / d["mwh"] if d["mwh"] and d["deal_key"] not in unpriced else d["price"]
        if kind == "HOURLY":
            d["volume_mw"] = None if not d["hours"] else abs(d["mwh"]) / d["hours"]
    return list(deals.values())


def find_problems(kind: str, lines: list[dict], hedge_numbers: set, dam_hours: set, holidays: set) -> list[dict]:
    """Everything that stops an approval, the same trouble on many lines told once.
    field + reason: a value to give, for all of those lines at once. Otherwise: change the deal or leave it out."""
    found: dict[tuple, dict] = {}

    def add(line, message, field=None, reason=None):
        p = found.setdefault((message, field, reason), {"message": message, "field": field, "reason": reason,
                                                        "lines": 0, "rows": [], "deals": []})
        p["lines"] += 1
        if line["line_no"] not in p["rows"] and len(p["rows"]) < 10:
            p["rows"].append(line["line_no"])
        if line["deal_key"] not in p["deals"]:
            p["deals"].append(line["deal_key"])

    lines = [r for r in lines if not r["left_out"]]
    used: dict[str, set] = {}
    seen_hours: dict[tuple, int] = {}
    for r in lines:
        if r["deal_number"]:
            used.setdefault(r["deal_number"].upper(), set()).add(r["deal_key"])

    for r in lines:
        needed = _NEEDED["HOURLY" if kind == "HOURLY" else "BLOCKS"]
        if kind != "HOURLY":
            needed += ("hr_value", "gas_price") if is_heat_rate(r) else ("price",)
        for f in needed:
            if r[f] is None and f not in r["unread"]:
                add(r, f"{NAMES[f]} is missing", f)
        for f, why in r["unread"].items():
            if f in fields_of(kind):
                add(r, f"{NAMES[f]}: {why}", f, why)
        number = r["deal_number"]
        if r["volume_mw"] is not None and r["volume_mw"] <= 0:
            add(r, f"Deal {number}: MW must be above 0. A sale is marked Sell")
        if kind == "HOURLY":
            if r["oper_date"] and r["hour_ending"]:
                if r["hour_ending"] not in hours_of(r["oper_date"]):
                    add(r, f"{r['oper_date']} has no hour ending {r['hour_ending']} (the clocks change)")
                if number and r["location"] and r["buy_sell"]:
                    key = (number.upper(), r["oper_date"], r["hour_ending"], r["location"], r["buy_sell"])
                    if key in seen_hours:
                        add(r, f"Deal {number} has the same hour twice at {r['location']}")
                    if key in dam_hours:
                        add(r, f"Deal {number} is already in DAM for some of these hours")
                    seen_hours[key] = r["line_no"]
            continue
        if number and len(used[number.upper()]) > 1:
            add(r, f"Deal number {number} is used more than once here. Each deal needs its own number")
        if number and number.upper() in hedge_numbers:
            add(r, f"Deal number {number} is already in Hedging")
        start, end = r["delivery_start"], r["delivery_end"]
        if start and end:
            if end < start:
                add(r, f"Deal {number}: delivery ends before it starts")
            elif r["block_type"] == "HOURLY":
                add(r, f"Deal {number}: an hourly deal goes in as an hourly sheet, with its hours")
            elif r["block_type"] and not block_hours(r["block_type"], start, end, holidays):
                add(r, f"Deal {number}: there are no {r['block_type']} hours between {start} and {end}")
        if r["trade_date"] and start and r["trade_date"] > start:
            add(r, f"Deal {number}: traded {r['trade_date']}, after delivery starts {start}")
        if is_heat_rate(r):
            if r["hr_value"] is not None and not 0 < r["hr_value"] <= 100:
                add(r, f"Deal {number}: heat rate {r['hr_value']:g} is not in MMBtu per MWh (usually 5 to 20)")
            if r["gas_price"] is not None and r["gas_price"] <= 0:
                add(r, f"Deal {number}: gas price must be above 0")
        else:
            if r["price"] is not None and r["price"] <= 0:
                add(r, f"Deal {number}: price must be above 0")
            if r["hr_value"] is not None and r["instrument_type"] is None:
                add(r, f"Deal {number}: there is a heat rate but the instrument is not given", "instrument_type")
    if not lines:
        found["none"] = {"message": "Every deal is left out", "field": None, "reason": None, "lines": 0, "rows": [], "deals": []}
    return list(found.values())


def _terms(r: dict) -> tuple:
    return (r["delivery_start"], r["delivery_end"], r["block_type"], r["location"], r["buy_sell"], r["volume_mw"], price_of(r))


def find_doubles(lines: list[dict], hedges: list[dict]) -> list[str]:
    """Same terms under another number: maybe the same deal entered twice. Only said, never stopped."""
    out, known = [], {}
    for h in hedges:
        known.setdefault(_terms(h), h["deal_number"])
    for r in lines:
        if r["left_out"] or None in _terms(r):
            continue
        other = known.setdefault(_terms(r), r["deal_number"])
        if other != r["deal_number"]:
            out.append(f"Deal {r['deal_number']} has the same terms as {other}. Is it the same deal?")
    return out


# ---------------------------------------------------------------- database

def _bad(message: str, code: int = 400):
    raise HTTPException(status_code=code, detail=message)


async def _load(db: AsyncSession, load_id: int, status: str | None = None) -> dict:
    """The load, locked until the transaction ends when a status is asked for."""
    row = (await db.execute(text("SELECT * FROM deal_loads WHERE id = :id" + (" FOR UPDATE" if status else "")),
                            {"id": load_id})).mappings().first()
    if not row:
        _bad("This load does not exist", 404)
    if status and row["status"] != status:
        _bad(f"This load is {row['status'].lower()}, so it cannot be changed here. Refresh the page", 409)
    return dict(row)


async def _lines(db: AsyncSession, load_id: int, deal_key: int | None = None) -> list[dict]:
    rows = await db.execute(text(
        f"SELECT id, left_out, unread, {', '.join(_LINE_COLUMNS)} FROM deal_load_lines WHERE load_id = :id "
        + ("AND deal_key = :k " if deal_key is not None else "") + "ORDER BY id"), {"id": load_id, "k": deal_key})
    return [{**r, **{f: None if r[f] is None else float(r[f]) for f in _NUMBERS}, "unread": json.loads(r["unread"] or "{}")}
            for r in rows.mappings()]


async def _checked(db: AsyncSession, load: dict) -> dict:
    lines, kind = await _lines(db, load["id"]), load["kind"]
    holidays = await load_full_holidays(db)
    out = {"deals": deals_of(kind, lines, holidays), "problems": [], "warnings": []}
    if load["status"] != "PENDING":
        return {**out, "lines": lines}
    hedges, dam_hours = [], set()
    if kind == "HOURLY":
        days = [r["oper_date"] for r in lines if r["oper_date"]]
        if days:
            rows = (await db.execute(text(
                "SELECT deal_number, oper_date, hour_ending, location, buy_sell, volume_mw, dam_price FROM dam_purchases "
                "WHERE oper_date BETWEEN :a AND :b"), {"a": min(days), "b": max(days)})).all()
            dam_hours = {((n or "").upper(), d, he, loc, bs) for n, d, he, loc, bs, _, _ in rows}
            same = {(d, he, loc, bs, float(mw or 0), float(p or 0)): n for n, d, he, loc, bs, mw, p in rows}
            twins: dict[tuple, int] = {}
            for r in lines:
                other = same.get((r["oper_date"], r["hour_ending"], r["location"], r["buy_sell"], r["volume_mw"], r["price"]), "")
                if not r["left_out"] and other != "" and (other or "").upper() != (r["deal_number"] or "").upper():
                    pair = (r["deal_number"], other)
                    twins[pair] = twins.get(pair, 0) + 1
            out["warnings"] = [f"Deal {a or 'without a number'} has {n} hours with the same MW and price as {b or 'an entry without a number'} "
                               "in DAM. Is it the same deal?" for (a, b), n in twins.items()]
    else:
        rows = await db.execute(text(
            "SELECT deal_number, delivery_start, delivery_end, block_type, location, buy_sell, volume_mw, price, "
            "instrument_type, hr_value, gas_price, sleeve_fee FROM hedge_book"))
        hedges = [{**r, **{f: None if r[f] is None else float(r[f]) for f in _NUMBERS}} for r in rows.mappings()]
        out["warnings"] = find_doubles(lines, hedges)
    out["problems"] = find_problems(kind, lines, {h["deal_number"].upper() for h in hedges}, dam_hours, holidays)
    return {**out, "lines": lines}


async def _state(db: AsyncSession, load: dict) -> dict:
    """The rows an approved load has in the book now, and what happened to them since."""
    book = "DAM" if load["kind"] == "HOURLY" else "HEDGE"
    table = "dam_purchases" if book == "DAM" else "hedge_book"
    now = (await db.execute(text(f"SELECT COUNT(*) FROM {table} WHERE load_id = :id"), {"id": load["id"]})).scalar()
    since = dict((await db.execute(text(
        "SELECT action, COUNT(DISTINCT row_id) FROM deal_history WHERE load_id = :id AND book = :b "
        "AND action IN ('CHANGED','DELETED') GROUP BY action"), {"id": load["id"], "b": book})).all())
    return {"rows": now, "changed": since.get("CHANGED", 0), "deleted": since.get("DELETED", 0)}


async def get_loads(db: AsyncSession) -> list[dict]:
    rows = await db.execute(text(
        "SELECT l.id, l.kind, l.source_name, l.status, l.made_by, l.made_at, l.decided_by, l.decided_at, l.undone_by, "
        "l.undone_at, COUNT(DISTINCT x.deal_key) AS deals FROM deal_loads l "
        "LEFT JOIN deal_load_lines x ON x.load_id = l.id AND x.left_out = 0 GROUP BY l.id ORDER BY l.id DESC LIMIT 100"))
    return [dict(r) for r in rows.mappings()]


async def get_load(db: AsyncSession, load_id: int) -> dict:
    load = await _load(db, load_id)
    checked = await _checked(db, load)
    checked.pop("lines")
    load.pop("fingerprint")
    return {**load, **checked, "fields": [{"field": f, "name": NAMES[f]} for f in fields_of(load["kind"])],
            "in_book": await _state(db, load) if load["status"] == "APPROVED" else None}


async def get_lines(db: AsyncSession, load_id: int, deal_key: int) -> list[dict]:
    load = await _load(db, load_id)
    return [{k: r[k] for k in ("id", "line_no", "unread", *fields_of(load["kind"]))} for r in await _lines(db, load_id, deal_key)]


async def add_load(db: AsyncSession, filename: str, contents: bytes, pasted: str, layout: dict | None, who: str) -> dict:
    """Read a file or pasted text and keep it aside. Hedging and DAM are not touched."""
    if not contents and not pasted.strip():
        _bad("Choose a file or paste the deals")
    sheet = str((layout or {}).get("sheet") or "")  # two sheets of one workbook are two loads
    fingerprint = hashlib.sha256((contents or " ".join(pasted.split()).encode()) + sheet.encode()).hexdigest()
    await _not_loaded(db, fingerprint)
    try:
        if not contents:
            read = read_shorthand(pasted, await load_full_holidays(db)) or await read_confirmation(db, pasted)
        elif filename.lower().endswith(".pdf"):
            read = await read_confirmation(db, pdf_text(contents))
        else:
            read = read_sheet(contents, filename, layout)
    except NeedsColumns as e:
        return {"needs_columns": {**e.ask, "fields": [{"field": f, "name": NAMES[f]} for f in FIELDS]
                                  + [{"field": "delivery_month", "name": "Delivery month"}]}}
    except ValueError as e:
        _bad(str(e))
    await _not_loaded(db, fingerprint)  # reading can take minutes: someone may have given the same file meanwhile
    pasted_name = "Pasted confirmation" if read["kind"] == "CONFIRMATION" else "Pasted deals"
    load_id = (await db.execute(text(
        "INSERT INTO deal_loads (kind, source_name, fingerprint, note, made_by) VALUES (:k, :s, :f, :n, :w)"),
        {"k": read["kind"], "s": filename[-255:] if contents else pasted_name, "f": fingerprint,
         "n": read["notes"][:500] or None, "w": who})).lastrowid
    await db.execute(text(
        f"INSERT INTO deal_load_lines (load_id, unread, {', '.join(_LINE_COLUMNS)}) "
        f"VALUES (:load_id, :unread, {', '.join(':' + c for c in _LINE_COLUMNS)})"),
        [{**{c: r[c] for c in _LINE_COLUMNS}, "load_id": load_id, "unread": json.dumps(r["unread"]) if r["unread"] else None}
         for r in read["lines"]])
    await db.commit()
    return {"id": load_id}


async def _not_loaded(db: AsyncSession, fingerprint: str) -> None:
    old = (await db.execute(text(
        "SELECT id, status FROM deal_loads WHERE fingerprint = :f AND status IN ('PENDING','APPROVED') LIMIT 1"),
        {"f": fingerprint})).first()
    if old:
        _bad(f"This was already given: load {old.id} is {'waiting for approval' if old.status == 'PENDING' else 'approved'}", 409)


async def set_value(db: AsyncSession, load_id: int, field: str, value, deal_key: int | None, line_id: int | None,
                    reason: str | None) -> dict:
    """Give a value to one line, to a whole deal, or to every line with the same trouble (reason; without one: blank)."""
    load = await _load(db, load_id, "PENDING")
    if field not in fields_of(load["kind"]):
        _bad("That cannot be set here")
    try:
        value = clean(field, value)
    except ValueError as e:
        _bad(f"{NAMES[field]}: {e}")
    if line_id is None and deal_key is None and value is None:
        _bad(f"Give a {NAMES[field]}")
    changed: dict = {}  # what stays unread -> the lines; nearly always one group
    for r in await _lines(db, load_id):
        if line_id is not None:
            hit = r["id"] == line_id
        elif deal_key is not None:
            hit = r["deal_key"] == deal_key
        else:
            hit = r[field] is None and r["unread"].get(field) == reason and not r["left_out"]
        if hit:
            r["unread"].pop(field, None)
            changed.setdefault(json.dumps(r["unread"]) if r["unread"] else None, []).append(r["id"])
    if not changed:
        _bad("Nothing was changed. Refresh the page", 409)
    update = text(f"UPDATE deal_load_lines SET {field} = :v, unread = :u WHERE id IN :ids").bindparams(
        bindparam("ids", expanding=True))
    for unread, ids in changed.items():
        await db.execute(update, {"v": value, "u": unread, "ids": ids})
    await db.commit()
    return await get_load(db, load_id)


async def leave_out(db: AsyncSession, load_id: int, deal_key: int, left_out: bool) -> dict:
    await _load(db, load_id, "PENDING")
    await db.execute(text("UPDATE deal_load_lines SET left_out = :v WHERE load_id = :id AND deal_key = :k"),
                     {"v": int(left_out), "id": load_id, "k": deal_key})
    await db.commit()
    return await get_load(db, load_id)


def _json_of(table_columns: list[str]) -> str:
    """JSON_OBJECT over a book row, for the history of many rows in one statement."""
    return "JSON_OBJECT(" + ", ".join(f"'{c}', t.{c}" for c in table_columns) + ")"


async def _history(db: AsyncSession, book: str, load_id: int, action: str, who: str) -> None:
    table = "dam_purchases" if book == "DAM" else "hedge_book"
    columns = list((await db.execute(text(f"SELECT * FROM {table} LIMIT 0"))).keys())
    side = "after_json" if action == "ADDED" else "before_json"
    await db.execute(text(
        f"INSERT INTO deal_history (book, row_id, deal_number, action, {side}, load_id, who) "
        f"SELECT :book, t.id, t.deal_number, :action, {_json_of(columns)}, t.load_id, :who FROM {table} t WHERE t.load_id = :id"),
        {"book": book, "action": action, "who": who, "id": load_id})


async def approve(db: AsyncSession, load_id: int, who: str) -> dict:
    """Write the deals. Checked again here: Hedging or DAM may have changed since the page was opened."""
    load = await _load(db, load_id, "PENDING")
    checked = await _checked(db, load)
    if checked["problems"]:
        _bad("Not approved. " + checked["problems"][0]["message"], 409)
    lines = [r for r in checked["lines"] if not r["left_out"]]
    try:
        if load["kind"] == "HOURLY":
            book = "DAM"
            await db.execute(text(
                "INSERT INTO dam_purchases (oper_date, hour_ending, zone, location, volume_mw, dam_price, deal_number, "
                "counterparty, buy_sell, source, sleeve_fee, load_id) VALUES (:oper_date, :hour_ending, :zone, :location, :volume_mw, "
                ":price, :deal_number, :counterparty, :buy_sell, 'MANUAL', :sleeve_fee, :load_id)"),
                [{**{f: r[f] for f in HOUR_FIELDS}, "zone": LOCATION_TO_ZONE[r["location"]], "load_id": load_id} for r in lines])
        else:
            book = "HEDGE"
            await db.execute(text(
                f"INSERT INTO hedge_book ({', '.join(BLOCK_FIELDS)}, zone, load_id) "
                f"VALUES ({', '.join(':' + f for f in BLOCK_FIELDS)}, :zone, :load_id)"),
                [{**{f: r[f] for f in BLOCK_FIELDS}, "price": price_of(r), "instrument_type": r["instrument_type"] or "FIXED",
                  "source": r["source"] or "BILATERAL", "zone": LOCATION_TO_ZONE[r["location"]], "load_id": load_id} for r in lines])
        await _history(db, book, load_id, "ADDED", who)
        await db.execute(text("UPDATE deal_loads SET status = 'APPROVED', decided_by = :w, decided_at = NOW() WHERE id = :id"),
                         {"w": who, "id": load_id})
        await db.commit()
    except IntegrityError:
        await db.rollback()
        _bad("Not approved: one of these deals was entered by someone else just now. Refresh the page", 409)
    return await get_load(db, load_id)


async def decline(db: AsyncSession, load_id: int, who: str) -> dict:
    await _load(db, load_id, "PENDING")
    await db.execute(text("UPDATE deal_loads SET status = 'DECLINED', decided_by = :w, decided_at = NOW() WHERE id = :id"),
                     {"w": who, "id": load_id})
    await db.commit()
    return await get_load(db, load_id)


async def undo(db: AsyncSession, load_id: int, who: str) -> dict:
    """Take every deal of this load out again, also those changed by hand since. The history keeps them as they were."""
    load = await _load(db, load_id, "APPROVED")
    book = "DAM" if load["kind"] == "HOURLY" else "HEDGE"
    await _history(db, book, load_id, "UNDONE", who)
    await db.execute(text(f"DELETE FROM {'dam_purchases' if book == 'DAM' else 'hedge_book'} WHERE load_id = :id"), {"id": load_id})
    await db.execute(text("UPDATE deal_loads SET status = 'UNDONE', undone_by = :w, undone_at = NOW() WHERE id = :id"),
                     {"w": who, "id": load_id})
    await db.commit()
    return await get_load(db, load_id)
