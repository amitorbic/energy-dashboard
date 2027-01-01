"""Every change to a deal in Hedging or DAM, kept in deal_history (migration 104)."""
import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

TABLES = {"HEDGE": "hedge_book", "DAM": "dam_purchases"}


async def read_row(db: AsyncSession, book: str, row_id: int) -> dict | None:
    row = (await db.execute(text(f"SELECT * FROM {TABLES[book]} WHERE id = :id FOR UPDATE"), {"id": row_id})).mappings().first()
    return dict(row) if row else None


async def record(db: AsyncSession, book: str, action: str, who: str, before: dict | None, after: dict | None) -> None:
    """Goes into the caller's transaction, so the change and its history are saved together or not at all."""
    row = after or before or {}
    await db.execute(text(
        "INSERT INTO deal_history (book, row_id, deal_number, action, before_json, after_json, load_id, who) "
        "VALUES (:book, :row_id, :deal, :action, :before, :after, :load_id, :who)"), {
        "book": book, "row_id": row.get("id"), "deal": row.get("deal_number"), "action": action,
        "before": json.dumps(before, default=str) if before else None,
        "after": json.dumps(after, default=str) if after else None,
        "load_id": row.get("load_id"), "who": who})


def who_is(user: dict) -> str:
    return str(user.get("username") or user.get("sub") or "")[:100]
