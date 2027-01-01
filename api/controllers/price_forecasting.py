"""
Portfolio > Price Forecasting: DAM, RTM and forward prices.

DAM and RTM come from the files price_forecast/dam_model.py and rtm_model.py write. Every
forecast in them was made using only what was known the morning before the delivery day.
Forward prices come from ice_settlements / ice_heat_rates (price_forecast/load_ice.py).
Separate from the pricing engine: nothing here reads or writes its tables.
"""
import csv
from datetime import date
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DATA = Path(__file__).resolve().parents[2] / "price_forecast" / "data"
FILES = {"dam": "backtest_{}.csv", "rtm": "rtm_backtest_{}.csv"}
BLOCKS = ("5x16", "wrap", "2x16", "7x8", "7x24", "7x16")

_cache: dict[Path, tuple[float, dict]] = {}


def _number(value: str) -> float | None:
    return float(value) if value else None


def _load(path: Path) -> dict[str, list[tuple[int, float, float | None]]]:
    """Forecast and actual price per delivery date; read again only when the file changes."""
    changed = path.stat().st_mtime
    if path not in _cache or _cache[path][0] != changed:
        days: dict[str, list] = {}
        with path.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                days.setdefault(r["date"], []).append((int(r["he"]), float(r["model"]), _number(r["actual"])))
        _cache[path] = (changed, days)
    return _cache[path][1]


def _summary(hours: list[tuple[int, float, float | None]]) -> dict | None:
    known = [(f, a) for _, f, a in hours if a is not None]
    if not known:
        return None
    n = len(known)
    return {
        "hours": n,
        "avg_forecast": round(sum(f for f, _ in known) / n, 2),
        "avg_actual": round(sum(a for _, a in known) / n, 2),
        "avg_miss": round(sum(abs(f - a) for f, a in known) / n, 2),
    }


def get_hourly(market: str, point: str, day: date | None) -> dict:
    path = DATA / FILES[market].format(point)
    empty = {"market": market, "point": point, "date": None, "first_date": None, "last_date": None,
             "hours": [], "day": None, "years": []}
    if not path.exists():
        return empty
    days = _load(path)
    if not days:
        return empty
    first, last = min(days), max(days)
    wanted = day.isoformat() if day else last
    hours = sorted(days.get(wanted, []))
    by_year: dict[str, list] = {}
    for d, rows in days.items():
        by_year.setdefault(d[:4], []).extend(rows)
    return {
        **empty, "date": wanted, "first_date": first, "last_date": last,
        "hours": [{"hour_ending": h, "forecast": round(f, 2), "actual": None if a is None else round(a, 2)}
                  for h, f, a in hours],
        "day": _summary(hours),
        "years": [{"year": y, **s} for y, rows in sorted(by_year.items()) if (s := _summary(rows))],
    }


async def get_forward(db: AsyncSession, hub: str, trade_date: date | None) -> dict:
    dates = (await db.execute(text(
        "SELECT DISTINCT trade_date FROM ice_heat_rates WHERE hub = :hub ORDER BY trade_date DESC"),
        {"hub": hub})).scalars().all()
    if not dates:
        return {"hub": hub, "trade_date": None, "trade_dates": [], "months": []}
    chosen = trade_date or dates[0]
    if chosen not in dates:
        raise HTTPException(404, f"No forward prices for {chosen}")
    rows = (await db.execute(text(
        "SELECT * FROM ice_heat_rates WHERE hub = :hub AND trade_date = :d ORDER BY delivery_month"),
        {"hub": hub, "d": chosen})).mappings().all()
    months = []
    for r in rows:
        gas = None if r["gas_price"] is None else float(r["gas_price"])
        rates = {b: None if r[f"hr_{b}"] is None else float(r[f"hr_{b}"]) for b in BLOCKS}
        # 5x16 and wrap are ICE's own settlements; the others are heat rate x gas
        prices = {b: None if gas is None or v is None else round(v * gas, 2) for b, v in rates.items()}
        for block, column in (("5x16", "peak_price"), ("wrap", "off_peak_price")):
            prices[block] = None if r[column] is None else float(r[column])
        months.append({"month": r["delivery_month"].isoformat(), "gas": gas, "prices": prices,
                       "heat_rates": {b: None if v is None else round(v, 3) for b, v in rates.items()}})
    return {"hub": hub, "trade_date": chosen.isoformat(),
            "trade_dates": [d.isoformat() for d in dates], "months": months}
