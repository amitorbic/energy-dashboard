"""
One-off load of ERCOT's yearly price files (the .zip files from ERCOT's website) into the
same three tables the daily pull fills:
  DAMLZHBSPP  day-ahead hourly prices       -> ercot_dam_settlement_prices
  RTMLZHBSPP  real-time 15 minute prices    -> ercot_rtm_settlement_prices
  DAMASMCPC   day-ahead ancillary prices    -> ercot_dam_capacity_prices

Only missing rows are added; existing rows are never changed, so it is safe to run twice.
The files stay where they are: nothing is copied into the project.

    python load_ercot_price_history.py "C:/path/to/Prices" --dry-run
    python load_ercot_price_history.py "C:/path/to/Prices" --only 2023
"""
import argparse
import csv
import datetime as dt
import glob
import io
import os
import re
import urllib.parse
import zipfile
from zoneinfo import ZoneInfo

import pymysql
from dotenv import load_dotenv

from pull_ercot_prices import POINTS, SERVICES, store

CHUNK = 20000
# file name part -> (name, table, key columns, row reader)
KINDS = {}


def to_date(value) -> str:
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    return dt.datetime.strptime(str(value).strip(), "%m/%d/%Y").date().isoformat()


def hour(value) -> int:
    return int(str(value).split(":")[0])


def sheets(path: str):
    """(header names, row) for every row of every sheet of one yearly zip."""
    z = zipfile.ZipFile(path)
    name = z.namelist()[0]
    data = z.read(name)
    if name.lower().endswith(".csv"):
        rows = csv.reader(io.StringIO(data.decode("utf-8-sig")))
        head = [h.strip() for h in next(rows)]
        for row in rows:
            if row:
                yield head, row
        return
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    for sheet in book.worksheets:
        sheet.reset_dimensions()    # ERCOT's files claim a wrong sheet size
        it = sheet.iter_rows(values_only=True)
        head = next(it, None)
        if head is None:
            continue
        head = [str(h).strip() for h in head]
        for row in it:
            if any(v is not None for v in row):
                yield head, row


def dam_rows(path: str) -> list[tuple]:
    out = []
    for head, row in sheets(path):
        r = dict(zip(head, row))
        if r["Settlement Point"] not in POINTS or r["Settlement Point Price"] in (None, ""):
            continue
        out.append((r["Repeated Hour Flag"] == "Y", to_date(r["Delivery Date"]), hour(r["Hour Ending"]),
                    r["Settlement Point"], round(float(r["Settlement Point Price"]), 4)))
    return finish(out)


def rtm_rows(path: str) -> list[tuple]:
    out = []
    for head, row in sheets(path):
        r = dict(zip(head, row))
        if r.get("Delivery Hour") in (None, "") or r.get("Delivery Interval") in (None, ""):
            continue    # a footnote line ERCOT left in some sheets
        if str(r["Settlement Point Type"]).endswith("EW") or r["Settlement Point Name"] not in POINTS:
            continue    # the energy weighted copy of each load zone is not what is stored
        minutes = (int(r["Delivery Hour"]) - 1) * 60 + int(r["Delivery Interval"]) * 15
        out.append((r["Repeated Hour Flag"] == "Y", to_date(r["Delivery Date"]),
                    f"{minutes // 60:02d}:{minutes % 60:02d}:00",
                    r["Settlement Point Name"], round(float(r["Settlement Point Price"]), 4)))
    return finish(out)


def mcpc_rows(path: str) -> list[tuple]:
    out = []
    for head, row in sheets(path):
        r = dict(zip(head, row))
        for service, stored in SERVICES.items():
            value = r.get(service)
            if value in (None, ""):
                continue    # ECRS is blank before it started in 2023
            out.append((r["Repeated Hour Flag"] == "Y", to_date(r["Delivery Date"]), hour(r["Hour Ending"]),
                        stored, round(float(value), 4)))
    return finish(out)


def finish(rows: list[tuple]) -> list[tuple]:
    """The repeated autumn hour has one key in these tables: the first occurrence goes first."""
    rows.sort(key=lambda r: r[0])
    return [r[1:] for r in rows]


KINDS = {
    "DAMLZHBSPP": ("day-ahead", "ercot_dam_settlement_prices", "hour_ending, settlement_point", dam_rows),
    "RTMLZHBSPP": ("real-time", "ercot_rtm_settlement_prices", "interval_ending, settlement_point", rtm_rows),
    "DAMASMCPC": ("ancillary", "ercot_dam_capacity_prices", "hour_ending, ancillary_service_type", mcpc_rows),
}


def find_files(folder: str, only: str | None, kind: str | None = None):
    for path in sorted(glob.glob(os.path.join(folder, "*.zip"))):
        m = re.search(r"\.(DAMLZHBSPP|RTMLZHBSPP|DAMASMCPC)_(\d{4})", os.path.basename(path))
        if m and (only is None or m.group(2) == only) and (kind is None or m.group(1) == kind):
            yield m.group(1), int(m.group(2)), path


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--only", help="a single year, e.g. 2023")
    ap.add_argument("--kind", choices=sorted(KINDS), help="one report only, e.g. RTMLZHBSPP")
    ap.add_argument("--no-sync", action="store_true",
                    help="do not copy the new rows to the company databases (run that sync by hand)")
    ap.add_argument("--dry-run", action="store_true", help="read the files and count, store nothing")
    a = ap.parse_args()

    files = list(find_files(a.folder, a.only, a.kind))
    if not files:
        raise SystemExit("ERROR: no price files found")
    conn = None
    if not a.dry_run:
        conn = pymysql.connect(
            host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")),
            user=os.getenv("DB_USER"), password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
            database=os.environ["DB_NAME"], autocommit=False)
    captured = dt.datetime.now(ZoneInfo("America/Chicago"))
    try:
        for kind, year, path in files:
            name, table, keys, reader = KINDS[kind]
            rows = reader(path)
            years = {r[0][:4] for r in rows}
            if years != {str(year)}:
                raise SystemExit(f"ERROR: {os.path.basename(path)} has dates outside {year}: {sorted(years)}")
            added = 0
            if conn:
                for i in range(0, len(rows), CHUNK):
                    added += store(conn, table, keys, rows[i:i + CHUNK], captured)
            print(f"{name} {year}: read {len(rows)}, added {added}", flush=True)
    finally:
        if conn:
            conn.close()
    if conn and not a.no_sync:
        from utils.trigger_reference_sync import trigger_incremental_sync
        trigger_incremental_sync(sorted({KINDS[k][1] for k, _, _ in files}))


if __name__ == "__main__":
    main()
