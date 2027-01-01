"""
Day-ahead (DAM) hourly price forecast for one ERCOT hub or load zone.

Made on the morning of day D for delivery day D+1, before offers close at 10:00 Central.
It may only use what is known by then:
  - DAM prices up to and including day D (published the afternoon before)
  - RTM prices up to and including day D-1
  - ERCOT's load forecast published at 06:30 on day D (see load_forecasts.py)
  - ERCOT's wind and solar forecasts posted before 9:00 on day D (see load_wind_solar.py)
  - ERCOT's plant outage list posted before 9:00 on day D (see outages.py)

    python dam_model.py backtest --point HB_NORTH
    python dam_model.py forecast --point HB_NORTH --date 2026-12-16

Prices are read from the local database only and never changed.
"""
import argparse
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

HERE = Path(__file__).parent
DATA = HERE / "data"
SCALE = 10.0    # prices are modelled on a log-like scale so that spikes do not swamp normal days


def connect():
    import pymysql
    from dotenv import load_dotenv
    load_dotenv(HERE.parent / "api" / ".env")
    host = os.getenv("DB_HOST", "localhost")
    if host not in ("localhost", "127.0.0.1"):
        sys.exit("ERROR: this reads the local database only")
    conn = pymysql.connect(host=host, port=int(os.getenv("DB_PORT", "3306")), user=os.getenv("DB_USER"),
                           password=os.getenv("DB_PASSWORD", ""), database=os.environ["DB_NAME"])
    conn.cursor().execute("SET SESSION TRANSACTION READ ONLY")
    return conn


def read_prices(point: str) -> tuple[pd.DataFrame, pd.Series]:
    """DAM price per date (rows) and hour (columns 1-24), and the average RTM price per date."""
    conn = connect()
    cur = conn.cursor()
    cur.execute("SELECT operating_date, hour_ending, price FROM ercot_dam_settlement_prices "
                "WHERE settlement_point = %s", (point,))
    dam = pd.DataFrame(cur.fetchall(), columns=["date", "he", "price"])
    cur.execute("SELECT operating_date, AVG(price) FROM ercot_rtm_settlement_prices "
                "WHERE settlement_point = %s GROUP BY operating_date", (point,))
    rtm = pd.DataFrame(cur.fetchall(), columns=["date", "price"])
    conn.close()
    if dam.empty:
        sys.exit(f"ERROR: no DAM prices for {point}")
    for frame in (dam, rtm):
        frame["date"] = pd.to_datetime(frame["date"])
        frame["price"] = frame["price"].astype(float)
    wide = dam.pivot(index="date", columns="he", values="price").asfreq("D")
    # the hour skipped each spring has no price: carry the hour before it, for lags only
    return wide, rtm.set_index("date")["price"].asfreq("D")


def squash(x):
    return np.arcsinh(x / SCALE)


def unsquash(y):
    return np.sinh(y) * SCALE


def recent_pattern(net: np.ndarray, price: np.ndarray, width=2000.0, days=14, half=4.0) -> np.ndarray:
    """
    For each date and hour, the average price of the 14 days before at a similar net load.
    Hours within about 2,000 MW count most, and a day's weight halves every 4 days.
    """
    out = np.full(net.shape, np.nan)
    age = np.repeat(np.arange(days, 0, -1)[:, None], net.shape[1], axis=1)
    for t in range(days, len(net)):
        past_net, past_price = net[t - days:t], price[t - days:t]
        ok = ~(np.isnan(past_net) | np.isnan(past_price))
        if ok.sum() < 150:
            continue
        gap = (net[t][:, None] - past_net[ok]) / width
        # the tiny second part keeps the closest hours when nothing similar has happened lately
        weight = np.exp(-0.5 * gap ** 2) * 0.5 ** (age[ok] / half) + 1e-9 * np.exp(-np.abs(gap))
        out[t] = (weight * past_price[ok]).sum(axis=1) / weight.sum(axis=1)
    return out


