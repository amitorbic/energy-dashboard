"""What each value of a deal may be, wherever it comes from: a form, a sheet or a confirmation.

A value that is unclear is never guessed: clean() raises ValueError with a sentence a person can act on.
"""
import re
from datetime import date, datetime, time, timedelta

LOCATION_TO_ZONE = {f"{kind}_{zone}": zone for kind in ("HB", "LZ") for zone in ("HOUSTON", "NORTH", "SOUTH", "WEST")}
_SHORT_ZONES = {f"{zone[0]}{word}": f"{kind}_{zone}" for word, kind in (("LZ", "LZ"), ("HUB", "HB"))
                for zone in ("HOUSTON", "NORTH", "SOUTH", "WEST")}  # NLZ, NHUB
BLOCK_TYPES = ("7x24", "7x16", "5x16", "2x16", "7x8", "HOURLY")
INSTRUMENTS = ("FIXED", "HEAT_RATE", "GAS_BASIS", "INDEX")
SOURCES = ("ICE", "BILATERAL", "NYMEX")
SIDES = ("Buy", "Sell")
LONGEST = {"deal_number": 50, "counterparty": 100, "notes": 500}
_LARGEST = {"volume_mw": 999999.9999, "price": 999999.9999, "hr_value": 9999.9999, "gas_price": 9999.9999,
            "sleeve_fee": 999.9999}
_MONTH_FORMATS = ("%b-%y", "%b-%Y", "%b %y", "%b %Y", "%B %Y", "%B-%Y", "%B %y", "%Y-%m", "%m/%Y")
_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%d-%b-%y", "%d-%b-%Y", "%d %b %Y", "%d %B %Y",
                 "%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y", "%Y%m%d")
_BLOCK_WORDS = {"ATC": "7x24", "RTC": "7x24", "AROUNDTHECLOCK": "7x24", "2X16H": "2x16", "HOURLY": "HOURLY",
                **{b.upper(): b for b in BLOCK_TYPES}}


def blank(raw) -> bool:
    return raw is None or (isinstance(raw, float) and raw != raw) or not str(raw).strip()


def _year_ok(d: date) -> date:
    if not 2000 <= d.year <= date.today().year + 20:
        raise ValueError(f"{d:%Y-%m-%d} does not look like a deal's date")
    return d


def to_date(raw) -> date:
    if isinstance(raw, datetime):
        if raw.time() != time(0):
            raise ValueError(f'"{raw}" has a time in it: give the date and the hour ending separately')
        return _year_ok(raw.date())
    if isinstance(raw, date):
        return _year_ok(raw)
    t = re.sub(r"\s+", " ", str(raw).strip()).removesuffix(" 00:00:00").removesuffix("T00:00:00")
    for f in _DATE_FORMATS:
        try:
            return _year_ok(datetime.strptime(t, f).date())
        except ValueError as e:
            if "does not look like" in str(e):
                raise
    raise ValueError(f'"{t}" is not a date we can read: write it like 2021-07-31')


def to_month(raw) -> tuple[date, date]:
    """First and last day of a month written like Jul-21 or Jul'21, or of a year written like Cal'21."""
    first = None
    if isinstance(raw, (date, datetime)):
        first = to_date(raw)
        if first.day != 1:
            raise ValueError(f'"{first}" is a day, not a month: give a delivery start and end')
    else:
        t = re.sub(r"\s+", " ", str(raw).strip()).replace("’", "'")
        year = re.fullmatch(r"(?i)cal(?:endar)?[\s'\-]*(20)?(\d\d)", t)
        if year:
            return _year_ok(date(2000 + int(year[2]), 1, 1)), date(2000 + int(year[2]), 12, 31)
        t = re.sub(r"(?i)^sept\b", "Sep", re.sub(r"\s*'\s*", "-", t))
        for f in _MONTH_FORMATS:
            try:
                first = _year_ok(datetime.strptime(t, f).date())
                break
            except ValueError:
                continue
    if first is None:
        raise ValueError(f'"{raw}" is not a month we can read: write it like Jul-2021')
    return first, (first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)


