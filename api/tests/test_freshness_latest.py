import asyncio, datetime as dt
from utils.reference_freshness import get_latest_publication


class _R:
    def __init__(self, row): self._row = row
    def fetchone(self): return self._row


class _DB:
    def __init__(self, rows): self.rows = list(rows)
    async def execute(self, *_a, **_k):
        r = self.rows.pop(0)
        if isinstance(r, Exception): raise r
        return _R(r)


def test_oldest_of_newest_and_missing_table():
    db = _DB([(dt.date(2026, 12, 18),), (dt.date(2026, 12, 17), dt.time(7, 0)), RuntimeError("no table")])
    out = asyncio.run(get_latest_publication(db, [("a", "d", None), ("b", "d", "t"), ("c", "d", None)]))
    assert out["data_as_of"].startswith("2026-12-17T07:00")
    assert out["sources"]["c"]["last_updated"] is None


def test_nothing_available_is_null():
    out = asyncio.run(get_latest_publication(_DB([(None,)]), [("a", "d", None)]))
    assert out["data_as_of"] is None
