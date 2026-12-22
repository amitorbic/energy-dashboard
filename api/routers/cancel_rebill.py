"""Cancel / rebill bucket: utility cancel and replace documents (867 / 810),
kept apart from the normal bills until a person decides, one or many at once.
The REP's own revert / unpost lives in routers/admin_billing.py."""
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger
from controllers import cancel_rebill as rebill
from middleware.auth import require_auth
from routers.account_ledger import _out, _who
from utils.database import get_db

router = APIRouter(prefix="/billing-engine/cancel-rebill", tags=["billing-engine"])

Action = Literal["rebill", "to_adjustment", "dismiss"]


class DecideIn(BaseModel):
    action: Action = Field(..., description="rebill: bill with the corrected usage/charges "
                                            "(bill not posted yet). to_adjustment: keep the "
                                            "bill, apply the difference as an adjustment. "
                                            "dismiss: nothing to do (note required).")
    note: Optional[str] = Field(None, max_length=255)


class DecideManyIn(DecideIn):
    ids: List[int] = Field(..., min_length=1, max_length=5000)


@router.get("")
async def list_bucket(status: Optional[Literal["open", "rebilled", "to_adjustment", "dismissed", "all"]] = "open",
                      bucket: Optional[Literal["billed", "unbilled"]] = None,
                      limit: int = Query(500, ge=1, le=5000),
                      db: AsyncSession = Depends(get_db)):
    """The cancel/rebill bucket (default: open items), with the bill each one
    points at as it stands now. bucket=billed: that period has a posted /
    sent / paid bill (goes to adjustments); bucket=unbilled: no bill yet."""
    rows = await rebill.list_queue(db, None if status == "all" else status, limit,
                                   None if bucket is None else bucket == "billed")
    return _out({"items": rows, "count": len(rows)})


@router.post("/{queue_id}/decide")
async def decide_one(queue_id: int, body: DecideIn, db: AsyncSession = Depends(get_db),
                     user: dict = Depends(require_auth)):
    try:
        result = await rebill.decide(db, queue_id, body.action, _who(user), body.note)
    except (rebill.RebillError, ledger.LedgerError) as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    await db.commit()
    return _out(result)


@router.post("/decide")
async def decide_many(body: DecideManyIn, db: AsyncSession = Depends(get_db),
                      user: dict = Depends(require_auth)):
    """Mass decision. Items that can't take the action are skipped with a
    reason; the rest go through."""
    result = await rebill.decide_many(db, body.ids, body.action, _who(user), body.note)
    await db.commit()
    return _out(result)
