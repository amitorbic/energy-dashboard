"""
Daily refresh of each company's load shape and volume level from its own settled load.

Reads portfolio_load_with_losses and ercot_load_history; writes rep_load_shape and
rep_load_level (migration 057). One database is one company: a shape is only ever
built from, and written to, the same database.

    python refresh_company_shape.py                 # the database in DB_NAME
    python refresh_company_shape.py --all-tenants   # plus every active tenant database
    python refresh_company_shape.py --dry-run
"""
import argparse
import datetime as dt
import os
import urllib.parse
from collections import defaultdict

import pymysql
from dotenv import load_dotenv

from utils import company_shape as cs
from utils.zone_mapping import DB_COL_TO_ZONE, weather_to_load

REP_ID = "default"


def connect(db_name: str | None = None):
    return pymysql.connect(
        host=os.getenv("DB_HOST", "localhost"), port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"), password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
        database=db_name, autocommit=False,
    )


def tenant_dbs() -> list[str]:
    master = os.getenv("MASTER_DB_NAME", "orbic_master")
    try:
        conn = connect()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT db_name FROM `{master}`.reps WHERE status = 'active'")
                return [r[0] for r in cur.fetchall()]
        finally:
            conn.close()
    except pymysql.MySQLError as err:
        print(f"WARNING: could not list tenants from {master}: {err}")
        return []


def load_company(cur) -> dict:
    """{date: {zone: [24 MWh]}} from the latest settlement run of each day and zone."""
    cur.execute("SELECT MAX(oper_date) FROM portfolio_load_with_losses")
    last = cur.fetchone()[0]
    if last is None:
        return {}
    cur.execute(
        "SELECT oper_date, settlement_zone, settlement_run, interval_ending, mwh, loaded_at "
        "FROM portfolio_load_with_losses WHERE oper_date > %s",
        (last - dt.timedelta(days=cs.SHAPE_DAYS),),
    )
    runs = defaultdict(dict)    # (date, zone) -> run -> {interval: mwh}
    loaded = {}
    for d, zone, run, interval, mwh, at in cur.fetchall():
        runs[(d, zone)].setdefault(run, {})[interval] = float(mwh)
        loaded[(d, zone, run)] = max(at, loaded.get((d, zone, run), at))

    out = defaultdict(dict)
    for (d, zone), by_run in runs.items():
        run = max(by_run, key=lambda r: loaded[(d, zone, r)])
        intervals = by_run[run]
        if len(intervals) >= 96:
            out[d][zone] = [sum(intervals[h * 4 + q] for q in range(1, 5)) for h in range(24)]
    return dict(out)


def load_ercot(cur, first: dt.date, last: dt.date) -> dict:
    """{date: {zone: [24 MWh]}}; a day is kept only if a zone has all 24 hours."""
    cols = list(DB_COL_TO_ZONE)
    cur.execute(
        f"SELECT oper_date, hour_ending, {','.join(cols)} FROM ercot_load_history "
        "WHERE oper_date BETWEEN %s AND %s AND dst_flag IS NULL AND hour_ending BETWEEN 1 AND 24",
        (first, last),
    )
    raw = defaultdict(lambda: defaultdict(dict))   # date -> zone -> he -> mwh
    for d, he, *values in cur.fetchall():
        sums = defaultdict(float)
        for col, value in zip(cols, values):
            zone = weather_to_load(DB_COL_TO_ZONE[col])
            if zone and value is not None:
                sums[zone] += float(value)
        for zone, v in sums.items():
            raw[d][zone][int(he)] = v
    return {
        d: {z: [hours[h] for h in range(1, 25)] for z, hours in zones.items() if len(hours) == 24}
        for d, zones in raw.items()
    }


def refresh(db_name: str, dry_run: bool) -> bool:
    conn = connect(db_name)
    try:
        cur = conn.cursor()
        company = load_company(cur)
        if not company:
            print(f"{db_name}: no settled load; shape left unchanged")
            return True
        ercot = load_ercot(cur, min(company), max(company))
        usable = [d for d in company if d in ercot]
        if len(usable) < cs.MIN_SHAPE_DAYS:
            print(f"{db_name}: {len(usable)} usable days (need {cs.MIN_SHAPE_DAYS}); "
                  f"settled load to {max(company)}, ERCOT actual to {max(ercot, default=None)}; "
                  "shape left unchanged")
            return True

        share = cs.build_share(company, ercot)
        level, first, last, days = cs.fit_level(company, ercot, share)
        age = (dt.date.today() - last).days
        print(f"{db_name}: shape from {len(usable)} days; level from {first}..{last} "
              f"({', '.join(f'{z} {v:.3f}' for z, v in sorted(level.items()))})")
        if age > cs.LEVEL_MAX_AGE:
            print(f"{db_name}: WARNING newest usable day is {age} days old; the forecast will "
                  "ignore this level until newer settled load and ERCOT actuals are loaded")
        if dry_run:
            return True

        cur.execute("DELETE FROM rep_load_shape WHERE rep_id = %s", (REP_ID,))
        cur.executemany(
            "INSERT INTO rep_load_shape (rep_id, zone, month, day_of_week, hour_ending, "
            "avg_share, sample_count, built_from, built_to) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [(REP_ID, z, m, w, he, round(v, 10), n, min(usable), max(usable))
             for (z, m, w, he), (v, n) in share.items()],
        )
        cur.execute("DELETE FROM rep_load_level WHERE rep_id = %s", (REP_ID,))
        cur.executemany(
            "INSERT INTO rep_load_level (rep_id, zone, level, window_from, window_to, days_used) "
            "VALUES (%s,%s,%s,%s,%s,%s)",
            [(REP_ID, z, round(v, 6), first, last, days) for z, v in level.items()],
        )
        conn.commit()
        return True
    except pymysql.MySQLError as err:
        conn.rollback()
        print(f"{db_name}: FAILED {err}")
        return False
    finally:
        conn.close()


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all-tenants", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    names = [os.environ["DB_NAME"]]
    if a.all_tenants:
        names += [n for n in tenant_dbs() if n not in names]
    results = [refresh(n, a.dry_run) for n in names]
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