def to_number(raw) -> float:
    if isinstance(raw, bool):
        raise ValueError(f'"{raw}" is not a number')
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        t = re.sub(r"(?i)\$|,|\s|/?mwh?$|/mmbtu$", "", str(raw).strip())
        if re.fullmatch(r"\(.+\)", t):  # accountants' minus
            t = "-" + t[1:-1]
        if not re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", t):
            raise ValueError(f'"{raw}" is not a number')
        value = float(t)
    if value != value or abs(value) == float("inf"):
        raise ValueError(f'"{raw}" is not a number')
    return round(value, 4)


def to_fee(raw) -> float:
    value = to_number(raw)
    if value < 0:
        raise ValueError("a fee cannot be below 0")
    return value


def to_hour(raw) -> int:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw).is_integer():
        he = int(raw)
    else:
        m = re.fullmatch(r"(?i)(?:he|hour ending|hour|hr)?[\s.]*0*(\d{1,2})", str(raw).strip())
        if not m:
            raise ValueError(f'"{raw}" is not an hour ending: write it as 1 to 24')
        he = int(m.group(1))
    if he == 0:
        raise ValueError("Hour 0: does this sheet count hours by their start? Write hour ending, 1 to 24")
    if not 1 <= he <= 24:
        raise ValueError(f'"{raw}" is not an hour ending: write it as 1 to 24')
    return he


def to_location(raw) -> str:
    words = [w for w in re.split(r"[^A-Z0-9]+", str(raw).upper()) if w]
    if len(words) == 1 and words[0] in _SHORT_ZONES:
        return _SHORT_ZONES[words[0]]
    zones = [w for w in words if w in ("HOUSTON", "NORTH", "SOUTH", "WEST")]
    rest = [w for w in words if w not in zones and w not in ("ERCOT", "345KV", "345", "KV")]
    if len(zones) == 1:
        if rest in (["HB"], ["HUB"]):
            return f"HB_{zones[0]}"
        if rest in (["LZ"], ["ZONE"], ["LOAD", "ZONE"]):
            return f"LZ_{zones[0]}"
        if not rest:
            raise ValueError(f'"{str(raw).strip()}": is it the hub (HB_{zones[0]}) or the load zone (LZ_{zones[0]})?')
    raise ValueError(f'"{str(raw).strip()}" is not a location we know: use one of {", ".join(LOCATION_TO_ZONE)}')


def to_block(raw) -> str:
    t = re.sub(r"[\s\-_]+", "", str(raw).upper()).replace("×", "X")
    if t in _BLOCK_WORDS:
        return _BLOCK_WORDS[t]
    raise ValueError(f'"{str(raw).strip()}" can mean more than one block: use one of {", ".join(BLOCK_TYPES[:-1])}')


def to_side(raw) -> str:
    t = str(raw).strip().upper()
    if t in ("BUY", "B", "PURCHASE", "BOUGHT", "BUYS"):
        return "Buy"
    if t in ("SELL", "S", "SALE", "SOLD", "SELLS"):
        return "Sell"
    raise ValueError(f'"{str(raw).strip()}" is not Buy or Sell')


def _one_of(options, label):
    def read(raw):
        t = re.sub(r"[\s\-]+", "_", str(raw).strip().upper())
        if t not in options:
            raise ValueError(f'"{str(raw).strip()}" is not a {label}: use one of {", ".join(options)}')
        return t
    return read


def _words(raw) -> str:
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)  # a deal number typed as a number in Excel
    return re.sub(r"\s+", " ", str(raw)).strip()


READERS = {
    "deal_number": _words, "counterparty": _words, "notes": _words,
    "trade_date": to_date, "delivery_start": to_date, "delivery_end": to_date, "oper_date": to_date,
    "block_type": to_block, "hour_ending": to_hour, "location": to_location, "buy_sell": to_side,
    "volume_mw": to_number, "price": to_number, "hr_value": to_number, "gas_price": to_number,
    "sleeve_fee": to_fee,
    "instrument_type": _one_of(INSTRUMENTS, "instrument"), "source": _one_of(SOURCES, "source"),
}


def clean(field: str, raw):
    """The value as the database keeps it, None when blank. The database cuts what does not fit without saying so,
    so what is too long or too large is refused here."""
    if blank(raw):
        return None
    value = READERS[field](raw)
    if field in LONGEST and len(value) > LONGEST[field]:
        raise ValueError(f"{len(value)} characters is too long: at most {LONGEST[field]}")
    if field in _LARGEST and abs(value) > _LARGEST[field]:
        raise ValueError(f"{value:,.4f} is too large")
    return value
