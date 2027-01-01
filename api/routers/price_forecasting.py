from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.price_forecasting import get_forward, get_hourly
from utils.database import get_db

router = APIRouter(prefix="/portfolio/price-forecasting", tags=["Price Forecasting"])
Hub = Literal["North", "Houston", "South", "West"]
Point = Literal["HB_NORTH", "HB_HOUSTON", "HB_SOUTH", "HB_WEST", "LZ_NORTH", "LZ_HOUSTON", "LZ_SOUTH",
                "LZ_WEST", "LZ_AEN", "LZ_CPS", "LZ_LCRA", "LZ_RAYBN"]


@router.get("/hourly")
def hourly(market: Literal["dam", "rtm"], point: Point = "HB_NORTH",
           day: date | None = Query(None, alias="date")):
    """Hourly DAM or RTM forecast for one delivery day, with the actual price where known."""
    return get_hourly(market, point, day)


@router.get("/forward")
async def forward(hub: Hub = "North", trade_date: date | None = None, db: AsyncSession = Depends(get_db)):
    """ICE forward prices and heat rates by delivery month for one trade date."""
    return await get_forward(db, hub, trade_date)
