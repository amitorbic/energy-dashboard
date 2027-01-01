from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.deal_history import read_row, record
from utils.deal_values import LOCATION_TO_ZONE, blank, clean
from utils.delivery_hours import block_hours, load_full_holidays, signed

COLUMNS = ("deal_number", "trade_date", "delivery_start", "delivery_end", "block_type", "location", "zone", "volume_mw",
           "price", "buy_sell", "instrument_type", "hr_value", "gas_price", "sleeve_fee", "counterparty",
           "source", "notes")
_NAMES = {"deal_number": "Deal number", "trade_date": "Trade date", "delivery_start": "Delivery start",
          "delivery_end": "Delivery end", "block_type": "Block type", "location": "Location", "volume_mw": "Volume",
          "price": "Price", "buy_sell": "Buy/Sell", "instrument_type": "Instrument", "hr_value": "Heat rate",
          "gas_price": "Gas price", "sleeve_fee": "Sleeve fee", "counterparty": "Counterparty", "source": "Source"}


def hedge_values(data: dict) -> dict:
    """The form's values as the database keeps them, or a 400 that says what is wrong."""
    data = {"block_type": "7x16", "instrument_type": "FIXED", "source": "BILATERAL", "buy_sell": "Buy",
            **{k: v for k, v in data.items() if not blank(v)}}
    values = {"notes": str(data["notes"]) if data.get("notes") else None}
    for field, name in _NAMES.items():
        try:
            values[field] = clean(field, data.get(field))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"{name}: {e}")
    for field in ("deal_number", "trade_date", "delivery_start", "delivery_end", "volume_mw", "price"):
        if values[field] is None:
            raise HTTPException(status_code=400, detail=f"{_NAMES[field]} is required")
    if values["volume_mw"] <= 0:
        raise HTTPException(status_code=400, detail="Volume must be greater than 0")
    if values["price"] <= 0:
        raise HTTPException(status_code=400, detail="Price must be greater than 0")
    if values["delivery_end"] < values["delivery_start"]:
        raise HTTPException(status_code=400, detail="Delivery end is before delivery start")
    values["zone"] = LOCATION_TO_ZONE.get(values["location"]) or str(data.get("zone") or "").strip().upper()
    if values["zone"] not in LOCATION_TO_ZONE.values():
        raise HTTPException(status_code=400, detail="Location is required")
    return values


async def _number_is_free(db: AsyncSession, deal_number: str, own_id: int = 0) -> None:
    taken = await db.execute(text("SELECT id FROM hedge_book WHERE deal_number = :dn AND id != :id"),
                             {"dn": deal_number, "id": own_id})
    if taken.fetchone():
        raise HTTPException(status_code=400, detail=f"Deal number {deal_number} already exists")


async def add_hedge(data: dict, who: str, db: AsyncSession):
    values = hedge_values(data)
    await _number_is_free(db, values["deal_number"])
    added = await db.execute(text(
        f"INSERT INTO hedge_book ({', '.join(COLUMNS)}) VALUES ({', '.join(':' + c for c in COLUMNS)})"), values)
    new_id = added.lastrowid
    await record(db, "HEDGE", "ADDED", who, None, await read_row(db, "HEDGE", new_id))
    await db.commit()
    return {"id": new_id, "status": "created", "deal_number": values["deal_number"]}


async def get_hedges(
    zone: str, block_type: str, instrument_type: str, db: AsyncSession
):
    conditions = []
    params = {}

    if zone:
        conditions.append("zone = :zone")
        params["zone"] = zone
    if block_type:
        conditions.append("block_type = :block_type")
        params["block_type"] = block_type
    if instrument_type:
        conditions.append("instrument_type = :instrument_type")
        params["instrument_type"] = instrument_type

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    result = await db.execute(
        text(f"""
        SELECT
            id, deal_number, trade_date, delivery_start, delivery_end,
            block_type, location,zone, volume_mw, price, buy_sell, instrument_type,
            hr_value, gas_price, sleeve_fee, counterparty, source, notes,
            entered_at,
            CASE
                WHEN instrument_type = 'HEAT_RATE' AND hr_value IS NOT NULL AND gas_price IS NOT NULL
                THEN ROUND(hr_value * gas_price, 4)
                ELSE price
            END as effective_price,
            DATEDIFF(delivery_end, delivery_start) + 1 as delivery_days
        FROM hedge_book
        {where}
        ORDER BY delivery_start, zone, block_type
    """),
        params,
    )

    return [dict(row) for row in result.mappings()]


