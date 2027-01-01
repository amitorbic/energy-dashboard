from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File
from sqlalchemy.ext.asyncio import AsyncSession
from middleware.auth import require_auth
from utils.database import get_db
from utils.deal_history import who_is
from controllers.dam import (
    add_dam_entry,
    get_dam_entries,
    delete_dam_entry,
    upload_dam_file,
    get_dam_summary,
    set_sleeve_fee,
)

router = APIRouter(prefix="/dam", tags=["DAM Purchases"])


@router.get("/summary")
async def dam_summary(
    oper_date: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await get_dam_summary(oper_date, db)


@router.get("")
async def list_dam(
    oper_date: str = Query(None),
    location: str = Query(None),
    db: AsyncSession = Depends(get_db),
):
    return await get_dam_entries(oper_date, location, db)


@router.post("")
async def create_dam(data: dict, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Manual entry — single hour or full day"""
    if not data.get("oper_date"):
        raise HTTPException(status_code=400, detail="Operating date required")
    if not data.get("location"):
        raise HTTPException(status_code=400, detail="Location required")
    return await add_dam_entry(data, who_is(user), db)


@router.post("/upload")
async def upload_dam(
    file: UploadFile = File(...),
    oper_date: str = Query(...),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Upload DAM spreadsheet — parses volume+price rows per deal"""
    return await upload_dam_file(await file.read(), file.filename or "", oper_date, who_is(user), db)


@router.put("/sleeve-fee")
async def put_sleeve_fee(data: dict, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """One sleeve fee ($/MWh) for the hours of a range of days, or of one deal in it"""
    return await set_sleeve_fee(data, who_is(user), db)


@router.delete("/{dam_id}")
async def remove_dam(dam_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    await delete_dam_entry(dam_id, who_is(user), db)
    return {"status": "deleted"}
