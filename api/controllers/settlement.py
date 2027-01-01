"""
Portfolio > Shadow Settlement: ERCOT settlement files in, charges out.

A settlement extract is a ZIP of CSVs with no column names. Each family of files (LLSOUTPUT,
RTMOUTPUT ...) has a HEADER file that names the items and an INTERVAL (or SCALAR) file with their
values. The HEADER decides what is loaded: an item never seen before becomes a new code by itself.
"""
import asyncio
import csv
import io
import json
import re
import zipfile
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.settlement_formulas import Formula, FormulaError, MissingData, calculate_day, code_regex, in_effect
from controllers.settlement_supply import SUPPLY_NAMES, load_supply

INNER_NAME = re.compile(
    r"(?:(\d+)-)?([A-Z]+?)(HEADER|INTERVAL|SCALAR|STATUS)_([A-Z]+)_\w+?\((\d{8})_(\w+)\)\.csv", re.IGNORECASE)
DAY_SECONDS = (82800, 86400, 90000)  # 23, 24 and 25 hour days
MAX_UNZIPPED = 400 * 1024 * 1024
INSERT_ROWS = 500
# The Actual load tables the Position page reads, and the ERCOT items that fill them (as in process_settlement.py).
ACTUAL_LOAD = {"with_losses": ("portfolio_load_with_losses", "POSTEDAML_*_LZ_*"),
               "without_losses": ("portfolio_load_unadjusted", "LSEGUNADJ_*_LZ_*")}
ACTUAL_RUN = {"RTM_INITIAL1": "RTM_INITIAL"}  # the Position page's name for ERCOT's first run
ZONE = re.compile(r"_LZ_([A-Z]+)")
DAY_AHEAD_FAMILY = "DAMOUTPUT"  # comes only in the day-ahead files, which have a run of their own (DAM1 ...)


class FileProblem(ValueError):
    """The file is not what it should be; the text is shown to the user."""


# ── Reading a file ───────────────────────────────────────────────────────────

def _time(value: str) -> datetime:
    return datetime.strptime(value.strip(), "%m/%d/%Y %H:%M:%S")


def _json_number(value: str) -> str:
    """ERCOT's digits kept as they are: '-.0125' -> '-0.0125'."""
    value = value.strip()
    float(value)
    sign, digits = ("-", value[1:]) if value.startswith("-") else ("", value.lstrip("+"))
    if digits.startswith("."):
        digits = "0" + digits
    number = sign + digits.replace(".e", ".0e").replace(".E", ".0E")
    number += "0" if number.endswith(".") else ""
    json.loads(number)  # refuses nan, inf and anything else JSON cannot hold
    return number


def _interval_row(row: list[str]) -> dict:
    """Two layouts exist (MKTINPUT has two columns fewer); the counts say which one this is."""
    for count_at, seconds_at in ((15, 6), (13, 4)):
        try:
            count, seconds = int(row[count_at]), int(row[seconds_at])
        except (ValueError, IndexError):
            continue
        values = row[count_at + 1:count_at + 1 + count]
        if count * seconds in DAY_SECONDS and len(values) == count and all(v.strip() for v in values):
            return {"seconds": seconds, "uom": row[seconds_at + 1].strip() or None,
                    "values": "[" + ",".join(map(_json_number, values)) + "]", "count": count,
                    "start": _time(row[2]), "stop": _time(row[3])}
    raise ValueError("interval count and values do not agree")


def _scalar_row(row: list[str]) -> tuple[str, dict]:
    """MKTINPUT scalars start with the item number, output scalars with the row number."""
    if "/" in row[1]:
        ercot_id, times, uom, value = row[0], row[1:3], row[3], row[5]
    else:
        ercot_id, times, uom, value = row[1], row[2:4], row[6], row[8]
    return ercot_id, {"seconds": None, "uom": uom.strip() or None, "values": f"[{_json_number(value)}]", "count": 1,
                      "start": _time(times[0]), "stop": _time(times[1])}


