"""
ERCOT's DAM energy bought (NP4-192-CD) and sold (NP4-193-CD), one file per delivery day.

    python volumes.py fetch     download files not already in data/raw/ (needs api/.env sign-in)
    python volumes.py table     add them up per hour -> data/volumes.csv

ERCOT publishes these with the DAM result, so on the morning of day D the newest known volumes
are those for delivery day D, never D+1. dam_model.py uses them one day late for that reason.
ERCOT allows the same report only three downloads in 12 months: keep data/raw/.
"""
import io
import json
import re
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
RAW = HERE / "data" / "raw"
REPORTS = {"bought": "np4-192-cd", "sold": "np4-193-cd"}
START = "2017-06-01"
BATCH = 50      # the most ERCOT allows per request for these reports
HUBS = ("HB_NORTH", "HB_HOUSTON", "HB_SOUTH", "HB_WEST")


def fetch():
    import os
    from dotenv import load_dotenv
    from fetch_wind_solar import API, request
    load_dotenv(API / ".env", override=True)
    os.environ["PROXY_USER"] = os.environ["PROXY_PASS"] = ""   # direct, as the daily price pulls do
    sys.path.insert(0, str(API))
    from utils.ercot_api import ARCHIVE, ErcotSession
    session = ErcotSession()
    RAW.mkdir(parents=True, exist_ok=True)
    for name, report in REPORTS.items():
        docs, page, pages = [], 1, 1
        while page <= pages:
            d = json.loads(request(session, f"{ARCHIVE}{report}?size=1000&page={page}&postDatetimeFrom={START}T00:00:00"))
            pages = d["_meta"]["totalPages"]
            docs += [int(x["docId"]) for x in d["archives"] if "xml" not in x["friendlyName"].lower()]
            page += 1
        done_file = RAW / f"{name}_done.json"
        done = set(json.loads(done_file.read_text())) if done_file.exists() else set()
        todo = sorted(set(docs) - done)
        print(f"{name}: {len(docs)} files listed, {len(todo)} to fetch", flush=True)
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


def group(point):
    if point.startswith("HB_"):
        return "hub"
    return "zone" if point.startswith(("LZ_", "DC_")) else "plant"


def read_batch(job):
    name, path = job
    out = []
    with zipfile.ZipFile(path) as outer:
        for member in outer.namelist():
            raw = outer.read(member)
            if raw[:2] == b"PK":
                inner = zipfile.ZipFile(io.BytesIO(raw))
                member = inner.namelist()[0]
                raw = inner.read(member)
            stamp = re.search(r"\.(20\d{6})\.(\d{6})", member)
            t = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", header=0,
                            names=["date", "he", "point", "mw", "again"])
            t = t[t["again"].astype(str).str.strip() == "N"]
            t["he"] = t["he"].astype(str).str[:2].astype(int)
            t["group"] = t["point"].map(group)
            s = t.groupby(["date", "he", "group"])["mw"].sum().unstack(fill_value=0.0)
            s = s.reindex(columns=["hub", "zone", "plant"], fill_value=0.0)
            for h in HUBS:
                s[h] = t[t["point"] == h].groupby(["date", "he"])["mw"].sum()
            s["total"] = s["hub"] + s["zone"] + s["plant"]
            s["posted"] = pd.to_datetime(stamp[1] + stamp[2], format="%Y%m%d%H%M%S")
            s["doubles"] = int(t.duplicated(["date", "he", "point"]).sum())
            out.append(s.reset_index())
    return name, pd.concat(out)


def table():
    jobs = [(n, p) for n in REPORTS for p in sorted(RAW.glob(f"{n}_*_*.zip"))]
    parts = {n: [] for n in REPORTS}
    with ProcessPoolExecutor(3) as pool:
        for name, t in pool.map(read_batch, jobs):
            parts[name].append(t)
    joined = []
    for name, frames in parts.items():
        t = pd.concat(frames)
        t["date"] = pd.to_datetime(t["date"], format="%m/%d/%Y")
        late = t["posted"] >= t["date"] + pd.Timedelta(hours=10)
        days = t.drop_duplicates(["date", "posted"])
        # a day published again: keep the first one, which is what was known at the time
        t = t.sort_values("posted").drop_duplicates(["date", "he"], keep="first").set_index(["date", "he"]).sort_index()
        have = t.index.get_level_values("date").unique()
        gaps = pd.date_range(have.min(), have.max()).difference(have)
        per_day = t.groupby(level="date").size()
        print(f"{name}: {len(have)} days, {have.min().date()} to {have.max().date()}, missing {[str(g.date()) for g in gaps]}, "
              f"published twice {len(days) - len(have)}, rows too late to use {int(late.sum())}, "
              f"days not 24 hours {int((per_day != 24).sum())}, repeated points {int(t['doubles'].sum())}")
        print("  average MW a year:", t["total"].groupby(t.index.get_level_values("date").year).mean().round(0).to_dict())
        joined.append(t.drop(columns=["posted", "doubles"]).add_prefix(f"{name}_"))
    out = joined[0].join(joined[1], how="outer")
    out.to_csv(HERE / "data" / "volumes.csv")
    print(f"wrote {len(out):,} hours")


if __name__ == "__main__":
    {"fetch": fetch, "table": table}[sys.argv[1] if len(sys.argv) > 1 else "table"]()
