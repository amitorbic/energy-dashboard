"""Portfolio > Price Forecasting reads the model files and never touches the pricing engine."""
import asyncio
from datetime import date
from types import SimpleNamespace

import pytest

from controllers import price_forecasting as pf


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(pf, "DATA", tmp_path)
    (tmp_path / "backtest_HB_NORTH.csv").write_text(
        "date,he,actual,model,yesterday\n2025-12-31,1,10,12,0\n2026-01-01,2,20,17,0\n2026-01-01,1,,30,0\n")
    return tmp_path


def test_latest_day_by_default_and_hours_in_order(data):
    r = pf.get_hourly("dam", "HB_NORTH", None)
    assert (r["date"], r["first_date"], r["last_date"]) == ("2026-01-01", "2025-12-31", "2026-01-01")
    assert r["hours"] == [{"hour_ending": 1, "forecast": 30.0, "actual": None},
                          {"hour_ending": 2, "forecast": 17.0, "actual": 20.0}]
    # an hour with no actual price yet is left out of the comparison
    assert r["day"] == {"hours": 1, "avg_forecast": 17.0, "avg_actual": 20.0, "avg_miss": 3.0}
    assert [y["year"] for y in r["years"]] == ["2025", "2026"]


def test_missing_file_or_day_is_empty(data):
    assert pf.get_hourly("rtm", "LZ_NORTH", None)["last_date"] is None
    assert pf.get_hourly("dam", "HB_NORTH", date(2020, 1, 1))["hours"] == []


class FakeDb:
    def __init__(self, dates, rows):
        self.results = [SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: dates)),
                        SimpleNamespace(mappings=lambda: SimpleNamespace(all=lambda: rows))]
        self.sql = []

    async def execute(self, statement, params):
        self.sql.append(str(statement))
        return self.results.pop(0)


def test_forward_prices_from_heat_rates():
    d = date(2026, 12, 24)
    row = {"delivery_month": date(2027, 1, 1), "gas_price": 3.0, "peak_price": 31.66, "off_peak_price": 33.6,
           **{f"hr_{b}": 10.0 for b in pf.BLOCKS}}
    db = FakeDb([d], [row])
    month = asyncio.run(pf.get_forward(db, "North", None))["months"][0]
    assert month["prices"] == {"5x16": 31.66, "wrap": 33.6, "2x16": 30.0, "7x8": 30.0, "7x24": 30.0, "7x16": 30.0}
    assert all("ice_heat_rates" in s for s in db.sql)


def test_forward_unknown_trade_date():
    with pytest.raises(pf.HTTPException):
        asyncio.run(pf.get_forward(FakeDb([date(2026, 12, 24)], []), "North", date(2026, 12, 25)))
