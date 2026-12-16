"""
Daily pull of ERCOT actual system load by weather zone (NP6-345-CD) into ercot_load_history.

Only days that are not in the table yet are added; existing rows are never changed.

    python pull_ercot_actuals.py                     # from the day after the newest row
    python pull_ercot_actuals.py --from 2026-04-01
"""
import argparse
import datetime as dt
import os
import urllib.parse

import pymysql
from dotenv import load_dotenv

from utils.ercot_api import ErcotSession

REPORT = "np6-345-cd"
# table column -> accepted CSV header (lower case, punctuation removed)
COLUMNS = {
    "coast": ("coast",), "east": ("east",), "far_west": ("farwest", "fwest"), "north": ("north",),
    "north_central": ("northc", "northcentral", "ncent"),
    "south_central": ("southc", "southcentral", "scent"),
    "southern": ("southern", "south"), "west": ("west",), "ercot_total": ("total", "ercot"),
}
DAY_KEYS = ("operday", "oprday", "operatingday")


def pick(row: dict, names: tuple):
    for name in names:
        if name in row:
            return row[name]
    raise SystemExit(f"ERROR: unexpected {REPORT} columns: {', '.join(row)}")


def parse(rows: list[dict]) -> dict:
    """{date: [(hour_ending, dst_flag, coast, ..., ercot_total)]}"""
    out = {}
    for row in rows:
        raw = pick(row, DAY_KEYS)[:10]
        day = dt.datetime.strptime(raw, "%m/%d/%Y" if "/" in raw else "%Y-%m-%d").date()
        dst = "Y" if row.get("dstflag") == "Y" else None
        values = [float(pick(row, names).replace(",", "") or 0) for names in COLUMNS.values()]
        out.setdefault(day, []).append((int(pick(row, ("hourending",)).split(":")[0]), dst, *values))
    return out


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
    try:
        cur = conn.cursor()
        cur.execute("SELECT MAX(oper_date) FROM ercot_load_history")
        newest = cur.fetchone()[0]
        start = a.start or (newest + dt.timedelta(1) if newest else dt.date.today() - dt.timedelta(400))
        cur.execute("SELECT DISTINCT oper_date FROM ercot_load_history WHERE oper_date >= %s", (start,))
        have = {r[0] for r in cur.fetchall()}

        session = ErcotSession()
        added = failed = 0
        # a file is posted the day after the day it covers
        for posted, doc in session.documents(REPORT, (start + dt.timedelta(1)).isoformat()):
            covers = dt.date.fromisoformat(posted[:10]) - dt.timedelta(1)
            if covers in have:
                continue
            rows = session.rows(REPORT, doc)
            if rows is None:
                failed += 1
                continue
            for day, hours in parse(rows).items():
                if day in have or day < start or len(hours) < 23:
                    continue
                cur.executemany(
                    f"INSERT INTO ercot_load_history (oper_date, hour_ending, dst_flag, "
                    f"{', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * (3 + len(COLUMNS)))})",
                    [(day, *h) for h in hours],
                )
                have.add(day)
                added += 1
            conn.commit()

        cur.execute("SELECT MAX(oper_date) FROM ercot_load_history")
        print(f"days added: {added}, files failed: {failed}, newest day: {cur.fetchone()[0]}")
        if failed:
            raise SystemExit(1)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
