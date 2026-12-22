"""
Daily pull of ERCOT settlement prices into the three tables the price screens read:
  NP6-905-CD  real-time (15 minute) prices   -> ercot_rtm_settlement_prices
  NP4-190-CD  day-ahead hourly prices        -> ercot_dam_settlement_prices
  NP4-188-CD  day-ahead ancillary prices     -> ercot_dam_capacity_prices

Only missing rows are added; existing rows are never changed. Each run re-reads the last
few stored days, so a day that was only partly published gets completed later.

    python pull_ercot_prices.py                     # from shortly before the newest row
    python pull_ercot_prices.py --from 2026-04-01
"""
import argparse
import datetime as dt
import json
import os
import urllib.parse
from zoneinfo import ZoneInfo

import pymysql
from dotenv import load_dotenv

from utils.ercot_api import ErcotSession, central_today
from utils.trigger_reference_sync import trigger_incremental_sync

API = "https://api.ercot.com/api/public-reports/"
PAGE_SIZE = 50000
OVERLAP = dt.timedelta(3)
# The 15 points the price tables already hold (same list as scraper_ercot_market_prices.py)
POINTS = (
    "HB_BUSAVG", "HB_HOUSTON", "HB_HUBAVG", "HB_NORTH", "HB_PAN", "HB_SOUTH", "HB_WEST",
    "LZ_AEN", "LZ_CPS", "LZ_HOUSTON", "LZ_LCRA", "LZ_NORTH", "LZ_RAYBN", "LZ_SOUTH", "LZ_WEST",
)
# ERCOT API name -> name stored in ercot_dam_capacity_prices
SERVICES = {"REGUP": "REG-UP", "REGDN": "REG-DOWN", "RRS": "RRS", "NSPIN": "NON-SPIN", "ECRS": "ECRS"}


def rtm_row(row: dict):
    """(operating_date, interval_ending, settlement_point, price), or None to skip."""
    # load zones are listed twice; the "EW" (energy weighted) copy is not the price stored
    if str(row.get("settlementPointType", "")).endswith("EW"):
        return None
    minutes = (int(row["deliveryHour"]) - 1) * 60 + int(row["deliveryInterval"]) * 15
    return (row["deliveryDate"][:10], f"{minutes // 60:02d}:{minutes % 60:02d}:00",
            row["settlementPoint"], row["settlementPointPrice"])


def dam_row(row: dict):
    return (row["deliveryDate"][:10], int(str(row["hourEnding"]).split(":")[0]),
            row["settlementPoint"], row["settlementPointPrice"])


def mcpc_row(row: dict):
    name = SERVICES.get(row["ancillaryType"])
    if name is None:
        raise SystemExit(f"ERROR: unknown ancillary service from ERCOT: {row['ancillaryType']}")
    return (row["deliveryDate"][:10], int(str(row["hourEnding"]).split(":")[0]), name, row["MCPC"])


# name, table, its two key columns after operating_date, ERCOT path, one query per point?,
# row maker, how many days past today are already published
DATASETS = (
    ("real-time", "ercot_rtm_settlement_prices", "interval_ending, settlement_point",
     "np6-905-cd/spp_node_zone_hub", True, rtm_row, 0),
    ("day-ahead", "ercot_dam_settlement_prices", "hour_ending, settlement_point",
     "np4-190-cd/dam_stlmnt_pnt_prices", True, dam_row, 1),
    ("ancillary", "ercot_dam_capacity_prices", "hour_ending, ancillary_service_type",
     "np4-188-cd/dam_clear_price_for_cap", False, mcpc_row, 1),
)


def fetch(session, path: str, params: dict) -> list[dict]:
    """Every record of one API query, as {field name: value}."""
    out, page, pages = [], 1, 1
    while page <= pages:
        query = urllib.parse.urlencode({**params, "size": PAGE_SIZE, "page": page})
        raw = session.get(f"{API}{path}?{query}")
        if raw is None:
            raise SystemExit(f"ERROR: ERCOT did not answer for {path}; run again later")
        data = json.loads(raw)
        pages = data["_meta"].get("totalPages", 0)
        names = [f["name"] for f in data.get("fields", [])]
        out += [dict(zip(names, record)) for record in data.get("data", [])]
        page += 1
    return out


def collect(session, path: str, per_point: bool, make, start: dt.date, end: dt.date) -> list[tuple]:
    base = {"deliveryDateFrom": start.isoformat(), "deliveryDateTo": end.isoformat()}
    records = []
    for point in (POINTS if per_point else (None,)):
        records += fetch(session, path, {**base, "settlementPoint": point} if point else base)
    # The repeated autumn hour has one key in these tables: put the first occurrence first.
    records.sort(key=lambda r: bool(r.get("DSTFlag")))
    return [made for made in map(make, records) if made]


def store(conn, table: str, keys: str, rows: list[tuple], captured: dt.datetime) -> int:
    """Add the rows that are not there yet; returns how many were added."""
    if not rows:
        return 0
    stamp = (captured.date(), captured.strftime("%H:%M:%S"))
    added = conn.cursor().executemany(
        f"INSERT IGNORE INTO {table} (capture_date, capture_time, operating_date, {keys}, price) "
        f"VALUES (%s, %s, %s, %s, %s, %s)", [(*stamp, *row) for row in rows])
    conn.commit()
    return added or 0


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--from", dest="start", type=dt.date.fromisoformat)
    a = ap.parse_args()

    conn = pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"), password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
        database=os.environ["DB_NAME"], autocommit=False,
    )
    changed, failed = [], []
    try:
        cur = conn.cursor()
        session = ErcotSession()
        today = central_today()
        captured = dt.datetime.now(ZoneInfo("America/Chicago"))
        for name, table, keys, path, per_point, make, days_ahead in DATASETS:
            cur.execute(f"SELECT MAX(operating_date) FROM {table}")
            newest = cur.fetchone()[0]
            start = a.start or (newest - OVERLAP if newest else today - dt.timedelta(30))
            try:   # one report failing must not stop the others
                rows = collect(session, path, per_point, make, start, today + dt.timedelta(days_ahead))
                added = store(conn, table, keys, rows, captured)
            except SystemExit as err:
                print(f"{name}: {err}")
                failed.append(name)
                continue
            conn.commit()   # so the next read sees what is stored now
            cur.execute(f"SELECT MAX(operating_date) FROM {table}")
            print(f"{name}: read {len(rows)} from {start}, added {added}, newest day: {cur.fetchone()[0]}")
            if added:
                changed.append(table)
    finally:
        conn.close()

    if changed:
        trigger_incremental_sync(changed)
    if failed:
        raise SystemExit(f"ERROR: not updated: {', '.join(failed)}")


if __name__ == "__main__":
    main()
