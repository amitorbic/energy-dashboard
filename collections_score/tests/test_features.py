import datetime as dt
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import features as f  # noqa: E402

START = dt.date(2018, 1, 1)


def sheet(rows):
    """rows: (week number, account, dpd)"""
    return pd.DataFrame([{
        "week": (START + dt.timedelta(days=7 * w)).isoformat(), "account": a,
        "segment": "retail", "status": None, "total_due": 100.0, "current_due": 0.0,
        "b0_30": 100.0, "b31_60": 0.0, "b61_90": None, "b90p": None, "dpd": p,
        "last_pay_date": None, "last_pay_amt": 0.0} for w, a, p in rows])


def filler(n=30):
    return [(w, "other", 200 + 7 * w) for w in range(n)]


def run(rows):
    r = f.build(f.clean(sheet(rows + filler())))
    return r[r.account == "a"].reset_index(drop=True)


def test_same_bill_seen_later_is_unpaid_even_if_a_sheet_missed_it():
    r = run([(0, "a", 9), (4, "a", 37)])
    assert list(r.unpaid) == [1.0]


def test_new_bill_later_is_not_the_same_debt():
    r = run([(0, "a", 9), (4, "a", 9)])
    assert list(r.unpaid) == [0.0, 0.0]


def test_no_outcome_without_enough_later_sheets():
    r = run([(28, "a", 9)])
    assert r.unpaid.isna().all()


def test_past_outcome_hidden_until_its_window_closed():
    r = run([(0, "a", 9), (4, "a", 37), (5, "a", 9), (12, "a", 9)])
    assert r.unpaid_rate_1y.isna()[1]        # day 35: first bill still open
    assert r.unpaid_1y[2] == 1               # day 84: now known


def test_features_do_not_change_when_the_future_is_removed():
    rows = [(0, "a", 9), (4, "a", 37), (5, "a", 9), (12, "a", 9), (16, "a", 37), (20, "a", 12)]
    full = run(rows)
    for w in (5, 12):
        cut = f.build(f.clean(sheet([x for x in rows + filler() if x[0] <= w])))
        cut = cut[cut.account == "a"].iloc[-1]
        same = full[full.day == cut.day].iloc[0]
        pd.testing.assert_series_equal(cut[f.FEATURES], same[f.FEATURES], check_names=False)