def read_extract(content: bytes) -> dict:
    """One ERCOT ZIP -> its day, run, codes and values. Nothing is skipped without being listed."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise FileProblem("This is not a ZIP file.") from None
    if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED:
        raise FileProblem("This ZIP is too large to open.")

    parts: dict[str, dict[str, list[list[str]]]] = defaultdict(dict)
    keys, unknown = set(), []
    for info in archive.infolist():
        if info.is_dir():
            continue
        base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
        m = INNER_NAME.fullmatch(base)
        if not m:
            unknown.append(base)
            continue
        duns, family, kind, file_set, day, run = m.groups()
        try:
            rows = list(csv.reader(io.StringIO(archive.read(info).decode("latin-1"))))
        except (RuntimeError, zipfile.BadZipFile, NotImplementedError):
            raise FileProblem(f"{base} could not be opened.") from None
        parts[family.upper()][kind.upper()] = [r for r in rows if r]
        keys.add((duns or "", file_set.upper(), day, run.upper()))
    if not parts:
        raise FileProblem("No ERCOT settlement files were found in this ZIP.")
    if len(keys) > 1:
        raise FileProblem("This ZIP holds more than one day, run or company. Load ERCOT's own ZIPs one by one.")
    duns, file_set, day, run = keys.pop()
    oper_date = datetime.strptime(day, "%Y%m%d").date()

    records = []
    for family, kinds in parts.items():
        name_at = 11 if family.startswith("LLS") else 1
        headers = {}
        for n, row in enumerate(kinds.get("HEADER", []), 1):
            code = row[name_at].strip() if len(row) > name_at else ""
            if not row[0].strip().isdigit() or not re.search("[A-Za-z]", code):
                raise FileProblem(f"{family} header line {n} is not in ERCOT's known layout. Nothing was loaded.")
            headers[row[0].strip()] = (code, ",".join(row))
        status = {r[0]: "".join(r[3:]).strip() for r in kinds.get("STATUS", [])}
        for kind in ("INTERVAL", "SCALAR"):
            for n, row in enumerate(kinds.get(kind, []), 1):
                try:
                    if kind == "INTERVAL":
                        ercot_id, values = row[1], _interval_row(row)
                    else:
                        ercot_id, values = _scalar_row(row)
                except (ValueError, IndexError):
                    raise FileProblem(f"{family} {kind.lower()} line {n} is not in ERCOT's known layout. "
                                      "Nothing was loaded.") from None
                header = headers.get(ercot_id.strip())
                if header is None:
                    raise FileProblem(f"{family} {kind.lower()} line {n} has no matching header. Nothing was loaded.")
                records.append({"family": family, "ercot_id": int(ercot_id), "code": header[0], "header": header[1],
                                "status": status.get(row[0]) or None, **values})
    if not records:
        raise FileProblem("The files in this ZIP are empty.")
    if len({(r["family"], r["ercot_id"]) for r in records}) != len(records):
        raise FileProblem("An item appears twice for the same day. Nothing was loaded.")
    return {"duns": "" if file_set == "MODE" else duns, "file_set": file_set, "oper_date": oper_date, "run": run,
            "records": records, "not_read": unknown}


# ── Saving it ────────────────────────────────────────────────────────────────

async def _code_ids(db: AsyncSession, file_set: str) -> dict[tuple[str, int, str], int]:
    rows = await db.execute(text("SELECT id, family, ercot_id, code FROM settlement_codes WHERE file_set = :s"), {"s": file_set})
    return {(r.family, r.ercot_id, r.code): r.id for r in rows}


def load_by_zone(items: list[tuple[str, str]]) -> dict[str, list[Decimal]]:
    """(code, values) of one day -> MWh per zone and 15 minutes, every item of a zone added up."""
    zones: dict[str, list[Decimal]] = {}
    for code, values in items:
        zone, new = ZONE.search(code)[1], json.loads(values, parse_float=Decimal, parse_int=Decimal)
        zones[zone] = [a + b for a, b in zip(zones[zone], new, strict=True)] if zone in zones else new
    return zones


async def fill_actual_load(db: AsyncSession, day: date, run: str) -> dict[str, float]:
    """One loaded day and run into the Actual load, with and without losses, replacing that day and run.

    A file without load items (a day-ahead one) leaves the Actual load as it is. The caller commits.
    """
    filled = {}
    for kind, (table, pattern) in ACTUAL_LOAD.items():
        found = (await db.execute(text(
            "SELECT c.code, d.interval_values FROM settlement_data d JOIN settlement_codes c ON c.id = d.code_id "
            "WHERE d.oper_date = :day AND d.settlement_run = :run AND d.interval_seconds = 900 "
            "AND c.file_set = 'CODE' AND c.code LIKE :p"), {"day": day, "run": run, "p": _like(pattern)})).all()
        zones = await asyncio.to_thread(load_by_zone, [tuple(r) for r in found])
        if not zones:
            continue
        key = {"day": day, "run": ACTUAL_RUN.get(run, run)}
        await db.execute(text(f"DELETE FROM {table} WHERE oper_date = :day AND settlement_run = :run"), key)
        await db.execute(text(
            f"INSERT INTO {table} (oper_date, interval_ending, settlement_zone, mwh, settlement_run) "
            "VALUES (:day, :n, :zone, :mwh, :run)"),
            [{**key, "n": n, "zone": zone, "mwh": mwh} for zone, values in zones.items() for n, mwh in enumerate(values, 1)])
        filled[kind] = float(sum(map(sum, zones.values())))
    return filled


async def load_file(db: AsyncSession, name: str, content: bytes) -> dict:
    """Load one ZIP. The same day and run loaded again replaces what was there, all or nothing."""
    try:
        x = await asyncio.to_thread(read_extract, content)
    except FileProblem as e:
        raise HTTPException(422, str(e)) from None
    day, records = x["oper_date"], x["records"]
    key = {"day": day, "run": x["run"], "duns": x["duns"], "s": x["file_set"]}

    ids = await _code_ids(db, x["file_set"])
    new = [r for r in records if (r["family"], r["ercot_id"], r["code"]) not in ids]
    if new:
        await db.execute(text(
            "INSERT IGNORE INTO settlement_codes (file_set, family, ercot_id, code, header_row, first_seen, last_seen) "
            "VALUES (:s, :family, :ercot_id, :code, :header, :day, :day)"),
            [{"s": x["file_set"], "day": day, **{k: r[k] for k in ("family", "ercot_id", "code", "header")}} for r in new])
        ids = await _code_ids(db, x["file_set"])

    replaced = (await db.execute(text(
        "DELETE d FROM settlement_data d JOIN settlement_codes c ON c.id = d.code_id "
        "WHERE d.oper_date = :day AND d.settlement_run = :run AND d.duns = :duns AND c.file_set = :s"), key)).rowcount
    insert = text(
        "INSERT INTO settlement_data (code_id, oper_date, settlement_run, duns, start_time, stop_time, interval_seconds, "
        "interval_count, uom, interval_values, status, source_file) "
        "VALUES (:code_id, :day, :run, :duns, :start, :stop, :seconds, :count, :uom, :values, :status, :file)")
    fields = ("start", "stop", "seconds", "count", "uom", "values", "status")
    rows = [{"code_id": ids[(r["family"], r["ercot_id"], r["code"])], "day": day, "run": x["run"], "duns": x["duns"],
             "file": name[:255], **{k: r[k] for k in fields}} for r in records]
    for i in range(0, len(rows), INSERT_ROWS):
        await db.execute(insert, rows[i:i + INSERT_ROWS])
    await db.execute(text(
        "UPDATE settlement_codes c JOIN settlement_data d ON d.code_id = c.id "
        "SET c.first_seen = LEAST(c.first_seen, :day), c.last_seen = GREATEST(c.last_seen, :day) "
        "WHERE d.oper_date = :day AND d.settlement_run = :run AND d.duns = :duns AND c.file_set = :s "
        "AND (c.first_seen > :day OR c.last_seen < :day)"), key)
    actual = await fill_actual_load(db, day, x["run"]) if x["file_set"] == "CODE" else {}
    await db.commit()
    return {"file": name, "date": day.isoformat(), "run": x["run"], "own": x["file_set"] == "CODE", "items": len(rows),
            "new_codes": len(new), "replaced": bool(replaced), "not_read": x["not_read"], "actual_load": actual}


def _month(month: str) -> tuple[date, date]:
    try:
        first = datetime.strptime(month, "%Y-%m").date()
    except ValueError:
        raise HTTPException(422, "The month must look like 2021-07.") from None
    return first, first.replace(day=monthrange(first.year, first.month)[1])


async def get_loaded(db: AsyncSession) -> list[dict]:
    """Per month and run: which days are here for our own load and for the market."""
    found: dict[tuple[str, str], dict[str, set[int]]] = defaultdict(lambda: {"own": set(), "market": set()})
    for r in await db.execute(text("SELECT DISTINCT oper_date, settlement_run, duns FROM settlement_data")):
        found[(f"{r.oper_date:%Y-%m}", r.settlement_run)]["own" if r.duns else "market"].add(r.oper_date.day)
    out = []
    for (month, run), days in sorted(found.items(), key=lambda kv: (kv[0][0], kv[0][1]), reverse=True):
        every = set(range(1, _month(month)[1].day + 1))
        out.append({"month": month, "run": run, "days": len(every),
                    **{k: {"loaded": len(days[k]), "missing": sorted(every - days[k])} for k in ("own", "market")}})
    return out


async def remove_loaded(db: AsyncSession, month: str, run: str) -> dict:
    first, last = _month(month)
    n = (await db.execute(text("DELETE FROM settlement_data WHERE oper_date BETWEEN :a AND :b AND settlement_run = :r"),
                          {"a": first, "b": last, "r": run})).rowcount
    if not n:
        raise HTTPException(404, "Nothing is loaded for that month and run.")
    await db.commit()
    return {"removed": n}


# ── Codes and formulas ───────────────────────────────────────────────────────

def _like(pattern: str) -> str:
    return pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("*", "%")


async def get_codes(db: AsyncSession, search: str, limit: int = 200) -> dict:
    pattern = _like(search.strip()) if "*" in search else f"%{_like(search.strip())}%"
    where = "FROM settlement_codes WHERE code LIKE :p"
    total = (await db.execute(text(f"SELECT COUNT(*) {where}"), {"p": pattern})).scalar()
    rows = (await db.execute(text(
        f"SELECT code, file_set, family, first_seen, last_seen {where} ORDER BY code LIMIT :n"),
        {"p": pattern, "n": limit})).mappings().all()
    used = [code_regex(c) for r in await _formula_rows(db) for c in _codes_in(r["formula"])]
    return {"total": total, "codes": [{**r, "used": any(u.fullmatch(r["code"]) for u in used)} for r in rows]}


def _codes_in(source: str) -> list[str]:
    try:
        return Formula(source).codes
    except FormulaError:
        return []


async def _formula_rows(db: AsyncSession) -> list[dict]:
    rows = await db.execute(text(
        "SELECT id, name, description, unit, formula, month_total, effective_from, effective_to, sort_order "
        "FROM settlement_formulas ORDER BY sort_order, name, effective_from"))
    return [dict(r) for r in rows.mappings()]


get_formulas = _formula_rows


async def save_formula(db: AsyncSession, values: dict, user: str, formula_id: int | None = None) -> dict:
    values = {**values, "name": values["name"].strip()}
    if re.search(r"[\[\]{}]", values["name"]) or not values["name"]:
        raise HTTPException(422, "Give the formula a name without [ ] { }.")
    if values["effective_to"] and values["effective_to"] < values["effective_from"]:
        raise HTTPException(422, "The end date is before the start date.")
    if values["name"] in SUPPLY_NAMES.values():
        raise HTTPException(422, f"{values['name']} comes from Hedging and DAM. Use another name.")
    try:
        parsed = Formula(values["formula"])
    except FormulaError as e:
        raise HTTPException(422, str(e)) from None
    rows = await _formula_rows(db)
    old = next((r for r in rows if r["id"] == formula_id), None)
    if formula_id is not None and old is None:
        raise HTTPException(404, "That formula no longer exists.")
    others = [r for r in rows if r["id"] != formula_id]
    known = {r["name"] for r in others} | {values["name"], *SUPPLY_NAMES.values()}
    if missing := [n for n in parsed.names if n not in known]:
        raise HTTPException(422, f"There is no formula called {missing[0]}.")
    if values["name"] in parsed.names:
        raise HTTPException(422, "A formula cannot use itself.")
    if old and old["name"] != values["name"]:
        _refuse_if_used(others, old["name"])
    for r in others:
        if r["name"] == values["name"] and r["effective_from"] <= (values["effective_to"] or date.max) \
                and values["effective_from"] <= (r["effective_to"] or date.max):
            raise HTTPException(409, f"{r['name']} already has a formula for those dates. End that one first.")
    params = {**values, "user": user, "id": formula_id}
    if formula_id is None:
        await db.execute(text(
            "INSERT INTO settlement_formulas (name, description, unit, formula, month_total, effective_from, effective_to, "
            "sort_order, updated_by) VALUES (:name, :description, :unit, :formula, :month_total, :effective_from, "
            ":effective_to, :sort_order, :user)"), params)
    else:
        await db.execute(text(
            "UPDATE settlement_formulas SET name = :name, description = :description, unit = :unit, formula = :formula, "
            "month_total = :month_total, effective_from = :effective_from, effective_to = :effective_to, "
            "sort_order = :sort_order, updated_by = :user WHERE id = :id"), params)
    await db.commit()
    unseen = [c for c in dict.fromkeys(parsed.codes) if not (await db.execute(
        text("SELECT 1 FROM settlement_codes WHERE code LIKE :p LIMIT 1"), {"p": _like(c)})).first()]
    return {"saved": values["name"], "codes_not_seen": unseen}


def _refuse_if_used(rows: list[dict], name: str) -> None:
    if any(r["name"] == name for r in rows):
        return  # another dated version still carries the name
    for r in rows:
        if "{" + name + "}" in re.sub(r"\{\s*([^{}]*?)\s*\}", r"{\1}", r["formula"]):
            raise HTTPException(409, f"{r['name']} uses {name}. Change that formula first.")


async def delete_formula(db: AsyncSession, formula_id: int) -> dict:
    rows = await _formula_rows(db)
    old = next((r for r in rows if r["id"] == formula_id), None)
    if old is None:
        raise HTTPException(404, "That formula no longer exists.")
    _refuse_if_used([r for r in rows if r["id"] != formula_id], old["name"])
    await db.execute(text("DELETE FROM settlement_formulas WHERE id = :id"), {"id": formula_id})
    await db.commit()
    return {"deleted": old["name"]}


# ── Working out a month ──────────────────────────────────────────────────────

def summarise(rows: list[dict], items: dict[date, dict], given: dict[date, dict] | None = None) -> list[dict]:
    """The month figure and each day for every formula, from the loaded items by day."""
    parsed: dict[int, Formula | FormulaError] = {}
    for r in rows:
        try:
            parsed[r["id"]] = Formula(r["formula"])
        except FormulaError as e:
            parsed[r["id"]] = e
    out: dict[str, dict] = {}
    for day in sorted(items):
        active = in_effect(rows, day)
        results = calculate_day(day, {n: (r, parsed[r["id"]]) for n, r in active.items()
                                      if isinstance(parsed[r["id"]], Formula)}, items[day],
                                (given or {}).get(day))
        for name, r in active.items():
            o = out.setdefault(name, {"name": name, "unit": r["unit"], "month_total": r["month_total"],
                                      "description": r["description"], "days": [], "problem": None,
                                      "_sum": 0.0, "_n": 0})
            values = results.get(name, parsed[r["id"]])
            if isinstance(values, Exception) or not values:
                o["problem"] = o["problem"] or f"{day}: {values or 'none of the items it needs are loaded'}"
                o["days"].append({"date": day.isoformat(), "value": None})
                continue
            total = sum(values)
            o["_sum"] += total
            o["_n"] += len(values)
            o["days"].append({"date": day.isoformat(),
                              "value": total if r["month_total"] == "sum" else total / len(values)})
    for o in out.values():
        s, n = o.pop("_sum"), o.pop("_n")
        o["days_used"] = sum(d["value"] is not None for d in o["days"])
        o["value"] = None if not n else s if o["month_total"] == "sum" else s / n
    return list(out.values())


async def get_charges(db: AsyncSession, month: str, run: str) -> dict:
    return (await work_out(db, month, run))[0]


def latest_run(rows: list) -> list:
    """Day-ahead rows of one or more runs -> only the newest run of each day (DAM2 over DAM1)."""
    order = lambda run: (len(run), run)
    newest: dict[date, str] = {}
    for r in rows:
        newest[r.oper_date] = max(newest.get(r.oper_date, r.settlement_run), r.settlement_run, key=order)
    return [r for r in rows if r.settlement_run == newest[r.oper_date]]


async def work_out(db: AsyncSession, month: str, run: str) -> tuple[dict, dict]:
    """Every formula of the month, and the supply it was worked out with."""
    first, last = _month(month)
    supply = await load_supply(db, first, last)
    rows = await _formula_rows(db)
    patterns = {c for r in rows for c in _codes_in(r["formula"])}
    names: dict[int, str] = {}
    day_ahead: set[int] = set()
    for p in patterns:
        found = (await db.execute(text("SELECT id, code, family FROM settlement_codes WHERE code LIKE :p AND last_seen >= :a "
                                      "AND first_seen <= :b"), {"p": _like(p), "a": first, "b": last})).all()
        names.update({r.id: r.code for r in found})
        day_ahead.update(r.id for r in found if r.family == DAY_AHEAD_FAMILY)
    items: dict[date, dict[str, tuple[int | None, list[float]]]] = defaultdict(dict)
    # Days with files but none of the items still count, so a gap is shown and not hidden.
    for d in (await db.execute(text("SELECT DISTINCT oper_date FROM settlement_data WHERE oper_date BETWEEN :a AND :b "
                                    "AND settlement_run = :r"), {"a": first, "b": last, "r": run})).scalars():
        items[d] = {}
    query = text("SELECT code_id, oper_date, interval_seconds, interval_values, settlement_run FROM settlement_data "
                 "WHERE code_id IN :ids AND oper_date BETWEEN :a AND :b AND settlement_run LIKE :r"
                 ).bindparams(bindparam("ids", expanding=True))

    async def fetch(ids: list[int], runs: str) -> list:
        rows = []
        for i in range(0, len(ids), INSERT_ROWS):
            rows += (await db.execute(query, {"ids": ids[i:i + INSERT_ROWS], "a": first, "b": last, "r": runs})).all()
        return rows

    fetched = await fetch([i for i in names if i not in day_ahead], _like(run))
    # A real-time month also needs the day-ahead items; they are in files with a run of their own.
    ahead = await fetch(list(day_ahead), _like(run if run.startswith("DAM") else "DAM*"))
    fetched += [r for r in latest_run(ahead) if r.oper_date in items]

    def work() -> list[dict]:
        for code_id, day, seconds, values, _ in fetched:
            code, new = names[code_id], json.loads(values)
            if code in items[day]:  # the same item for two DUNS numbers of one REP
                new = [a + b for a, b in zip(items[day][code][1], new)]
            items[day][code] = (seconds, new)
        nothing = MissingData("there are no deals for this month in Hedging or DAM")
        return summarise(rows, items, {d: {n: by_day[d] if supply["trades"] else nothing
                                           for n, by_day in supply["series"].items()} for d in items})

    charges = await asyncio.to_thread(work)
    return {"month": month, "run": run, "days": last.day, "days_loaded": len(items), "charges": charges}, supply
