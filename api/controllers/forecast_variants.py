"""
Forecast types built on the main (ERCOT model average) forecast:
Minimum, Maximum, Forecast Bands, Smoothed and What-If.
"""
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.portfolio import (
    _hedge_supply,
    _model_load_by_hour,
    _position_rows,
    get_forecast_data,
)
from utils.zone_mapping import get_load_zones

# A day is flagged when the models differ by more than this share of their average.
# 5.5% is the widest quarter of days, 2024-2026, measured on ERCOT's by-model history.
WIDE_SPREAD = 0.055
MODEL_DAYS = 7


def _window(criteria: dict):
    start = date.fromisoformat(criteria.get("from_date", date.today().isoformat()))
    end = date.fromisoformat(criteria.get("through_date", start.isoformat()))
    return (start, end, int(criteria.get("from_he", 1)), int(criteria.get("through_he", 24)),
            criteria.get("zones", get_load_zones()), criteria.get("granularity", "hourly"))


async def _hourly_load(criteria: dict, db: AsyncSession, stat: str = "avg"):
    """({zone: [MWh per hour, every hour of every day]}, forecast response)."""
    result = await get_forecast_data(
        {**criteria, "from_he": 1, "through_he": 24, "granularity": "hourly"}, db, stat=stat)
    zones = criteria.get("zones", get_load_zones())
    load = {r["name"]: r["hours"] for r in result["rows"] if r["type"] == "zone" and r["name"] in zones}
    return load, result


def grid(load: dict, start: date, end: date, from_he: int, through_he: int, granularity: str):
    """Put hourly MWh into the position grid's columns: (labels, {zone: [MWh per column]})."""
    labels: list[str] = []
    position: dict[str, int] = {}
    columns: dict[str, list[float]] = {z: [] for z in load}

    def column(label: str) -> int:
        if label not in position:
            position[label] = len(labels)
            labels.append(label)
            for z in columns:
                columns[z].append(0.0)
        return position[label]

    d = start
    day = 0
    while d <= end:
        for he in range(from_he if d == start else 1, (through_he if d == end else 24) + 1):
            values = {z: load[z][day * 24 + he - 1] for z in load}
            if granularity == "fifteen_min":
                for q in range(1, 5):
                    i = column(f"{d.strftime('%m/%d')} HE{he:02d} Q{q}")
                    for z, v in values.items():
                        columns[z][i] += v / 4
                continue
            if granularity == "daily":
                label = d.strftime("%m/%d")
            elif granularity == "monthly":
                label = d.strftime("%b %Y")
            else:
                label = f"{d.strftime('%m/%d')} HE{he:02d}"
            i = column(label)
            for z, v in values.items():
                columns[z][i] += v
        d += timedelta(days=1)
        day += 1
    return labels, columns


def smooth(values: list[float]) -> list[float]:
    """Each hour weighted with its neighbours (1-2-1); evens out hour-to-hour jumps."""
    n = len(values)
    return [(values[max(i - 1, 0)] + 2 * values[i] + values[min(i + 1, n - 1)]) / 4 for i in range(n)]


async def _respond(criteria, db, base, load, label, notes=()):
    start, end, from_he, through_he, zones, granularity = _window(criteria)
    labels, columns = grid(load, start, end, from_he, through_he, granularity)
    supply = await _hedge_supply(db, start, end, from_he, through_he, granularity, labels)
    rows = _position_rows(zones, columns, supply, label, granularity)
    return {**base, "rows": rows, "hours": labels, "criteria": criteria, "notes": list(base.get("notes", [])) + list(notes)}


async def _wide_days(db: AsyncSession, start: date, end: date):
    """(days the models disagree widely, days of the window that have model data)."""
    totals = {}
    for stat in ("min", "avg", "max"):
        by_hour = await _model_load_by_hour(db, start, end, stat)
        for (d, _he), zones in by_hour.items():
            totals.setdefault(d, {"min": 0.0, "avg": 0.0, "max": 0.0})[stat] += sum(zones.values())
    wide = sorted(d for d, t in totals.items() if t["avg"] and (t["max"] - t["min"]) / t["avg"] > WIDE_SPREAD)
    return wide, sorted(totals)


def _range_notes(wide: list, covered: list, start: date, end: date) -> list[str]:
    notes = ["Range is a guide, not a guarantee: in testing, actual load fell inside the "
             "lowest-to-highest model range in only 56% of hours."]
    if wide:
        notes.append("Higher risk, ERCOT's models disagree widely on: "
                     + ", ".join(d.strftime("%m/%d") for d in wide))
    days = (end - start).days + 1
    if len(covered) < days:
        notes.append(f"{days - len(covered)} of {days} days have no by-model forecast; "
                     "their range comes from past weather years, or is zero where only "
                     "ERCOT's single forecast is loaded.")
    return notes


async def min_max_forecast(criteria: dict, db: AsyncSession, stat: str) -> dict:
    start, end = _window(criteria)[:2]
    load, base = await _hourly_load(criteria, db, stat)
    wide, covered = await _wide_days(db, start, end)
    label = "Load (Minimum)" if stat == "min" else "Load (Maximum)"
    return await _respond(criteria, db, base, load, label, _range_notes(wide, covered, start, end))


