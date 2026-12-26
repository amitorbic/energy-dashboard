import os
from datetime import date, timedelta

os.environ.setdefault("DB_NAME", "test_db")
from monitoring import checkpoint_runner as cr


def test_pick_publication_prefers_latest_before_7am():
    d = date(2026, 1, 5)
    rows = [
        (d, 1, timedelta(hours=5), {"NORTH": 1.0}),
        (d, 1, timedelta(hours=6), {"NORTH": 2.0}),
        (d, 1, timedelta(hours=8), {"NORTH": 9.0}),
    ]
    assert cr.pick_publication(rows)[(d, 1)] == {"NORTH": 2.0}


def test_pick_publication_falls_back_to_latest_when_none_before_7am():
    d = date(2026, 1, 5)
    rows = [(d, 1, timedelta(hours=8), {"N": 1.0}), (d, 1, timedelta(hours=9), {"N": 2.0})]
    assert cr.pick_publication(rows)[(d, 1)] == {"N": 2.0}


def test_forecast_day_applies_share_and_level():
    d = date(2026, 1, 5)
    share = {("NORTH", 1, d.weekday(), he): 0.01 for he in range(1, 25)}
    lfc = {he: {"NORTH": 1000.0} for he in range(1, 25)}
    assert cr.forecast_day_mwh(lfc, d, share, {"NORTH": 2.0})["NORTH"] == 24 * 1000 * 0.01 * 2.0
    assert cr.forecast_day_mwh(lfc, d, share, {})["NORTH"] == 24 * 10.0


def test_forecast_day_needs_all_24_hours():
    d = date(2026, 1, 5)
    assert cr.forecast_day_mwh({1: {"N": 1.0}}, d, {}, {}) == {}


def test_grade_no_shape_is_red():
    assert cr.grade_company_forecast(None, False, [])[0] == "RED"


def test_grade_stale_level_is_red_even_if_accurate():
    assert cr.grade_company_forecast(40, True, [1.0, 2.0])[0] == "RED"


def test_grade_fresh_and_accurate_is_green():
    assert cr.grade_company_forecast(3, True, [2.0, 4.0])[0] == "GREEN"


def test_grade_accuracy_bands():
    assert cr.grade_company_forecast(3, True, [7.0])[0] == "YELLOW"
    assert cr.grade_company_forecast(3, True, [15.0])[0] == "RED"


def test_grade_no_comparable_days_is_yellow_when_fresh():
    assert cr.grade_company_forecast(3, True, [])[0] == "YELLOW"


def test_waiting_for_data_when_no_recent_settled_load():
    import asyncio

    class Cur:
        def __init__(self): self.q = ""
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def execute(self, q, args=None): self.q = q
        async def fetchall(self): return []
        async def fetchone(self):
            return (date(2021, 2, 1),) if "MAX(oper_date)" in self.q else None

    class Conn:
        def cursor(self): return Cur()

    r = asyncio.run(cr.checkpoint_1_company_forecast(Conn()))
    assert r["status"] == "YELLOW"
    assert r["message"].startswith("Waiting for company data")
    assert r["details"]["waiting_for_data"] is True
