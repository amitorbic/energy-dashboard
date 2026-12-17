"""
Daily pull of ERCOT's by-model load forecast (NP3-565-CD) into ercot_lfc_model.

Takes the last publication posted before 7 AM Central today (the newest one if none
was posted today). One publication per run; a publication already stored is skipped.

    python pull_ercot_model_forecast.py
"""
import datetime as dt
import os
import urllib.parse

import pymysql
from dotenv import load_dotenv

from utils.ercot_api import ErcotSession, central_today

REPORT = "np3-565-cd"
# table column -> CSV header (lower case, punctuation removed)
COLUMNS = {
    "coast": "coast", "east": "east", "far_west": "farwest", "north": "north",
    "north_central": "northcentral", "south_central": "southcentral",
    "southern": "southern", "west": "west",
}


def choose(documents: list[tuple[str, int]], today: dt.date) -> tuple[str, int]:
    """(posted, doc id): today's last pre-7 AM posting, else the newest one."""
    early = [d for d in documents if d[0][:10] == today.isoformat() and d[0][11:19] < "07:00:00"]
    return max(early or documents)


def parse(rows: list[dict], posted: str) -> list[tuple]:
    publish_date, publish_time = posted[:10], posted[11:19]
    out = []
    try:
        for row in rows:
            if row.get("dstflag") == "Y":
                continue
            raw = row["deliverydate"][:10]
            day = dt.datetime.strptime(raw, "%m/%d/%Y" if "/" in raw else "%Y-%m-%d").date()
            out.append((publish_date, publish_time, day, int(row["hourending"].split(":")[0]),
                        row["model"], int(row.get("inuseflag") == "Y"),
                        *[float(row[header]) for header in COLUMNS.values()]))
    except KeyError:
        raise SystemExit(f"ERROR: unexpected {REPORT} columns: {', '.join(rows[0])}")
    return out


def main():
    load_dotenv()
    session = ErcotSession()
    today = central_today()
    documents = session.documents(REPORT, (today - dt.timedelta(2)).isoformat())
    if not documents:
        raise SystemExit("ERROR: no publication in the last two days")
    posted, doc = choose(documents, today)

    conn = pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"), password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
        database=os.environ["DB_NAME"], autocommit=False,
    )
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM ercot_lfc_model WHERE publish_date = %s AND publish_time = %s",
                    (posted[:10], posted[11:19]))
        if cur.fetchone()[0]:
            print(f"publication {posted} already stored")
            return
        rows = session.rows(REPORT, doc)
        if rows is None:
            raise SystemExit(f"ERROR: could not download publication {posted}")
        values = parse(rows, posted)
        cur.executemany(
            "INSERT INTO ercot_lfc_model (publish_date, publish_time, delivery_date, hour_ending, "
            f"model, in_use, {', '.join(COLUMNS)}) VALUES ({', '.join(['%s'] * (6 + len(COLUMNS)))})",
            values,
        )
        conn.commit()
        print(f"publication {posted}: {len(values)} rows stored")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
