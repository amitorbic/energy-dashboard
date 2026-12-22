"""Due days and late fees (billing engine step 3). The daily run is
run_billing_daily.py; these let a person look first or run it by hand."""
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import late_fee
from middleware.auth import require_admin, require_auth
from routers.account_ledger import _who
from utils.database import get_db

router = APIRouter(prefix="/billing-engine/late-fees", tags=["billing-engine"])


@router.get("/terms/{esi_id}")
async def terms(esi_id: str, on: Optional[date] = None, user=Depends(require_auth),
                db: AsyncSession = Depends(get_db)):
    """Due days and late fee % for a meter (contract, else company default)."""
    t = await late_fee.contract_terms(db, esi_id, on or date.today())
    return {**t, "late_fee_pct": str(t["late_fee_pct"])}


@router.get("/preview")
async def preview(on: Optional[date] = Query(None, description="run as of this day"),
                  user=Depends(require_auth), db: AsyncSession = Depends(get_db)):
    """What the daily run would charge today. Changes nothing."""
    return await late_fee.run_late_fees(db, on, dry_run=True)


@router.post("/run")
async def run(admin=Depends(require_admin), db: AsyncSession = Depends(get_db)):
    """Run today's late fees now (admin). Bills already charged are skipped."""
    return await late_fee.run_late_fees(db, by=f"{_who(admin)} (late fee run)")
