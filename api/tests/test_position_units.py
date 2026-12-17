"""Position grid units and hedge supply. Pure functions, no database."""
from datetime import date

from controllers.portfolio import _position_rows, _supply_by_location

ZONES = ["HOUSTON", "NORTH", "SOUTH", "WEST"]


def hedge(block="7x24", mw=10, start=date(2026, 1, 1), end=date(2026, 12, 31)):
    return {"location": "LZ_HOUSTON", "block_type": block, "volume_mw": mw,
            "delivery_start": start, "delivery_end": end}


def flat_load(hours, mwh):
    return {z: [mwh if z == "HOUSTON" else 0.0] * len(hours) for z in ZONES}


def net(hedges, start, end, granularity, hours, load_mwh):
    supply = _supply_by_location(hedges, set(), start, end, 1, 24, granularity, hours)
    rows = _position_rows(ZONES, flat_load(hours, load_mwh), supply, "Load", granularity)
    return {r["name"]: r for r in rows}


D = date(2026, 3, 2)  # Monday


def test_flat_hedge_nets_to_zero_in_every_view():
    hourly = [f"03/02 HE{h:02d}" for h in range(1, 25)]
    quarters = [f"{h} Q{q}" for h in hourly for q in range(1, 5)]
    month = [date(2026, 4, 1), date(2026, 4, 30)]
    cases = [
        (D, D, "hourly", hourly, 10, 10, 240),
        (D, D, "fifteen_min", quarters, 2.5, 10, 240),
        (D, D, "daily", ["03/02"], 240, 240, 240),
        (month[0], month[1], "monthly", ["Apr 2026"], 7200, 7200, 7200),
    ]
    for start, end, granularity, hours, load_mwh, shown, total in cases:
        rows = net([hedge()], start, end, granularity, hours, load_mwh)
        assert rows["Load"]["hours"][0] == shown, granularity
        assert rows["Net Supply"]["hours"][0] == shown, granularity
        assert rows["Load"]["total"] == total, granularity
        assert set(rows["Net Position"]["hours"]) == {0}, granularity


def test_hedge_counts_only_inside_its_delivery_dates():
    rows = net([hedge(end=D)], D, date(2026, 3, 3), "daily", ["03/02", "03/03"], 0)
    assert rows["Net Supply"]["hours"] == [240, 0]


def test_5x16_is_weekday_peak_only():
    fri, sat = date(2026, 3, 6), date(2026, 3, 7)
    rows = net([hedge("5x16")], fri, sat, "daily", ["03/06", "03/07"], 0)
    assert rows["Net Supply"]["hours"] == [160, 0]


def test_partial_first_day_uses_real_hour_ending():
    hours = [f"03/02 HE{h:02d}" for h in range(6, 9)]
    supply = _supply_by_location([hedge("7x16")], set(), D, D, 6, 8, "hourly", hours)
    assert supply["LZ_HOUSTON"] == [0, 10, 10]
