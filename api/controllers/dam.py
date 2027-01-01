from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.deal_history import read_row, record
from utils.deal_reader import NeedsColumns, read_sheet
from utils.deal_values import LOCATION_TO_ZONE, clean
from utils.delivery_hours import hours_of

_NAMES = {"oper_date": "Operating date", "hour_ending": "Hour ending", "location": "Location", "volume_mw": "Volume",
          "price": "Price", "deal_number": "Deal number", "counterparty": "Counterparty", "buy_sell": "Buy/Sell",
          "sleeve_fee": "Sleeve fee"}


def dam_hour(raw: dict) -> dict:
    """One hour's values as the database keeps them, or ValueError with what is wrong. A price of 0 or below is real."""
    values = {}
    for field, name in _NAMES.items():
        try:
            values[field] = clean(field, raw.get(field))
        except ValueError as e:
            raise ValueError(f"{name}: {e}")
    values["buy_sell"] = values["buy_sell"] or "Buy"
    for field in ("oper_date", "hour_ending", "location", "volume_mw", "price"):
        if values[field] is None:
            raise ValueError(f"{_NAMES[field]} is missing")
    if values["volume_mw"] <= 0:
        raise ValueError("Volume must be greater than 0. For a sale, choose Sell")
    if values["hour_ending"] not in hours_of(values["oper_date"]):
        raise ValueError("this hour does not exist on this day (the clocks change)")
    return values


async def _save_hour(db: AsyncSession, values: dict, source: str, who: str) -> str:
    """The same deal, hour, location and side is one row: saving it again changes it. Another deal gets its own row.
    A sleeve fee already there stays when none is given."""
    found = await db.execute(text(
        "SELECT id FROM dam_purchases WHERE oper_date = :oper_date AND hour_ending = :hour_ending AND location = :location "
        "AND deal_number <=> :deal_number AND buy_sell = :buy_sell"), values)
    row_id = found.scalar()
    values = {**values, "zone": LOCATION_TO_ZONE[values["location"]], "source": source}
    if row_id:
        before = await read_row(db, "DAM", row_id)
        await db.execute(text(
            "UPDATE dam_purchases SET volume_mw = :volume_mw, dam_price = :price, counterparty = :counterparty, "
            "zone = :zone, source = :source, sleeve_fee = COALESCE(:sleeve_fee, sleeve_fee) WHERE id = :id"), {**values, "id": row_id})
        after = await read_row(db, "DAM", row_id)
        if after != before:
            await record(db, "DAM", "CHANGED", who, before, after)
        return "updated"
    added = await db.execute(text(
        "INSERT INTO dam_purchases (oper_date, hour_ending, zone, location, volume_mw, dam_price, deal_number, "
        "counterparty, buy_sell, source, sleeve_fee) VALUES (:oper_date, :hour_ending, :zone, :location, :volume_mw, :price, "
        ":deal_number, :counterparty, :buy_sell, :source, :sleeve_fee)"), values)
    await record(db, "DAM", "ADDED", who, None, await read_row(db, "DAM", added.lastrowid))
    return "inserted"


async def add_dam_entry(data: dict, who: str, db: AsyncSession):
    """Save one hour, or a full day as hours: {"1": {"volume_mw": 10, "dam_price": 25.5}, ...}. All of it or none."""
    hours = data.get("hours") or {str(data.get("hour_ending", 1)): data}
    rows = []
    for he, vals in sorted(hours.items(), key=lambda h: int(h[0])):
        if data.get("hours") and not float(vals.get("volume_mw") or 0):
            continue
        try:
            rows.append(dam_hour({**data, "hour_ending": he, "volume_mw": vals.get("volume_mw"), "price": vals.get("dam_price")}))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=f"Hour {he}: {e}")
    counts = {"inserted": 0, "updated": 0}
    for values in rows:
        counts[await _save_hour(db, values, "MANUAL", who)] += 1
    await db.commit()
    if data.get("hours"):
        return {"status": "saved", **counts}
    return {"status": "saved", "hour_ending": rows[0]["hour_ending"]}


