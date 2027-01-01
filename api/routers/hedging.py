from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession
from middleware.auth import require_auth
from utils.database import get_db
from utils.deal_history import who_is
from controllers.hedging import (
    add_hedge,
    get_hedges,
    get_hedge,
    update_hedge,
    delete_hedge,
    get_hedge_summary,
)

router = APIRouter(prefix="/hedging", tags=["Hedging"])


@router.get("/summary")
async def hedge_summary(
    zone: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """Portfolio hedge summary — total MW hedged by zone/block/month"""
    return await get_hedge_summary(zone, db)


@router.get("")
async def list_hedges(
    zone: str = Query(None),
    block_type: str = Query(None),
    instrument_type: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    """List all hedge book entries"""
    return await get_hedges(zone, block_type, instrument_type, db)


@router.post("")
async def create_hedge(data: dict, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Add new hedge — deal_number is mandatory"""
    return await add_hedge(data, who_is(user), db)


@router.get("/{hedge_id}")
async def get_one_hedge(hedge_id: int, db: AsyncSession = Depends(get_db)):
    hedge = await get_hedge(hedge_id, db)
    if not hedge:
        raise HTTPException(status_code=404, detail="Hedge not found")
    return hedge


@router.put("/{hedge_id}")
async def edit_hedge(hedge_id: int, data: dict, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    await update_hedge(hedge_id, data, who_is(user), db)
    return {"status": "updated"}


@router.delete("/{hedge_id}")
async def remove_hedge(hedge_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    await delete_hedge(hedge_id, who_is(user), db)
    return {"status": "deleted"}