def build(point: str) -> pd.DataFrame:
    """One row per delivery date and hour: what was known the morning before, and the price if known."""
    wide, rtm = read_prices(point)
    load = pd.read_csv(DATA / "load_forecast.csv", parse_dates=["date"])
    zones = [c for c in load if c.startswith("lf_") and c not in ("lf_min", "lf_max")]

    days = pd.date_range(load["date"].min(), load["date"].max())
    filled = wide.ffill(axis=1).reindex(pd.date_range(wide.index.min(), days.max()))
    table = load.set_index(["date", "he"]).sort_index()

    def by_hour(frame: pd.DataFrame, name: str) -> pd.Series:
        return frame.rename_axis(index="date", columns="he").stack().rename(name)

    logp = squash(filled)
    cols = [by_hour(wide, "price")]
    for lag in (1, 2, 3, 7):
        cols.append(by_hour(logp.shift(lag), f"dam_{lag}"))
    cols.append(by_hour(logp.shift(1).rolling(7, min_periods=5).mean(), "dam_week"))
    cols.append(by_hour(logp.shift(1).rolling(28, min_periods=20).mean(), "dam_month"))
    total = table["lf_SystemTotal"].unstack()
    for lag in (1, 7):
        cols.append(by_hour(total - total.shift(lag), f"load_change_{lag}"))
    cols.append(by_hour(total - total.shift(1).rolling(7, min_periods=5).mean(), "load_vs_week"))
    cols.append(by_hour(total.diff(axis=1), "load_ramp"))
    x = table.join(cols, how="left")

    # what is left for gas and coal plants once wind and solar are taken off the load
    green = pd.read_csv(DATA / "wind_solar.csv", parse_dates=["date"]).set_index(["date", "he"])
    x = x.join(green, how="left")
    x["net_load"] = x["lf_SystemTotal"] - x["wind"] - x["solar"]
    net = x["net_load"].unstack()
    extra = [by_hour(net - net.shift(1), "net_change_1"), by_hour(net - net.shift(7), "net_change_7"),
             by_hour(net - net.shift(1).rolling(7, min_periods=5).mean(), "net_vs_week"),
             by_hour(net.diff(axis=1), "net_ramp"), by_hour(net.diff(3, axis=1), "net_ramp_3")]
    x = x.join(extra, how="left")

    # what prices did at a similar net load over the last two weeks
    net_days = net.asfreq("D")
    price_days = squash(x["price"].unstack()).reindex(index=net_days.index, columns=net_days.columns)
    pattern = recent_pattern(net_days.to_numpy(float), price_days.to_numpy(float))
    x = x.join(by_hour(pd.DataFrame(pattern, net_days.index, net_days.columns), "net_pattern"), how="left")
    x["net_pattern_vs_1"] = x["net_pattern"] - x["dam_1"]

    x["lf_spread"] = x.pop("lf_max") - x.pop("lf_min")
    d = x.index.get_level_values("date")
    daily = pd.DataFrame({
        "dam_avg_1": logp.mean(axis=1).shift(1), "dam_max_1": logp.max(axis=1).shift(1),
        "dam_min_1": logp.min(axis=1).shift(1),
        "rtm_avg_2": squash(rtm).reindex(filled.index).shift(2),
        "gap_2": (squash(rtm).reindex(filled.index) - logp.mean(axis=1)).shift(2),
        "load_peak": total.max(axis=1).reindex(filled.index), "load_low": total.min(axis=1).reindex(filled.index),
        "net_peak": net.max(axis=1).reindex(filled.index), "net_low": net.min(axis=1).reindex(filled.index),
    }, index=filled.index)
    for c in daily:
        x[c] = daily[c].reindex(d).to_numpy()
    x["hour"] = x.index.get_level_values("he")
    x["weekday"] = d.dayofweek
    from pandas.tseries.holiday import USFederalHolidayCalendar
    holidays = USFederalHolidayCalendar().holidays(days.min(), days.max())
    x["day_off"] = (d.isin(holidays) | (d.dayofweek >= 5)).astype(int)
    x["season"] = d.dayofyear

    # plant capacity expected to be out, and how that differs from recent days
    outages = pd.read_csv(DATA / "outages.csv", parse_dates=["date"]).set_index(["date", "he"])
    x = x.join(outages[["out_plants", "out_green"]], how="left")
    out = x["out_plants"].unstack().asfreq("D")
    x = x.join([by_hour(out - out.shift(1), "out_change_1"), by_hour(out - out.shift(7), "out_change_7"),
                by_hour(out - out.shift(1).rolling(7, min_periods=5).mean(), "out_vs_week")], how="left")
    x["net_plus_out"] = x["net_load"] + x["out_plants"]
    return x