async def set_sleeve_fee(data: dict, who: str, db: AsyncSession):
    """One fee for every hour of these days, or of one deal in them. The history keeps each hour as it was."""
    try:
        first, last = clean("oper_date", data.get("first_day")), clean("oper_date", data.get("last_day"))
        deal, fee = clean("deal_number", data.get("deal_number")), clean("sleeve_fee", data.get("sleeve_fee"))
        side = "Both" if data.get("buy_sell") == "Both" else clean("buy_sell", data.get("buy_sell"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not (first and last and side) or fee is None:
        raise HTTPException(status_code=400, detail="Give the first day, the last day, buys or sales, and the fee (0 for none)")
    if last < first:
        raise HTTPException(status_code=400, detail="The last day is before the first day")
    where = "oper_date BETWEEN :a AND :b" + (" AND deal_number = :deal" if deal else "") \
        + (" AND buy_sell = :side" if side != "Both" else "")
    rows = [dict(r) for r in (await db.execute(text(f"SELECT * FROM dam_purchases WHERE {where} FOR UPDATE"),
                                               {"a": first, "b": last, "deal": deal, "side": side})).mappings()]
    if not rows:
        raise HTTPException(status_code=404, detail="There are no DAM hours like that")
    changed = [r for r in rows if r["sleeve_fee"] is None or float(r["sleeve_fee"]) != fee]
    for before in changed:
        await db.execute(text("UPDATE dam_purchases SET sleeve_fee = :fee WHERE id = :id"), {"fee": fee, "id": before["id"]})
        await record(db, "DAM", "CHANGED", who, before, {**before, "sleeve_fee": f"{fee:.4f}"})
    await db.commit()
    return {"hours": len(rows), "changed": len(changed)}


async def get_dam_entries(oper_date: str, location: str, db: AsyncSession):
    conditions = []
    params = {}

    if oper_date:
        conditions.append("oper_date = :oper_date")
        params["oper_date"] = oper_date
    if location:
        conditions.append("CONVERT(location USING utf8mb4) = :location")
        params["location"] = location

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    result = await db.execute(
        text(
            f"""
        SELECT
            id, oper_date, hour_ending, zone, location,
            volume_mw, dam_price, deal_number,
            counterparty, buy_sell, source, sleeve_fee, created_at,
            ROUND(IF(buy_sell = 'Sell', -volume_mw, volume_mw) * dam_price, 2) as total_cost
        FROM dam_purchases
        {where}
        ORDER BY oper_date DESC, location, hour_ending
    """
        ),
        params,
    )

    return [dict(row) for row in result.mappings()]


async def delete_dam_entry(dam_id: int, who: str, db: AsyncSession):
    before = await read_row(db, "DAM", dam_id)
    if not before:
        raise HTTPException(status_code=404, detail="DAM entry not found")
    await db.execute(text("DELETE FROM dam_purchases WHERE id = :id"), {"id": dam_id})
    await record(db, "DAM", "DELETED", who, before, None)
    await db.commit()


async def get_dam_summary(oper_date: str, db: AsyncSession):
    date_filter = "WHERE oper_date = :d" if oper_date else ""
    params = {"d": oper_date} if oper_date else {}

    # By location summary
    by_location = await db.execute(
        text(
            f"""
        SELECT
            location,
            zone,
            COUNT(*)                as hours,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))          as total_mw,
            AVG(IF(buy_sell = 'Sell', -volume_mw, volume_mw))          as avg_mw,
            AVG(dam_price)          as avg_price,
            MIN(dam_price)          as min_price,
            MAX(dam_price)          as max_price,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw) * dam_price) as total_cost
        FROM dam_purchases
        {date_filter}
        GROUP BY location, zone
        ORDER BY zone, location
    """
        ),
        params,
    )

    # Hourly profile (for selected date)
    hourly = await db.execute(
        text(
            f"""
        SELECT
            hour_ending,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))          as total_mw,
            AVG(dam_price)          as avg_price,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw) * dam_price) as total_cost
        FROM dam_purchases
        {date_filter}
        GROUP BY hour_ending
        ORDER BY hour_ending
    """
        ),
        params,
    )

    # Overall stats
    stats = await db.execute(
        text(
            f"""
        SELECT
            COUNT(DISTINCT oper_date)   as days,
            COUNT(DISTINCT deal_number) as deals,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw))              as total_mw,
            AVG(dam_price)              as avg_dam_price,
            MIN(dam_price)              as min_price,
            MAX(dam_price)              as max_price,
            SUM(IF(buy_sell = 'Sell', -volume_mw, volume_mw) * dam_price)  as total_cost
        FROM dam_purchases
        {date_filter}
    """
        ),
        params,
    )

    stats_row = stats.mappings().fetchone()

    return {
        "stats": dict(stats_row) if stats_row else {},
        "by_location": [dict(r) for r in by_location.mappings()],
        "hourly": [dict(r) for r in hourly.mappings()],
    }


async def upload_dam_file(contents: bytes, filename: str, oper_date: str, who: str, db: AsyncSession):
    """One day's DAM sheet: hours 01 to 24 across, a volume row and a "Prices:" row per deal.
    If anything in it cannot be used, nothing is saved and every reason is listed."""
    try:
        sheet = read_sheet(contents, filename, given={"oper_date": oper_date})
    except (NeedsColumns, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    if sheet["kind"] != "HOURLY":
        raise HTTPException(status_code=400, detail="This is a block table: it goes in through Deal Entry")
    rows, errors, seen = [], [], set()
    for line in sheet["lines"]:
        where = f"Row {line['line_no']}, {line['deal_number'] or 'no deal number'}, HE{line['hour_ending'] or '?'}"
        try:
            if line["unread"]:
                raise ValueError("; ".join(line["unread"].values()))
            if not line["deal_number"]:
                raise ValueError("Deal number is missing")
            if str(line["oper_date"]) != str(oper_date):
                raise ValueError(f"it is for {line['oper_date']}, not {oper_date}")
            values = dam_hour(line)
            key = tuple(values[k] for k in ("deal_number", "hour_ending", "location", "buy_sell"))
            if key in seen:
                raise ValueError("this deal has the same hour twice")
            seen.add(key)
            rows.append(values)
        except ValueError as e:
            errors.append(f"{where}: {e}")
    counts = {"inserted": 0, "updated": 0}
    if not errors:
        for values in rows:
            counts[await _save_hour(db, values, "MIS_AUTO", who)] += 1
        await db.commit()
    return {"status": "not saved" if errors else "complete", "oper_date": oper_date, **counts,
            "skipped": len(sheet["lines"]) if errors else 0, "errors": errors}