async def bands_forecast(criteria: dict, db: AsyncSession) -> dict:
    """Low, expected and high load with the net position at each."""
    start, end, from_he, through_he, zones, granularity = _window(criteria)
    results = {}
    for stat in ("avg", "min", "max"):
        results[stat] = await _hourly_load(criteria, db, stat)
    labels = []
    supply_rows = {}
    totals = {}
    for stat, (load, base) in results.items():
        labels, columns = grid(load, start, end, from_he, through_he, granularity)
        if not supply_rows:
            supply_rows = await _hedge_supply(db, start, end, from_he, through_he, granularity, labels)
        totals[stat] = {r["name"]: r for r in _position_rows(zones, columns, supply_rows, "Load", granularity)}

    def pick(stat, name, new_name):
        return {**totals[stat][name], "name": new_name}

    rows = [
        pick("avg", "Net Position", "Net Position"),
        pick("avg", "Load", "Load (Expected)"),
        pick("min", "Load", "Load (Low)"),
        pick("max", "Load", "Load (High)"),
        pick("avg", "Net Supply", "Net Supply"),
        pick("max", "Net Position", "Net at High Load"),
        pick("min", "Net Position", "Net at Low Load"),
    ]
    wide, covered = await _wide_days(db, start, end)
    return {**results["avg"][1], "rows": rows, "hours": labels, "criteria": criteria,
            "notes": _range_notes(wide, covered, start, end)}


async def smoothed_forecast(criteria: dict, db: AsyncSession) -> dict:
    load, base = await _hourly_load(criteria, db)
    return await _respond(criteria, db, base, {z: smooth(v) for z, v in load.items()}, "Load (Smoothed)")


def parse_what_if(criteria: dict, start: date, end: date, zones: list):
    """(percent change, [(zone, annual MWh, first day, last day)]); ValueError if invalid."""
    what_if = criteria.get("what_if") or {}
    pct = float(what_if.get("load_change_pct") or 0)
    if not -100 <= pct <= 1000:
        raise ValueError("Load change must be between -100% and 1000%")
    added = []
    for c in what_if.get("added") or []:
        zone = str(c.get("zone", "")).upper()
        mwh = float(c.get("annual_mwh") or 0)
        if zone not in zones:
            raise ValueError(f"New contract zone must be one of: {', '.join(zones)}")
        if not 0 <= mwh <= 100_000_000:
            raise ValueError("New contract annual MWh is out of range")
        first = date.fromisoformat(c["start_date"]) if c.get("start_date") else start
        last = date.fromisoformat(c["end_date"]) if c.get("end_date") else end
        added.append((zone, mwh, first, last))
    return pct, added


async def what_if_forecast(criteria: dict, db: AsyncSession) -> dict:
    start, end, _f, _t, zones, _g = _window(criteria)
    pct, added = parse_what_if(criteria, start, end, zones)
    load, base = await _hourly_load(criteria, db)
    load = {z: [v * (1 + pct / 100) for v in values] for z, values in load.items()}
    notes = [f"Existing load changed by {pct:+g}%."] if pct else []

    if added:
        result = await db.execute(
            text("""
            SELECT oper_date, hour, load_zone, hourly_shape * daily_shape * monthly_shape
            FROM   ercot_shape_loadzone
            WHERE  oper_date BETWEEN :start_date AND :end_date AND load_zone IN :zones
        """),
            {"start_date": str(start), "end_date": str(end), "zones": tuple(zones)},
        )
        shape = {(r[0], int(r[1]), r[2]): float(r[3] or 0) for r in result.fetchall()}
        for zone, mwh, first, last in added:
            d, day = start, 0
            while d <= end:
                if first <= d <= last:
                    for he in range(1, 25):
                        load[zone][day * 24 + he - 1] += mwh * shape.get((d, he, zone), 0.0)
                d += timedelta(days=1)
                day += 1
            notes.append(f"Added {mwh:,.0f} MWh a year in {zone}, "
                         f"{first.strftime('%m/%d/%Y')} to {last.strftime('%m/%d/%Y')}.")
    if not notes:
        notes.append("Nothing changed yet: enter a load change or a new contract.")
    return await _respond(criteria, db, base, load, "Load (What-If)", notes)


async def variant_forecast(forecast_type: str, criteria: dict, db: AsyncSession) -> dict:
    if forecast_type in ("Minimum Forecast", "Maximum Forecast"):
        return await min_max_forecast(criteria, db, "min" if forecast_type == "Minimum Forecast" else "max")
    if forecast_type == "Forecast Bands":
        return await bands_forecast(criteria, db)
    if forecast_type == "Smoothed Forecast":
        return await smoothed_forecast(criteria, db)
    return await what_if_forecast(criteria, db)


VARIANT_TYPES = ("Smoothed Forecast", "Minimum Forecast", "Maximum Forecast",
                 "Forecast Bands", "What-If Forecast")
