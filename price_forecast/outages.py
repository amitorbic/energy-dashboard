"""
ERCOT's hourly list of plant capacity on outage for the next seven days (NP3-233-CD).

    python outages.py fetch    downloads the last file before 9:00 AM Central of each day to data/raw/
    python outages.py table    writes data/outages.csv: next-day outage MW per hour, by kind and zone

Kinds: plants = all capacity except wind, solar and new equipment, green = wind and solar,
new = equipment not yet running. Early files give one statewide figure and no zones.
"""
import io
import re
import sys
import zipfile

import pandas as pd

import fetch_wind_solar as fetcher

DATA = fetcher.HERE / "data"
KINDS = {"TOTALRESOURCEMW": "plants", "TOTALIRRMW": "green", "TOTALNEWEQUIPRESOURCEMW": "new"}


def table():
    frames, posts, layouts = [], [], {}
    for path in sorted((DATA / "raw").glob("outage_*_*.zip")):
        with zipfile.ZipFile(path) as outer:
            for member in outer.namelist():
                raw = outer.read(member)
                if raw[:2] == b"PK":
                    inner = zipfile.ZipFile(io.BytesIO(raw))
                    member = inner.namelist()[0]
                    raw = inner.read(member)
                stamp = re.search(r"\.(20\d{6})\.(\d{6})", member)
                posted = pd.to_datetime(stamp[1] + stamp[2], format="%Y%m%d%H%M%S")
                t = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig", dtype={"HourEnding": str})
                t.columns = [c.strip().upper() for c in t.columns]
                layouts.setdefault(tuple(t.columns), posted.date())
                t["date"] = pd.to_datetime(t["DATE"], format="%m/%d/%Y")
                t = t[t["date"] == posted.normalize() + pd.Timedelta(days=1)]
                out = pd.DataFrame({"date": t["date"], "he": t["HOURENDING"].str[:2].astype(int)})
                for column, kind in KINDS.items():
                    parts = [c for c in t if c.startswith(column)]
                    if parts:
                        out[f"out_{kind}"] = t[parts].sum(axis=1, min_count=len(parts))
                    if kind == "plants":
                        for c in parts:
                            if "ZONE" in c:
                                out[f"out_plants_{c.split('ZONE')[1].lower()}"] = t[c]
                frames.append(out.drop_duplicates(["date", "he"]))
                posts.append(posted)
    result = pd.concat(frames).set_index(["date", "he"]).sort_index()
    posts = pd.Series(posts)
    days = posts.dt.normalize()
    print(f"{len(posts)} files, missing days:", [str(d.date()) for d in pd.date_range(days.min(), days.max()).difference(days)])
    print("posted at hour:", posts.dt.hour.value_counts().to_dict(), "| same day twice:", int(days.duplicated().sum()),
          "| same hour twice:", int(result.index.duplicated().sum()))
    print("days not 24 hours:", int((result.groupby(level="date").size() != 24).sum()))
    for columns, first in layouts.items():
        print("layout from", first, len(columns), "columns")
    print(result.groupby(result.index.get_level_values("date").year).mean().round(0).to_string())
    result.to_csv(DATA / "outages.csv")
    print(f"wrote {len(result):,} hours")


if __name__ == "__main__":
    if sys.argv[1:2] == ["table"]:
        table()
    elif sys.argv[1:2] == ["fetch"]:
        sys.argv.pop(1)
        fetcher.REPORTS = {"outage": "np3-233-cd"}
        fetcher.main()
    else:
        raise SystemExit(__doc__)
