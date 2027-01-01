"""What a deal is worth in MTM, and how sales and DAM purchases count in Position. No database."""
import asyncio
from datetime import date

import pytest

from controllers import mtm
from controllers.portfolio import _supply_by_location

PRICES = {"HB_HOUSTON": 50.0, "LZ_HOUSTON": 55.0, "HH": 4.0}


class Db:
    """Gives calculate_mtm its deals and keeps what it saves."""
    def __init__(self, deals):
        self.deals, self.saved = deals, {}

    async def execute(self, _sql, params):
        if "mtm_value" in params:
            self.saved[params["deal_number"]] = params["mtm_value"]
        return self

    def mappings(self):
        return self.deals

    async def commit(self):
        pass


def deal(number, **changes):
    return {"deal_number": number, "delivery_start": date(2021, 7, 1), "delivery_end": date(2021, 7, 31), "block_type": "5x16",
            "zone": "HOUSTON", "location": "LZ_HOUSTON", "volume_mw": 5, "price": 40, "instrument_type": "FIXED",
            "hr_value": None, "gas_price": None, "buy_sell": "Buy", **changes}


@pytest.fixture
def run(monkeypatch):
    async def price(_db, _day, location):
        return PRICES.get(location)

    async def holidays(_db):
        return {date(2021, 7, 5)}
    monkeypatch.setattr(mtm, "get_market_price", price)
    monkeypatch.setattr(mtm, "load_full_holidays", holidays)

    def go(*deals):
        db = Db(list(deals))
        return asyncio.run(mtm.calculate_mtm(db, "2021-06-30")), db.saved
    return go


def test_mtm_counts_only_the_hours_of_the_block(run):
    _, saved = run(deal("ZONE"), deal("SALE", buy_sell="Sell"))
    assert saved == {"ZONE": 15 * 5 * 336, "SALE": -15 * 5 * 336}


def test_mtm_at_a_hub_is_hub_price_less_deal_price(run):
    _, saved = run(deal("HUB", location="HB_HOUSTON"))
    assert saved["HUB"] == 10 * 5 * 336


def test_mtm_of_a_heat_rate_deal(run):
    _, saved = run(deal("HR", instrument_type="HEAT_RATE", hr_value=10, gas_price=3))
    assert saved["HR"] == (55 - 10 * 4) * 5 * 336


def test_mtm_skips_what_it_cannot_value(run):
    done, saved = run(deal("H", block_type="HOURLY"), deal("N", location="LZ_WEST"))
    assert done["skipped_deals"] == ["H", "N"] and saved == {}


def test_position_counts_dam_hours_and_takes_sales_away():
    day = date(2026, 3, 2)
    hedges = [{"location": "LZ_NORTH", "block_type": "7x24", "volume_mw": 10, "delivery_start": day, "delivery_end": day, "buy_sell": side}
              for side in ("Buy", "Buy", "Sell")]
    dam = [{"oper_date": day, "hour_ending": 2, "location": "LZ_NORTH", "volume_mw": mw, "buy_sell": side}
           for mw, side in ((5, "Buy"), (3, "Buy"), (1, "Sell"))]
    got = _supply_by_location(hedges, set(), day, day, 1, 24, "hourly", [str(h) for h in range(24)], dam)["LZ_NORTH"]
    assert got[1] == 17 and got[0] == got[2] == 10
