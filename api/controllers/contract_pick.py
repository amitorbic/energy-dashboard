"""Which contract a bill uses.

Rule (user): a bill always uses the contract that is active for the period
being billed. A bill for July 2021 never uses a contract that starts in
July 2025.

contract_for_period() picks, among the ESI's active contracts whose dates
overlap the service period (same overlap test as the energy charge):
  1. the one in force on the service end date (newest start if several),
  2. else the one that starts last within the period.
The default contract (account_type='default') is the fallback: it is picked
only when no other active contract overlaps the period (user, 2026-12-23).
None when no active contract overlaps the period.
"""
from datetime import date, datetime
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


def _to_date(v) -> Optional[date]:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10] if fmt == "%Y-%m-%d" else s, fmt).date()
        except ValueError:
            pass
    return None


def pick(rows: list, svc_start: date, svc_end: date) -> Optional[dict]:
    """Pure part of contract_for_period: rows are contract dicts with
    contract_start_date / contract_end_date (date or text) and serial."""
    overlapping = []
    for c in rows:
        start = _to_date(c.get("contract_start_date"))
        if start is None:
            continue
        end = _to_date(c.get("contract_end_date"))
        ov_start = max(start, svc_start)
        ov_end = min(end if end else svc_end, svc_end)
        if (ov_end - ov_start).days <= 0:
            continue
        in_force = start <= svc_end and (end is None or end >= svc_end)
        real = (c.get("account_type") or "").lower() != "default"
        overlapping.append((real, in_force, start, c.get("serial") or 0, c))
    if not overlapping:
        return None
    overlapping.sort(key=lambda t: (t[0], t[1], t[2], t[3]), reverse=True)
    return overlapping[0][4]


async def contract_for_period(db: AsyncSession, esi_id: str,
                              svc_start: Optional[date], svc_end: Optional[date]) -> Optional[dict]:
    if not esi_id or svc_start is None or svc_end is None:
        return None
    r = await db.execute(text("""
        SELECT * FROM contract_renewal
        WHERE premise_id = :esi AND status = 'active'
    """), {"esi": esi_id})
    rows = [dict(m) for m in r.mappings().fetchall()]
    return pick(rows, _to_date(svc_start), _to_date(svc_end))
