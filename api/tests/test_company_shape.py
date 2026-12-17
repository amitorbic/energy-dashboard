"""Company load shape and volume level (utils/company_shape.py)."""
import datetime as dt

from utils import company_shape as cs

START = dt.date(2026, 1, 5)   # a Monday


def days(count, company_mwh, first=START):
    dates = [first + dt.timedelta(i) for i in range(count)]
    company = {d: {"NORTH": [company_mwh] * 24} for d in dates}
    ercot = {d: {"NORTH": [1000.0] * 24} for d in dates}
    return company, ercot


def test_share_covers_months_without_history():
    company, ercot = days(28, 10.0)
    share = cs.build_share(company, ercot)
    assert share[("NORTH", 1, 0, 1)] == (0.01, 4)
    assert share[("NORTH", 8, 0, 24)] == (0.01, 4)
    assert len(share) == 12 * 7 * 24


def test_month_with_history_keeps_its_own_share():
    company, ercot = days(28, 10.0)
    summer, summer_ercot = days(28, 30.0, dt.date(2026, 7, 6))
    share = cs.build_share({**company, **summer}, {**ercot, **summer_ercot})
    assert share[("NORTH", 1, 0, 1)][0] == 0.01
    assert share[("NORTH", 7, 0, 1)][0] == 0.03


def test_level_follows_recent_volume():
    company, ercot = days(42, 10.0)
    share = cs.build_share(company, ercot)
    for d in sorted(company)[-14:]:
        company[d]["NORTH"] = [12.0] * 24
    level, first, last, count = cs.fit_level(company, ercot, share)
    assert round(level["NORTH"], 6) == 1.2
    assert (first, last, count) == (sorted(company)[-14], max(company), 14)


def test_days_without_ercot_actuals_are_ignored():
    company, ercot = days(30, 10.0)
    del ercot[max(company)]
    _level, _first, last, _count = cs.fit_level(company, ercot, cs.build_share(company, ercot))
    assert last == max(ercot)