def features(x: pd.DataFrame, wind_solar: bool = True) -> list[str]:
    return [c for c in x if c != "price" and (wind_solar or not c.startswith(("wind", "solar", "net_")))]


def fit(train: pd.DataFrame, cols: list[str], seed: int = 0):
    """
    Learns the change from yesterday's price for the same hour, so an older, cheaper market does
    not set the price level. Chosen on 2020-2022 over starting from last week's average.
    """
    m = HistGradientBoostingRegressor(loss="absolute_error", learning_rate=0.06, max_iter=300,
                                      max_leaf_nodes=31, min_samples_leaf=60, l2_regularization=1.0,
                                      early_stopping=False, random_state=seed)
    return m.fit(train[cols], squash(train["price"]) - train["dam_1"])


def predict(m, x: pd.DataFrame, cols: list[str]) -> np.ndarray:
    return unsquash(m.predict(x[cols]) + x["dam_1"].to_numpy())


def walk_forward(x: pd.DataFrame, start: str, years: float | None, step: str = "QS", cols=None) -> pd.DataFrame:
    """Forecast every day from start on, retraining each period on earlier days only."""
    cols = cols or features(x)
    x = x.dropna(subset=["dam_1", "dam_week"])
    d = x.index.get_level_values("date")
    edges = pd.date_range(start, d.max() + pd.offsets.QuarterBegin(startingMonth=1), freq=step)
    out = []
    for a, b in zip(edges[:-1], edges[1:]):
        test = x[(d >= a) & (d < b)]
        if test.empty:
            continue
        old = d < a - pd.Timedelta(days=1)
        if years:
            old &= d >= a - pd.Timedelta(days=int(365.25 * years))
        train = x[old].dropna(subset=["price"])
        out.append(pd.DataFrame({"actual": test["price"], "model": predict(fit(train, cols), test, cols),
                                 "yesterday": unsquash(test["dam_1"]), "last_week": unsquash(test["dam_7"]),
                                 "week_avg": unsquash(test["dam_week"])}))
    return pd.concat(out).dropna()


def score(r: pd.DataFrame) -> pd.DataFrame:
    """Average miss in $/MWh, all hours and hours at or under $100, and the average over/under forecast."""
    names = [c for c in r if c != "actual"]
    normal = r["actual"] <= 100
    return pd.DataFrame({
        "miss": {n: (r[n] - r["actual"]).abs().mean() for n in names},
        "miss_normal": {n: (r[n] - r["actual"]).abs()[normal].mean() for n in names},
        "median_miss": {n: (r[n] - r["actual"]).abs().median() for n in names},
        "bias": {n: (r[n] - r["actual"]).mean() for n in names},
    }).round(2)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("backtest", "forecast"))
    ap.add_argument("--point", default="HB_NORTH")
    ap.add_argument("--start", default="2023-01-01", help="first day of the back-test")
    ap.add_argument("--years", type=float, help="train on this many recent years only (default: all)")
    ap.add_argument("--date", help="delivery date to forecast")
    a = ap.parse_args()
    x = build(a.point)
    if a.what == "backtest":
        r = walk_forward(x, a.start, a.years)
        r.to_csv(DATA / f"backtest_{a.point}.csv")
        print(f"{a.point}: {len(r)} hours, {a.start} to {r.index.get_level_values('date').max().date()}")
        print(score(r))
        return
    if not a.date:
        sys.exit("ERROR: give --date")
    day = pd.Timestamp(a.date)
    d = x.index.get_level_values("date")
    rows = x[d == day]
    if rows.empty or rows["dam_1"].isna().any():
        sys.exit(f"ERROR: needs the load forecast for {a.date} and the DAM prices of the day before")
    train = x[d < day - pd.Timedelta(days=1)].dropna(subset=["price", "dam_week"])
    cols = features(x)
    for he, p in zip(rows["hour"], predict(fit(train, cols), rows, cols)):
        print(f"{a.date} hour {he:2d}  {p:8.2f}")


if __name__ == "__main__":
    main()
