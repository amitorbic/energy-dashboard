import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import deal_entry
from middleware.auth import require_auth
from utils.database import get_db
from utils.deal_history import who_is

router = APIRouter(prefix="/portfolio/deals", tags=["Deal Entry"])
LARGEST_FILE = 10 * 1024 * 1024


class ValueBody(BaseModel):
    """Give one of line_id or deal_key, or neither to settle every line with the same reason."""
    field: str = Field(max_length=30)
    value: str | float | None = None
    deal_key: int | None = None
    line_id: int | None = None
    reason: str | None = Field(None, max_length=500)


class LeaveOutBody(BaseModel):
    deal_key: int
    left_out: bool


@router.get("/loads")
async def loads(db: AsyncSession = Depends(get_db)):
    """The last 100 loads, newest first."""
    return await deal_entry.get_loads(db)


@router.post("/loads")
async def add_load(file: UploadFile | None = File(None), pasted: str = Form(""), layout: str = Form(""),
                   db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Read a block table, an hourly sheet or a confirmation. Nothing goes into Hedging or DAM before approval."""
    contents = await file.read(LARGEST_FILE + 1) if file else b""
    if len(contents) > LARGEST_FILE:
        raise HTTPException(status_code=413, detail="This file is larger than 10 MB")
    try:
        chosen = json.loads(layout) if layout else None
        if chosen is not None and not isinstance(chosen, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=400, detail="The column choice could not be read")
    return await deal_entry.add_load(db, file.filename or "file" if file else "", contents, pasted, chosen, who_is(user))


@router.get("/loads/{load_id}")
async def one_load(load_id: int, db: AsyncSession = Depends(get_db)):
    """The deals of a load with their hours, MWh and dollars, and what still stops an approval."""
    return await deal_entry.get_load(db, load_id)


@router.get("/loads/{load_id}/lines")
async def lines(load_id: int, deal_key: int, db: AsyncSession = Depends(get_db)):
    return await deal_entry.get_lines(db, load_id, deal_key)


@router.put("/loads/{load_id}/value")
async def set_value(load_id: int, body: ValueBody, db: AsyncSession = Depends(get_db)):
    return await deal_entry.set_value(db, load_id, body.field, body.value, body.deal_key, body.line_id, body.reason)


@router.put("/loads/{load_id}/left-out")
async def leave_out(load_id: int, body: LeaveOutBody, db: AsyncSession = Depends(get_db)):
    return await deal_entry.leave_out(db, load_id, body.deal_key, body.left_out)


@router.post("/loads/{load_id}/approve")
async def approve(load_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Write the deals into Hedging or DAM, all of them or none."""
    return await deal_entry.approve(db, load_id, who_is(user))


@router.post("/loads/{load_id}/decline")
async def decline(load_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    return await deal_entry.decline(db, load_id, who_is(user))


@router.post("/loads/{load_id}/undo")
async def undo(load_id: int, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Take a whole approved load out of Hedging or DAM again."""
    return await deal_entry.undo(db, load_id, who_is(user))
