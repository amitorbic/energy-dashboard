"""
ERCOT load forecasts as they stood at 06:30 each morning, for the next delivery day.

Day-ahead offers close at 10:00 Central, so a forecast published at 06:30 on day D is what
a buyer really has when bidding for day D+1. Reads the daily files (ERCOT NP3-565-CD) and
writes data/load_forecast.csv: one row per delivery date and hour.

    python load_forecasts.py "C:/path/to/ERCOT Model Forecasts"
"""
import csv
import datetime as dt
import io
import re
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

OUT = Path(__file__).parent / "data" / "load_forecast.csv"
ZONES = ("Coast", "East", "FarWest", "North", "NorthCentral", "SouthCentral", "Southern", "West", "SystemTotal")


def read_day(path: Path) -> list[list]:
    """Average, lowest and highest of ERCOT's models for the day after publication."""
    published = dt.date.fromisoformat(re.search(r"(\d{4}-\d\d-\d\d)", path.name).group(1))
    target = published + dt.timedelta(1)
    wanted = target.strftime("%m/%d/%Y")
    hours: dict[int, dict[str, list[float]]] = {}
    with zipfile.ZipFile(path) as z:
        text = io.StringIO(z.read(z.namelist()[0]).decode("utf-8-sig"))
    for r in csv.DictReader(text):
        # the repeated autumn hour is skipped, as in the price tables
        if r["DeliveryDate"] != wanted or r["DSTFlag"] == "Y":
            continue
        hours.setdefault(int(r["HourEnding"].split(":")[0]), {})[r["Model"]] = [float(r[z_] or "nan") for z_ in ZONES]
    out = []
    for he, models in sorted(hours.items()):
        rows = [m for m in models.values() if m[-1] == m[-1] and m[-1] > 0]
        if not rows:
            continue
        mean = [round(sum(c) / len(c), 1) for c in zip(*rows)]
        totals = [m[-1] for m in rows]
        out.append([target.isoformat(), he, *mean, min(totals), max(totals)])
    return out


def main() -> None:
    files = sorted(Path(sys.argv[1]).glob("lfmod_*.zip"))
    if not files:
        raise SystemExit("ERROR: no forecast files found")
    OUT.parent.mkdir(exist_ok=True)
    with ProcessPoolExecutor(3) as pool, OUT.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "he", *("lf_" + z for z in ZONES), "lf_min", "lf_max"])
        n = 0
        for rows in pool.map(read_day, files, chunksize=50):
            w.writerows(rows)
            n += len(rows)
    print(f"{len(files)} files, {n} hours -> {OUT}")


if __name__ == "__main__":
    main()
