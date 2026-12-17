"""
Pull ERCOT's Seven-Day Load Forecast by Weather Zone (NP3-561-CD) into
ercot_lfc_history through the ERCOT Public API. Replaces the browser-and-proxy
scraper (scraper_ercot_lfc.py).

    python pull_ercot_weather_forecast.py                     # newest publication
    python pull_ercot_weather_forecast.py --from 2026-08-27   # fill a gap: one per day

A publication already stored is skipped.
"""
import argparse
import datetime as dt
import os
import urllib.parse

import pymysql
from dotenv import load_dotenv

from utils.ercot_api import ErcotSession
from utils.trigger_reference_sync import trigger_incremental_sync

REPORT = "np3-561-cd"
# table column -> CSV headers it may arrive under (lower case, punctuation removed)
COLUMNS = {
    "coast": ("coast",), "east": ("east",), "far_west": ("farwest",), "north": ("north",),
    "north_central": ("northcentral",), "south_central": ("southcentral",),
    "southern": ("southern",), "west": ("west",), "system_total": ("systemtotal", "total"),
}


def choose(documents: list[tuple[str, int]], backfill: bool) -> list[tuple[str, int]]:
    """Newest publication; for a gap fill, each day's last one posted before 7 AM
    (the day's first if none was)."""
    if not backfill:
        return documents[-1:]
    days: dict[str, list] = {}
    for document in sorted(documents):
        days.setdefault(document[0][:10], []).append(document)
    out = []
    for day in sorted(days):
        early = [d for d in days[day] if d[0][11:19] < "07:00:00"]
        out.append(early[-1] if early else days[day][0])
    return out


def parse(rows: list[dict], posted: str) -> list[tuple]:
    publish_date, publish_time = posted[:10], posted[11:19]
    out = []
    try:
        for row in rows:
            raw = row["deliverydate"][:10]
            day = dt.datetime.strptime(raw, "%m/%d/%Y" if "/" in raw else "%Y-%m-%d").date()
            values = [float(next(row[h] for h in headers if h in row)) for headers in COLUMNS.values()]
            out.append((publish_date, publish_time, day, int(row["hourending"].split(":")[0]),
                        row.get("dstflag", "N"), *values))
    except (KeyError, StopIteration):
        raise SystemExit(f"ERROR: unexpected {REPORT} columns: {', '.join(rows[0])}")
    return out


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--from", dest="start", help="YYYY-MM-DD: fill one publication per day from here")
    start = args.parse_args().start

    load_dotenv()
    session = ErcotSession()
    since = start or (dt.date.today() - dt.timedelta(2)).isoformat()
    documents = session.documents(REPORT, since)
    if not documents:
        raise SystemExit(f"ERROR: no publication posted since {since}")

    conn = pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"), password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
        database=os.environ["DB_NAME"], autocommit=False,
    )
    stored = failed = 0
    try:
        cur = conn.cursor()
        for posted, doc in choose(documents, bool(start)):
            cur.execute("SELECT COUNT(*) FROM ercot_lfc_history WHERE publish_date = %s AND publish_time = %s",
                        (posted[:10], posted[11:19]))
            if cur.fetchone()[0]:
                print(f"publication {posted} already stored")
                continue
            rows = session.rows(REPORT, doc)
            if not rows:
                print(f"publication {posted}: could not download")
                failed += 1
                continue
            values = parse(rows, posted)
            cur.executemany(
                "INSERT IGNORE INTO ercot_lfc_history (publish_date, publish_time, delivery_date, "
                f"hour_ending, dst_flag, {', '.join(COLUMNS)}) "
                f"VALUES ({', '.join(['%s'] * (5 + len(COLUMNS)))})",
                values,
            )
            conn.commit()
            stored += 1
            print(f"publication {posted}: {len(values)} rows stored")
    finally:
        conn.close()

    if stored:
        trigger_incremental_sync(["ercot_lfc_history"])
    if failed:
        raise SystemExit(f"ERROR: {failed} publication(s) could not be downloaded; run again")


if __name__ == "__main__":
    main()
