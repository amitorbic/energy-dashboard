"""
Download ERCOT's wind (NP4-732-CD) and solar (NP4-737-CD) forecasts, one file per day.

For each day it takes the last file posted before 9:00 AM Central, which is before DAM offers
close at 10:00. Files are kept as zips in data/raw/, and nothing already there is fetched again
(ERCOT allows the same report to be downloaded only three times in 12 months).
Sign-in comes from api/.env. Requests go one at a time, under ERCOT's limit of 30 a minute.

    python fetch_wind_solar.py [--start 2017-06-30] [--end 2026-12-27]
"""
import argparse
import io
import json
import os
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
API = HERE.parent / "api"
RAW = HERE / "data" / "raw"
REPORTS = {"wind": "np4-732-cd", "solar": "np4-737-cd"}
BATCH = 500


def request(session, url, body=None):
    """One request at a time; waits and retries when ERCOT is busy or says to slow down."""
    for attempt in range(5):
        time.sleep(2.1)
        headers = session._headers()
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            with session.opener.open(urllib.request.Request(url, data=body, headers=headers), timeout=300) as r:
                return r.read()
        except (urllib.error.URLError, OSError) as err:
            code = getattr(err, "code", None)
            print(f"  retry {attempt + 1} ({code or type(err).__name__})", flush=True)
            if code in (401, 403):
                session.at = 0.0
            time.sleep(15 * (attempt + 1))
    raise SystemExit("ERROR: ERCOT did not answer; run again later, finished batches are kept")


def listing(session, archive, name, start, end):
    """Every CSV posted in the period: post time and document id. Finished months are remembered."""
    out = []
    for month in pd.period_range(start, end, freq="M"):
        saved = RAW / f"{name}_list_{month}.json"
        if saved.exists():
            out += json.loads(saved.read_text())
            continue
        found, page, pages = [], 1, 1
        while page <= pages:
            d = json.loads(request(session, f"{archive}{REPORTS[name]}?size=1000&page={page}"
                                            f"&postDatetimeFrom={month.start_time:%Y-%m-%d}T00:00:00"
                                            f"&postDatetimeTo={month.end_time:%Y-%m-%d}T23:59:59"))
            pages = d["_meta"]["totalPages"]
            found += [[a["postDatetime"], int(a["docId"])] for a in d.get("archives", [])
                      if "xml" not in a.get("friendlyName", "").lower()]
            page += 1
        if month.end_time < pd.Timestamp.now() - pd.Timedelta(days=2):
            saved.write_text(json.dumps(found))
        out += found
    return out


def choose(posts, start, end):
    """The last file posted before 9:00 AM on each day."""
    t = pd.DataFrame(posts, columns=["posted", "doc"])
    t["posted"] = pd.to_datetime(t["posted"], format="ISO8601")
    t = t[(t["posted"] >= start) & (t["posted"] < end + pd.Timedelta(days=1)) & (t["posted"].dt.hour < 9)]
    t = t.sort_values("posted")
    return t.groupby(t["posted"].dt.normalize()).tail(1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--start", default="2017-06-30")
    p.add_argument("--end", default=str(pd.Timestamp.now().date()))
    a = p.parse_args()
    start, end = pd.Timestamp(a.start), pd.Timestamp(a.end)
    load_dotenv(API / ".env", override=True)
    os.environ["PROXY_USER"] = os.environ["PROXY_PASS"] = ""   # direct, as the daily price pulls do
    sys.path.insert(0, str(API))
    from utils.ercot_api import ARCHIVE, ErcotSession
    session = ErcotSession()
    RAW.mkdir(parents=True, exist_ok=True)
    for name, report in REPORTS.items():
        want = choose(listing(session, ARCHIVE, name, start, end), start, end)
        days = pd.date_range(start, end)
        print(f"{name}: {len(want)} of {len(days)} days have a file before 9 AM", flush=True)
        done_file = RAW / f"{name}_done.json"
        done = set(json.loads(done_file.read_text())) if done_file.exists() else set()
        todo = [int(d) for d in want["doc"] if int(d) not in done]
        for i in range(0, len(todo), BATCH):
            ids = todo[i:i + BATCH]
            body = request(session, f"{ARCHIVE}{report}/download", json.dumps({"docIds": ids}).encode())
            n = len(zipfile.ZipFile(io.BytesIO(body)).namelist())
            (RAW / f"{name}_{ids[0]}_{len(ids)}.zip").write_bytes(body)
            if n != len(ids):
                raise SystemExit(f"ERROR: asked for {len(ids)} files, got {n}; batch kept for checking")
            done.update(ids)
            done_file.write_text(json.dumps(sorted(done)))
            print(f"{name}: {len(done)} files", flush=True)


if __name__ == "__main__":
    main()
