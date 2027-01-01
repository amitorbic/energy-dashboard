"""Which hours a block covers. Hedging, MTM, Risk, Position, Settlement and deal entry all count with this.

Peak is hour ending 7 to 22. 5x16 is peak on weekdays that are not full ERCOT holidays, 2x16 is peak on
the other days, 7x8 is the rest of the night.
"""
from datetime import date, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

BLOCKS = ("7x24", "7x16", "5x16", "2x16", "7x8")


def _sunday(year: int, month: int, nth: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))


def hours_of(day: date) -> list[int]:
    """The hour endings of a day in order: hour 3 is skipped in March, hour 2 comes twice in November."""
    hours = list(range(1, 25))
    if day == _sunday(day.year, 3, 2):
        hours.remove(3)
    elif day == _sunday(day.year, 11, 1):
        hours.insert(2, 2)
    return hours


def hour_in_block(d: date, he: int, block_type: str, full_holidays: set) -> bool:
    peak = 7 <= he <= 22
    off_peak = he <= 6 or he >= 23
    is_weekend = d.weekday() >= 5
    is_holiday = d in full_holidays

    if block_type == "7x24":
        return True
    if block_type == "7x16":
        return peak
    if block_type == "5x16":
        return peak and not is_weekend and not is_holiday
    if block_type == "2x16":
        return peak and (is_weekend or is_holiday)
    if block_type == "7x8":
        return off_peak
    return False


def block_hours(block_type: str, start: date, end: date, full_holidays: set) -> int:
    """Hours a block delivers from start to end, both included. An HOURLY deal has no known hours: 0."""
    if block_type not in BLOCKS:
        return 0
    return sum(hour_in_block(d, he, block_type, full_holidays)
               for d in (start + timedelta(days=i) for i in range((end - start).days + 1))
               for he in hours_of(d))


def signed(volume, buy_sell) -> float:
    """MW as supply: a sale takes away."""
    return -float(volume or 0) if buy_sell == "Sell" else float(volume or 0)


async def load_full_holidays(db: AsyncSession) -> set:
    rows = await db.execute(text("SELECT observed_date FROM ercot_holidays WHERE holiday_type = 'FULL'"))
    return {d.date() if isinstance(d, datetime) else d for d in rows.scalars()}