async def get_hedge(hedge_id: int, db: AsyncSession):
    result = await db.execute(
        text("""
        SELECT * FROM hedge_book WHERE id = :id
    """),
        {"id": hedge_id},
    )
    row = result.mappings().fetchone()
    return dict(row) if row else None


async def update_hedge(hedge_id: int, data: dict, who: str, db: AsyncSession):
    before = await read_row(db, "HEDGE", hedge_id)
    if not before:
        raise HTTPException(status_code=404, detail="Hedge not found")
    values = hedge_values({"sleeve_fee": before["sleeve_fee"], **data, "buy_sell": data.get("buy_sell") or before["buy_sell"]})
    await _number_is_free(db, values["deal_number"], hedge_id)
    await db.execute(text(f"UPDATE hedge_book SET {', '.join(f'{c} = :{c}' for c in COLUMNS)} WHERE id = :id"),
                     {**values, "id": hedge_id})
    await record(db, "HEDGE", "CHANGED", who, before, await read_row(db, "HEDGE", hedge_id))
    await db.commit()


async def delete_hedge(hedge_id: int, who: str, db: AsyncSession):
    before = await read_row(db, "HEDGE", hedge_id)
    if not before:
        raise HTTPException(status_code=404, detail="Hedge not found")
    await db.execute(text("DELETE FROM hedge_book WHERE id = :id"), {"id": hedge_id})
    await record(db, "HEDGE", "DELETED", who, before, None)
    await db.commit()


def total_mwh(deals: list[dict], full_holidays: set) -> float:
    """MWh of the book over the hours each block really has. Sales take away; HOURLY deals have no known hours."""
    return sum(signed(d["volume_mw"], d["buy_sell"])
               * block_hours(d["block_type"], d["delivery_start"], d["delivery_end"], full_holidays) for d in deals)


async def get_hedge_summary(zone: str, db: AsyncSession):
    zone_filter = "AND zone = :zone" if zone else ""
    params = {"zone": zone} if zone else {}

    # Summary by zone + block type
    by_zone = await db.execute(
        text(f"""
        SELECT
            zone,
            block_type,
            buy_sell,
            instrument_type,
            COUNT(*)                    as deals,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))              as total_mw,
            AVG(price)                  as avg_price,
            MIN(delivery_start)         as earliest_delivery,
            MAX(delivery_end)           as latest_delivery
        FROM hedge_book
        WHERE 1=1 {zone_filter}
        GROUP BY zone, block_type, buy_sell, instrument_type
        ORDER BY zone, block_type, buy_sell
    """),
        params,
    )

    # Monthly breakdown
    monthly = await db.execute(
        text(f"""
        SELECT
            DATE_FORMAT(delivery_start, '%Y-%m') as month,
            zone,
            block_type,
            buy_sell,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))              as total_mw,
            AVG(price)                  as avg_price,
            COUNT(*)                    as deals
        FROM hedge_book
        WHERE 1=1 {zone_filter}
        GROUP BY DATE_FORMAT(delivery_start, '%Y-%m'), zone, block_type, buy_sell
        ORDER BY month, zone
    """),
        params,
    )

    # Overall stats
    stats = await db.execute(
        text(f"""
        SELECT
            COUNT(*)                    as total_deals,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))              as total_mw,
            AVG(CASE WHEN buy_sell = 'Buy' THEN price END) as avg_portfolio_price,
            MIN(delivery_start)         as earliest_delivery,
            MAX(delivery_end)           as latest_delivery,
            COUNT(DISTINCT zone)        as zones_hedged,
            COUNT(DISTINCT deal_number) as unique_deals
        FROM hedge_book
        WHERE 1=1 {zone_filter}
    """),
        params,
    )

    stats_row = stats.mappings().fetchone()
    deals = await db.execute(
        text(f"SELECT volume_mw, buy_sell, block_type, delivery_start, delivery_end FROM hedge_book WHERE 1=1 {zone_filter}"),
        params,
    )
    mwh = total_mwh([dict(r) for r in deals.mappings()], await load_full_holidays(db))

    return {
        "stats": {**(dict(stats_row) if stats_row else {}), "total_mwh": mwh},
        "by_zone": [dict(r) for r in by_zone.mappings()],
        "monthly": [dict(r) for r in monthly.mappings()],
    }
