"""Bill delivery routes: queue, print batch (ZIP of PDFs), mark mailed, email.
Every action takes a list of bill IDs, so one bill and thousands use the same call."""
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import bill_delivery as bd
from middleware.auth import require_auth
from utils.database import get_db

router = APIRouter(prefix="/billing-engine/delivery", tags=["billing-engine"])


class IdsIn(BaseModel):
    invoice_ids: List[int] = Field(..., min_length=1, max_length=5000)


class MailedIn(BaseModel):
    invoice_ids: Optional[List[int]] = Field(None, min_length=1, max_length=5000)
    batch: Optional[str] = None


def _out(i: dict) -> dict:
    o = {k: i.get(k) for k in ("id", "invoice_number", "account_number", "esi_id", "amount_due", "mode",
                                "mode_error", "todo", "print_batch", "emailed_to", "delivery_error")}
    for k in ("invoice_date", "due_date", "printed_at", "mailed_at", "emailed_at"):
        o[k] = i[k].isoformat() if i.get(k) else None
    o["amount_due"] = float(o["amount_due"]) if o["amount_due"] is not None else None
    return o


@router.get("/queue")
async def get_queue(step: Optional[Literal["print", "mail", "email"]] = None,
                    db: AsyncSession = Depends(get_db), user=Depends(require_auth)):
    """Posted bills still to go out (and bills whose bill mode can't be read)."""
    try:
        return [_out(i) for i in await bd.queue(db, step)]
    except bd.DeliveryError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/print")
async def print_bills(body: IdsIn, db: AsyncSession = Depends(get_db), user=Depends(require_auth)):
    """ZIP of one PDF per bill; each bill in it is marked printed. The result
    (which bills went in, which were skipped and why) is in the X-Print-Result
    header; 409 with the result when no bill could be printed."""
    import json
    try:
        name, data, summary = await bd.print_batch(db, body.invoice_ids)
    except bd.DeliveryError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    await db.commit()
    if data is None:
        raise HTTPException(status_code=409, detail=summary)
    return Response(content=data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "X-Print-Result": json.dumps({k: summary[k] for k in ("batch", "succeeded", "skipped")}),
        "Access-Control-Expose-Headers": "X-Print-Result, Content-Disposition"})


@router.post("/mailed")
async def mark_mailed(body: MailedIn, db: AsyncSession = Depends(get_db), user=Depends(require_auth)):
    """Mark printed bills mailed: by bill IDs or by a whole print batch."""
    ids = body.invoice_ids or (await bd.batch_ids(db, body.batch) if body.batch else [])
    if not ids:
        raise HTTPException(status_code=422, detail="give invoice_ids or a print batch with bills in it")
    try:
        result = await bd.mark_mailed(db, ids)
    except bd.DeliveryError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    await db.commit()
    return result


@router.post("/email")
async def email_bills(body: IdsIn, db: AsyncSession = Depends(get_db), user=Depends(require_auth)):
    """Email each bill with its PDF. Unless BILL_EMAIL_SEND=live, every email
    goes to BILL_EMAIL_TEST_TO."""
    try:
        return await bd.email_bills(db, body.invoice_ids)
    except bd.DeliveryError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
