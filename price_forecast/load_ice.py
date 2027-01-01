"""Load ICE prices and the heat rates into the LOCAL database (migration 100).

Run ice_pdf.py first, then:  python price_forecast/load_ice.py
Loading the same day again updates it, so it is safe to repeat.

The formulas are the ones in "Heat rates Main Sheet 092116.xlsx":
  5x16, wrap = ICE price / gas price
  2x16       = wrap x monthly factor
  7x8        = what is left of the wrap after 2x16, by hours
  7x24       = 5x16 and wrap, by hours
  7x16       = (5 x 5x16 + 2 x 2x16) / 7
Once a month's gas contract has settled it is no longer quoted; the next
month still quoted is used for it.
"""
import argparse
import calendar
import csv
import datetime as dt
from pathlib import Path

import pymysql
from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
ICE_CSV = HERE / "data" / "ice_settlements.csv"
GAS_CSV = Path(r"C:\Users\Amit\Desktop\NG_prices\cme_ng_settlements.csv")

HUBS = {"North": ("ERN", "NEB"), "Houston": ("ERH", "HEB"),
        "South": ("ERS", "SEB"), "West": ("ERW", "WEB")}
FACTORS = {1: 1.131, 2: 1.185, 3: 1.174, 4: 1.257, 5: 1.275, 6: 1.308,
           7: 1.407, 8: 1.424, 9: 1.25, 10: 1.231, 11: 1.188, 12: 1.178}

ICE_COLUMNS = {  # table column: CSV column
    "trade_date": "trade_date", "code": "code", "contract_name": "contract_name",
    "contract": "contract", "delivery_start": "delivery_start", "open_price": "open",
    "high_price": "high", "low_price": "low", "close_price": "close", "price": "price",
    "price_change": "change", "volume": "volume", "oi": "oi", "oi_change": "oi_change",
    "efp": "efp", "efs": "efs", "block_volume": "block_volume",
    "spread_volume": "spread_volume", "source_file": "file"}
HR_COLUMNS = ["trade_date", "delivery_month", "hub", "peak_price", "off_peak_price",
              "gas_price", "factor_2x16", "hours_5x16", "hours_2x16", "hours_7x8",
              "hr_5x16", "hr_wrap", "hr_2x16", "hr_7x8", "hr_7x24", "hr_7x16"]


def holidays(year):
    """The six power-market holidays; one on a Sunday is kept on the Monday."""
    def moved(month, day):
        d = dt.date(year, month, day)
        return d + dt.timedelta(1) if d.weekday() == 6 else d

    def weekday_in(month, first, weekday):
        return next(d for d in (dt.date(year, month, first + i) for i in range(7))
                    if d.weekday() == weekday)

    return {moved(1, 1), weekday_in(5, 25, 0), moved(7, 4),
            weekday_in(9, 1, 0), weekday_in(11, 22, 3), moved(12, 25)}


def month_hours(year, month):
    """Hours of 5x16, 2x16 and 7x8 in the month."""
    days = calendar.monthrange(year, month)[1]
    off = holidays(year)
    work = sum(d.weekday() < 5 and d not in off
               for d in (dt.date(year, month, i + 1) for i in range(days)))
    return work * 16, (days - work) * 16, days * 8


def heat_rates(peak, wrap, factor, h5, h2, h8):
    """All blocks from the 5x16 and wrap heat rates."""
    r2 = wrap * factor
    r8 = (wrap * (h2 + h8) - r2 * h2) / h8
    r724 = (peak * h5 + wrap * (h2 + h8)) / (h5 + h2 + h8)
    return peak, wrap, r2, r8, r724, (peak * 5 + r2 * 2) / 7


def read_gas(path):
    """{(trade date, delivery month): settlement}"""
    gas = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            day = dt.datetime.strptime(r["TRADE_DATE"], "%A, %d %b %Y").date()
            text = r["MONTH"].title().replace("Jly", "Jul")
            key = day, dt.datetime.strptime(text, "%b %y").date()
            price = float(r["SETTLE"])
            if gas.setdefault(key, price) != price:
                raise SystemExit(f"Two different gas prices for {key}")
    return gas


def gas_for(gas, day, month):
    """The month's gas price; for a month already settled, the next one still quoted."""
    if (day, month) in gas:
        return gas[day, month]
    first = min((m for d, m in gas if d == day), default=None)
    return gas[day, first] if first and month < first else None


def build_heat_rates(ice, gas):
    price, months = {}, set()
    for r in ice:
        if len(r["contract"]) == 5:  # 'Jan27' is a month; longer labels are single days
            price[r["trade_date"], r["code"], r["delivery_start"]] = float(r["price"])
    for day, code, month in price:
        months.update((day, month, hub) for hub, pair in HUBS.items() if code in pair)
    rows, skipped = [], []
    for day, month, hub in sorted(months):
        peak, off = (price.get((day, c, month)) for c in HUBS[hub])
        if peak is None or off is None:
            skipped.append((day, month, hub))
            continue
        m = dt.date.fromisoformat(month)
        g = gas_for(gas, dt.date.fromisoformat(day), m)
        hours = month_hours(m.year, m.month)
        rates = heat_rates(peak / g, off / g, FACTORS[m.month], *hours) if g else (None,) * 6
        rows.append((day, month, hub, peak, off, g, FACTORS[m.month], *hours, *rates))
    return rows, skipped


def save(cur, table, columns, rows):
    names = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    update = ", ".join(f"{c}=VALUES({c})" for c in columns)
    cur.executemany(f"INSERT INTO {table} ({names}) VALUES ({marks}) "
                    f"ON DUPLICATE KEY UPDATE {update}", rows)


def connect():
    env = dotenv_values(HERE.parent / "api" / ".env")
    if env.get("DB_HOST") not in ("localhost", "127.0.0.1"):
        raise SystemExit("api/.env does not point at the local database. Nothing loaded.")
    return pymysql.connect(host=env["DB_HOST"], port=int(env.get("DB_PORT") or 3306),
                           user=env["DB_USER"], password=env["DB_PASSWORD"],
                           database=env["DB_NAME"], charset="utf8mb4")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ice", default=ICE_CSV)
    ap.add_argument("--gas", default=GAS_CSV)
    a = ap.parse_args()
    with open(a.ice, encoding="utf-8", newline="") as f:
        ice = list(csv.DictReader(f))
    rows, skipped = build_heat_rates(ice, read_gas(a.gas))
    whole = {"volume", "oi", "oi_change", "efp", "efs", "block_volume", "spread_volume"}
    ice_rows = [tuple(None if r[c] == "" else int(float(r[c])) if c in whole else r[c]
                      for c in ICE_COLUMNS.values()) for r in ice]
    db = connect()
    try:
        with db.cursor() as cur:
            save(cur, "ice_settlements", list(ICE_COLUMNS), ice_rows)
            save(cur, "ice_heat_rates", HR_COLUMNS, rows)
        db.commit()  # both tables or neither
    finally:
        db.close()
    no_gas = sorted({r[1] for r in rows if r[5] is None})
    print(f"ICE prices: {len(ice_rows):,} rows. Heat rates: {len(rows):,} rows.")
    print("No gas price, heat rates left blank:", ", ".join(no_gas) or "none")
    print("Skipped, peak or off-peak price missing:", skipped or "none")


if __name__ == "__main__":
    main()
