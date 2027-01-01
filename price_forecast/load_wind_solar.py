"""
Turn the downloaded wind and solar files (see fetch_wind_solar.py) into one table:
for each delivery date and hour, the forecast published before 9:00 AM the day before.

    python load_wind_solar.py      ->  data/wind_solar.csv
"""
import io
import re
import zipfile
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent / "data"
# column in ERCOT's file -> name here. STWPF / STPPF are ERCOT's most likely output.
WANTED = {"wind": {"STWPF_SYSTEM_WIDE": "wind", "STWPF_LZ_WEST": "wind_west",
                   "STWPF_LZ_SOUTH_HOUSTON": "wind_south", "STWPF_LZ_NORTH": "wind_north"},
          "solar": {"STPPF_SYSTEM_WIDE": "solar"}}


def read(name):
    """Next-day rows of every downloaded file; a day downloaded twice is read once."""
    frames, seen, notes = [], set(), []
    for path in sorted((DATA / "raw").glob(f"{name}_*_*.zip")):
        with zipfile.ZipFile(path) as outer:
            for member in outer.namelist():
                raw = outer.read(member)
                if raw[:2] == b"PK":
                    inner = zipfile.ZipFile(io.BytesIO(raw))
                    member = inner.namelist()[0]
                    raw = inner.read(member)
                stamp = re.search(r"\.(20\d{6})\.(\d{6})", member)
                posted = pd.to_datetime(stamp[1] + stamp[2], format="%Y%m%d%H%M%S")
                if posted.normalize() in seen:
                    continue
                seen.add(posted.normalize())
                t = pd.read_csv(io.BytesIO(raw), encoding="utf-8-sig")
                t.columns = [c.strip().upper() for c in t.columns]
                t["date"] = pd.to_datetime(t["DELIVERY_DATE"], format="%m/%d/%Y")
                t["he"] = t["HOUR_ENDING"].astype(str).str[:2].astype(int)
                notes.append((posted, t["date"].iloc[0], t["he"].iloc[0]))
                t = t[(t["date"] == posted.normalize() + pd.Timedelta(days=1)) & (t["DSTFLAG"].str.strip() == "N")]
                t = t[["date", "he", *WANTED[name]]].rename(columns=WANTED[name])
                if name == "solar" and posted.normalize() == pd.Timestamp("2022-07-01"):
                    # ERCOT's file that day gives four parts of the state per hour, not the total
                    t = t.groupby(["date", "he"], as_index=False).sum(min_count=4)
                frames.append(t)
    out = pd.concat(frames).set_index(["date", "he"]).sort_index()
    return out, pd.DataFrame(notes, columns=["posted", "first_date", "first_he"])


def main():
    parts = []
    for name in WANTED:
        t, notes = read(name)
        assert not t.index.duplicated().any(), f"{name}: the same hour appears twice"
        days = notes["posted"].dt.normalize()
        gaps = pd.date_range(days.min(), days.max()).difference(days)
        print(f"{name}: {len(notes)} files, {days.min().date()} to {days.max().date()}, {len(gaps)} days missing, "
              f"{len(t):,} hours, {int(t.isna().any(axis=1).sum())} hours with a blank")
        # each file starts 48 hours back, so its first hour shows which clock the post time is on
        print("  first hour in file minus post hour:",
              (notes["first_he"] - notes["posted"].dt.hour).value_counts().to_dict())
        print("  yearly average MW:", t[name].groupby(t.index.get_level_values("date").year).mean().round(0).to_dict())
        parts.append(t)
    table = parts[0].join(parts[1], how="outer")
    table.to_csv(DATA / "wind_solar.csv")
    print(f"wrote {len(table):,} hours")


if __name__ == "__main__":
    main()
