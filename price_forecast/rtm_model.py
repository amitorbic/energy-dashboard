"""
Real-time (RTM) hourly price forecast for one ERCOT hub or load zone.

Made at the same moment as the DAM forecast: the morning of day D for delivery day D+1, before
day-ahead offers close at 10:00 Central, so the two can be compared when deciding what to buy
day-ahead. It uses everything dam_model.py uses, plus RTM prices up to and including day D-1.
The hourly price is the average of the hour's four 15-minute prices.

    python rtm_model.py choose --point HB_NORTH      (compare settings on 2020-2022 only)
    python rtm_model.py backtest --point HB_NORTH
    python rtm_model.py forecast --point HB_NORTH --date 2026-12-16

Prices are read from the local database only and never changed.
"""
import argparse
import sys

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

import dam_model as dm


def read_hourly(point: str) -> pd.DataFrame:
    """RTM price per date (rows) and hour (columns 1-24). Hours missing any interval are left out."""
    conn = dm.connect()
    cur = conn.cursor()
    cur.execute("SELECT operating_date, TIME_TO_SEC(interval_ending), price FROM ercot_rtm_settlement_prices "
                "WHERE settlement_point = %s", (point,))
    r = pd.DataFrame(cur.fetchall(), columns=["date", "sec", "price"])
    conn.close()
    if r.empty:
        sys.exit(f"ERROR: no RTM prices for {point}")
    r["date"] = pd.to_datetime(r["date"])
    r["price"] = r["price"].astype(float)
    sec = r["sec"].astype(int)
    r["he"] = np.where(sec == 0, 24, -(-sec // 3600))    # 24:00 may be stored as 0:00
    g = r.groupby(["date", "he"])["price"].agg(["mean", "size"])
    return g.loc[g["size"] >= 4, "mean"].unstack().asfreq("D")


def build(point: str) -> pd.DataFrame:
    """dam_model's table with the RTM price as the target and past RTM prices added."""
    x = dm.build(point).rename(columns={"price": "dam_actual"})
    rtm = read_hourly(point)
    days = pd.date_range(rtm.index.min(), x.index.get_level_values("date").max())
    logr = dm.squash(rtm.ffill(axis=1).reindex(days))

    def by_hour(frame, name):
        return frame.rename_axis(index="date", columns="he").stack().rename(name)

    known = logr.shift(2)     # the last complete RTM day on the morning of day D is D-1
    cols = [by_hour(rtm, "price"), by_hour(known, "rtm_2"), by_hour(logr.shift(3), "rtm_3"),
            by_hour(logr.shift(7), "rtm_7"), by_hour(known.rolling(7, min_periods=5).mean(), "rtm_week"),
            by_hour(known.rolling(28, min_periods=20).mean(), "rtm_month")]
    dam = x["dam_actual"].unstack().reindex(days)
    gap = (logr - dm.squash(dam)).shift(2)
    cols += [by_hour(gap.rolling(7, min_periods=5).mean(), "rtm_dam_week"),
             by_hour(gap.rolling(28, min_periods=20).mean(), "rtm_dam_month")]
    x = x.join(cols, how="left")
    net = x["net_load"].unstack().asfreq("D")
    known_price = logr.reindex(index=net.index, columns=net.columns)
    # two days back is the latest RTM day, so move prices and net load on by one day together
    pattern = pattern_until(net.to_numpy(float), known_price.to_numpy(float))
    x = x.join(by_hour(pd.DataFrame(pattern, net.index, net.columns), "rtm_pattern"), how="left")
    x["rtm_max_2"] = logr.max(axis=1).shift(2).reindex(x.index.get_level_values("date")).to_numpy()
    return x


def pattern_until(net: np.ndarray, price: np.ndarray) -> np.ndarray:
    """dam_model.recent_pattern with the day before delivery hidden, as its RTM price is not known yet."""
    out = np.full(net.shape, np.nan)
    for t in range(15, len(net)):
        hidden = price[t - 14:t + 1].copy()
        hidden[-2:] = np.nan
        out[t] = dm.recent_pattern(net[t - 14:t + 1], hidden)[-1]
    return out


def features(x: pd.DataFrame) -> list[str]:
    return [c for c in x if c not in ("price", "dam_actual")]


# The price the model learns the change from: the last two weeks' RTM prices at a similar net load.
# Chosen on 2020-2022: lowest miss on normal hours at North and West; about level with dam_1 overall.
START, LOSS = "rtm_pattern", "absolute_error"


def fit(train: pd.DataFrame, cols: list[str], start: str = START, loss: str = LOSS):
    m = HistGradientBoostingRegressor(loss=loss, learning_rate=0.06, max_iter=300, max_leaf_nodes=31,
                                      min_samples_leaf=60, l2_regularization=1.0, early_stopping=False,
                                      random_state=0)
    return m.fit(train[cols], dm.squash(train["price"]) - train[start])


def predict(m, x: pd.DataFrame, cols: list[str], start: str = START) -> np.ndarray:
    return dm.unsquash(m.predict(x[cols]) + x[start].to_numpy())


NEED = ["dam_1", "dam_week", "rtm_2", "rtm_week", "rtm_pattern"]


def walk_forward(x: pd.DataFrame, first: str, end: str | None = None, start: str = START,
                 loss: str = LOSS) -> pd.DataFrame:
    """Forecast every day from first on, retraining each quarter on earlier days only."""
    x = x.dropna(subset=NEED)
    cols, d = features(x), x.index.get_level_values("date")
    last = pd.Timestamp(end) if end else d.max()
    edges = pd.date_range(first, last + pd.offsets.QuarterBegin(startingMonth=1), freq="QS")
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        test = x[(d >= a) & (d < b) & (d <= last)]
        if test.empty:
            continue
        # on the morning before day a, the last complete RTM day is two days before a
        train = x[d < a - pd.Timedelta(days=1)].dropna(subset=["price"])
        out.append(pd.DataFrame({
            "actual": test["price"], "model": predict(fit(train, cols, start, loss), test, cols, start),
            "last_rtm": dm.unsquash(test["rtm_2"]), "rtm_week_avg": dm.unsquash(test["rtm_week"]),
            "last_dam": dm.unsquash(test["dam_1"]), "dam_same_day": test["dam_actual"]}))
    return pd.concat(out).dropna(subset=["actual"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("choose", "backtest", "forecast"))
    ap.add_argument("--point", default="HB_NORTH")
    ap.add_argument("--first", default="2023-01-01", help="first day of the back-test")
    ap.add_argument("--date", help="delivery date to forecast")
    a = ap.parse_args()
    x = build(a.point)
    if a.what == "choose":
        for start in ("dam_1", "rtm_week", "rtm_pattern", "dam_week"):
            r = walk_forward(x.dropna(subset=[start]), "2020-01-01", "2022-12-31", start)
            print(f"{a.point} starting from {start}\n{dm.score(r)}", flush=True)
        return
    if a.what == "backtest":
        r = walk_forward(x, a.first)
        r.to_csv(dm.DATA / f"rtm_backtest_{a.point}.csv")
        print(f"{a.point}: {len(r)} hours, {a.first} to {r.index.get_level_values('date').max().date()}")
        print(dm.score(r))
        return
    if not a.date:
        sys.exit("ERROR: give --date")
    day = pd.Timestamp(a.date)
    d = x.index.get_level_values("date")
    rows = x[d == day]
    if rows.empty or rows[NEED].isna().any().any():
        sys.exit(f"ERROR: needs the load forecast for {a.date}, DAM prices of the day before and "
                 "RTM prices of two days before")
    train = x[d < day - pd.Timedelta(days=1)].dropna(subset=["price", *NEED])
    cols = features(x)
    for he, p in zip(rows["hour"], predict(fit(train, cols), rows, cols)):
        print(f"{a.date} hour {he:2d}  {p:8.2f}")


if __name__ == "__main__":
    main()
