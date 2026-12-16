"""
A company's own load shape and volume level, from its own settled load.

Inputs are {date: {zone: [24 hourly MWh]}} for the company and for ERCOT.
share = company MWh / ERCOT zone MWh, averaged by (zone, month, weekday, hour ending).
level = recent company MWh / (share x ERCOT actual) over the last settled days.
"""
from collections import defaultdict

SHAPE_DAYS = 365       # settled history the shape is built from
MIN_SHAPE_DAYS = 28    # fewer than this and no shape is written
LEVEL_DAYS = 14        # settled days the volume level is fitted on
LEVEL_MAX_AGE = 21     # a level older than this (days) is ignored by the forecast


def _usable_days(company: dict, ercot: dict) -> list:
    return sorted(d for d in company if d in ercot)


def build_share(company: dict, ercot: dict) -> dict:
    """{(zone, month, weekday, he): (share, sample_count)} covering all 12 months.

    A month with no settled history uses the same weekday and hour from the other months.
    """
    by_month, by_weekday = defaultdict(list), defaultdict(list)
    for d in _usable_days(company, ercot):
        for zone, hours in company[d].items():
            base = ercot[d].get(zone)
            if not base:
                continue
            for h in range(24):
                if not base[h]:
                    continue
                v = hours[h] / base[h]
                by_month[(zone, d.month, d.weekday(), h + 1)].append(v)
                by_weekday[(zone, d.weekday(), h + 1)].append(v)

    out = {}
    for (zone, weekday, he), loose in by_weekday.items():
        for month in range(1, 13):
            vals = by_month.get((zone, month, weekday, he)) or loose
            out[(zone, month, weekday, he)] = (sum(vals) / len(vals), len(vals))
    return out


def fit_level(company: dict, ercot: dict, share: dict, days: int = LEVEL_DAYS):
    """({zone: level}, first_day, last_day, day_count) over the last `days` settled days."""
    recent = _usable_days(company, ercot)[-days:]
    actual, shaped = defaultdict(float), defaultdict(float)
    for d in recent:
        for zone, hours in company[d].items():
            base = ercot[d].get(zone)
            if not base:
                continue
            for h in range(24):
                s = share.get((zone, d.month, d.weekday(), h + 1))
                if s is None or not base[h]:
                    continue
                actual[zone] += hours[h]
                shaped[zone] += s[0] * base[h]
    level = {z: actual[z] / shaped[z] for z in shaped if shaped[z]}
    if not recent:
        return level, None, None, 0
    return level, recent[0], recent[-1], len(recent)
