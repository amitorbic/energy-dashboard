"""
Shadow settlement: our supply for a month, read from Hedging (hedge_book) and DAM (dam_purchases).
Nothing is written there.

Formulas see it as {Supply LZ Houston}, {Supply HB Houston} ...: MWh for every 15 minutes, sales as minus.
A sleeve fee is a cost on every MWh traded, bought or sold.
"""
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.delivery_hours import BLOCKS, hour_in_block, hours_of, load_full_holidays, signed

ZONES = ("Houston", "North", "South", "West")
SUPPLY_NAMES = {f"{kind}_{z.upper()}": f"Supply {kind} {z}" for z in ZONES for kind in ("LZ", "HB")}


def build_supply(hedges: list[dict], dam: list[dict], holidays: set, first: date, last: date) -> dict:
    """series: location name -> day -> MWh per 15 minutes; trades: one line per deal and location; left_out: reasons."""
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    hours = {d: hours_of(d) for d in days}
    series = {n: {d: [0.0] * (4 * len(hours[d])) for d in days} for n in SUPPLY_NAMES.values()}
    trades: dict[tuple, dict] = {}
    left_out: list[str] = []

    def add(kind: str, deal: str, location: str, day: date, position: int, mw: float, price: float,
            fee_rate) -> None:
        t = trades.setdefault((kind, deal, location), {
            "kind": kind, "deal": deal, "location": location, "zone": location[3:].capitalize(), "mwh": 0.0, "amount": 0.0,
            "fee": None, "no_fee_mwh": 0.0})
        t["mwh"] += mw
        t["amount"] += mw * price
        if fee_rate is None:
            t["no_fee_mwh"] += abs(mw)
        else:
            t["fee"] = (t["fee"] or 0.0) + abs(mw) * float(fee_rate)
        quarters = series[SUPPLY_NAMES[location]][day]
        for q in range(position * 4, position * 4 + 4):
            quarters[q] += mw / 4

    for h in hedges:
        if h["location"] not in SUPPLY_NAMES:
            left_out.append(f"Deal {h['deal_number']} has no hub or load zone in Hedging.")
            continue
        if h["block_type"] not in BLOCKS:
            left_out.append(f"Deal {h['deal_number']} is {h['block_type']}, so its hours are not known.")
            continue
        price = float(h["price"])
        if h["instrument_type"] == "HEAT_RATE" and h["hr_value"] is not None and h["gas_price"] is not None:
            price = float(h["hr_value"]) * float(h["gas_price"])
        for d in days:
            if h["delivery_start"] <= d <= h["delivery_end"]:
                for i, he in enumerate(hours[d]):
                    if hour_in_block(d, he, h["block_type"], holidays):
                        add("block", h["deal_number"], h["location"], d, i, signed(h["volume_mw"], h.get("buy_sell")), price,
                            h.get("sleeve_fee"))
    for r in dam:
        deal = r["deal_number"] or "No deal number"
        where = f"Deal {deal}, {r['oper_date']} hour {r['hour_ending']}"
        if r["location"] not in SUPPLY_NAMES:
            left_out.append(f"{where}: no hub or load zone.")
        elif r["volume_mw"] is None or r["dam_price"] is None:
            left_out.append(f"{where}: no volume or price.")
        elif r["hour_ending"] not in hours[r["oper_date"]]:
            left_out.append(f"{where}: that hour does not exist on this day.")
        else:
            for i, he in enumerate(hours[r["oper_date"]]):
                if he == r["hour_ending"]:
                    add("dam", deal, r["location"], r["oper_date"], i, signed(r["volume_mw"], r["buy_sell"]), float(r["dam_price"]),
                        r.get("sleeve_fee"))
    return {"series": series, "left_out": left_out,
            "trades": sorted(trades.values(), key=lambda t: (ZONES.index(t["zone"]), t["location"], t["kind"], t["deal"]))}


async def load_supply(db: AsyncSession, first: date, last: date) -> dict:
    dates = {"a": first, "b": last}
    hedges = await db.execute(text(
        "SELECT deal_number, delivery_start, delivery_end, block_type, location, volume_mw, price, instrument_type, "
        "hr_value, gas_price, buy_sell, sleeve_fee FROM hedge_book WHERE delivery_start <= :b AND delivery_end >= :a"), dates)
    dam = await db.execute(text(
        "SELECT oper_date, hour_ending, location, volume_mw, dam_price, deal_number, buy_sell, sleeve_fee FROM dam_purchases "
        "WHERE oper_date BETWEEN :a AND :b"), dates)
    return build_supply([dict(r) for r in hedges.mappings()], [dict(r) for r in dam.mappings()],
                        await load_full_holidays(db), first, last)
