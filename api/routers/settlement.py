from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import settlement, settlement_invoice
from middleware.auth import require_admin, require_auth
from utils.database import get_db

router = APIRouter(prefix="/portfolio/settlement", tags=["Shadow Settlement"])
MONTH = r"^\d{4}-(0[1-9]|1[0-2])$"


class FormulaBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(None, max_length=500)
    unit: Literal["MWh", "$/MWh", "$", "MW"]
    formula: str = Field(min_length=1, max_length=4000)
    month_total: Literal["sum", "average"]
    effective_from: date = date(2000, 1, 1)
    effective_to: date | None = None
    sort_order: int = 100


def _who(user: dict) -> str:
    return str(user.get("username") or user.get("sub") or "")[:100]


@router.post("/files")
async def load_file(file: UploadFile = File(...), db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """Load one ERCOT settlement ZIP. Loading the same day and run again replaces it."""
    return await settlement.load_file(db, file.filename or "upload.zip", await file.read())


@router.get("/loaded")
async def loaded(db: AsyncSession = Depends(get_db)):
    """Months and settlement runs loaded, with the days still missing."""
    return await settlement.get_loaded(db)


@router.delete("/loaded")
async def remove_loaded(month: str = Query(pattern=MONTH), run: str = Query(max_length=30),
                        db: AsyncSession = Depends(get_db), admin: dict = Depends(require_admin)):
    """Take one month of one settlement run out of the database."""
    return await settlement.remove_loaded(db, month, run)


@router.get("/charges")
async def charges(month: str = Query(pattern=MONTH), run: str = Query(max_length=30), db: AsyncSession = Depends(get_db)):
    """Every formula worked out for one month and settlement run."""
    return await settlement.get_charges(db, month, run)


@router.get("/invoice")
async def invoice(month: str = Query(pattern=MONTH), run: str = Query(max_length=30), db: AsyncSession = Depends(get_db)):
    """The month as the supplier would bill it, from ERCOT's files and the deals in Hedging and DAM."""
    return await settlement_invoice.get_invoice(db, month, run)


@router.get("/codes")
async def codes(search: str = Query("", max_length=160), db: AsyncSession = Depends(get_db)):
    return await settlement.get_codes(db, search)


@router.get("/formulas")
async def formulas(db: AsyncSession = Depends(get_db)):
    return await settlement.get_formulas(db)


@router.post("/formulas")
async def add_formula(body: FormulaBody, db: AsyncSession = Depends(get_db), admin: dict = Depends(require_admin)):
    return await settlement.save_formula(db, body.model_dump(), _who(admin))


@router.put("/formulas/{formula_id}")
async def change_formula(formula_id: int, body: FormulaBody, db: AsyncSession = Depends(get_db),
                         admin: dict = Depends(require_admin)):
    return await settlement.save_formula(db, body.model_dump(), _who(admin), formula_id)


@router.delete("/formulas/{formula_id}")
async def remove_formula(formula_id: int, db: AsyncSession = Depends(get_db), admin: dict = Depends(require_admin)):
    return await settlement.delete_formula(db, formula_id)
