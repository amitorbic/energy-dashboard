from typing import Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.database import get_db
from controllers.invoice_engine import generate_invoice, get_invoice, get_invoice_by_period
from controllers import account_ledger as ledger
from controllers import bill_pdf
from controllers import bill_exceptions
from middleware.auth import require_auth


def _who(user) -> str:
    u = user if isinstance(user, dict) else {}
    return str(u.get("email") or u.get("username") or u.get("user_id") or "system")

router = APIRouter(prefix="/billing-engine", tags=["billing-engine"])


@router.get("/invoices")
async def list_invoices(
    status: Optional[str] = Query(None, description="draft/sent/paid"),
    esi_id: Optional[str] = Query(None),
    exceptions: Optional[str] = Query(None, description="'open' = only bills with an open exception"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """List invoices with optional filters. Each row carries its open exceptions."""
    conditions = ["1=1"]
    params: dict = {"limit": limit, "offset": offset}
    if status:
        conditions.append("i.status = :status")
        params["status"] = status
    if esi_id:
        conditions.append("i.esi_id LIKE :esi_id")
        params["esi_id"] = f"%{esi_id.strip()}%"
    if exceptions == "open":
        # an approved one is stored as "approved:<flag>", so the quoted name only matches open ones
        ors = []
        for n, f in enumerate(bill_exceptions.HOLD):
            ors.append(f"bp.flags LIKE :exc{n}")
            params[f"exc{n}"] = f'%"{f}"%'
        conditions.append("(" + " OR ".join(ors) + ")")

    where = " AND ".join(conditions)
    rows = await db.execute(text(f"""
        SELECT i.id, i.invoice_number, i.billing_period_id, i.esi_id,
               i.invoice_date, i.due_date, i.total_amount,
               i.supplier_charge, i.tdsp_total, i.tax_total,
               i.previous_balance, i.payments_total, i.adjustments_total, i.amount_due,
               i.status, i.sent_at, i.paid_at, i.created_at, bp.flags
        FROM invoices i
        LEFT JOIN billing_periods bp ON bp.id = i.billing_period_id
        WHERE {where}
        ORDER BY i.id DESC
        LIMIT :limit OFFSET :offset
    """), params)
    cols = [
        "id", "invoice_number", "billing_period_id", "esi_id",
        "invoice_date", "due_date", "total_amount",
        "supplier_charge", "tdsp_total", "tax_total",
        "previous_balance", "payments_total", "adjustments_total", "amount_due",
        "status", "sent_at", "paid_at", "created_at", "flags",
    ]
    result = []
    for r in rows.fetchall():
        d = dict(zip(cols, r))
        d["exceptions"] = bill_exceptions.open_exceptions(d.pop("flags"))
        for k in ("invoice_date", "due_date", "sent_at", "paid_at", "created_at"):
            if d[k] is not None:
                d[k] = str(d[k])
        result.append(d)
    return result


@router.get("/invoices/by-esi/{esi_id}")
async def api_list_invoices_by_esi(
    esi_id: str,
    db: AsyncSession = Depends(get_db),
):
    """All invoices for a specific ESI ID, any status.

    Staff-facing (customer profile Bills tab, admin full-edit view) --
    shows the complete invoice history, not just posted+. If a separate
    customer self-service portal is added later, that surface should get
    its own status-filtered endpoint rather than reusing this one.
    """
    rows = await db.execute(text("""
        SELECT i.id, i.invoice_number, i.billing_period_id, i.esi_id,
               i.invoice_date, i.due_date, i.total_amount,
               i.status, i.sent_at, i.paid_at, i.created_at,
               bp.service_start, bp.service_end,
               (SELECT DATE(MIN(l.created_at)) FROM account_ledger l
                 WHERE l.invoice_id = i.id AND l.entry_type = 'invoice') AS posted_date
        FROM invoices i
        LEFT JOIN billing_periods bp ON bp.id = i.billing_period_id
        WHERE i.esi_id = :esi_id
        ORDER BY i.invoice_date DESC, i.id DESC
    """), {"esi_id": esi_id})
    cols = [
        "id", "invoice_number", "billing_period_id", "esi_id",
        "invoice_date", "due_date", "total_amount",
        "status", "sent_at", "paid_at", "created_at",
        "service_start", "service_end", "posted_date",
    ]
    market = (await db.execute(text("SELECT state FROM esi_id_master WHERE esi_id = :e LIMIT 1"),
                               {"e": esi_id})).scalar()
    masters = await _master_bill_numbers(db, esi_id)
    result = []
    for row in rows.fetchall():
        d = dict(zip(cols, row))
        for k in ("invoice_date", "due_date", "sent_at", "paid_at",
                   "created_at", "service_start", "service_end", "posted_date"):
            if d[k] is not None:
                d[k] = str(d[k])
        # Master bill number: a master meter's bill is its own number; a sub's is the
        # master meter's bill on the same bill date; blank for a meter on its own.
        d["master_bill_number"] = (d["invoice_number"] if masters is None
                                   else masters.get(d["invoice_date"]))
        d["market"] = market
        result.append(d)
    return result


async def _master_bill_numbers(db: AsyncSession, esi_id: str) -> Optional[dict]:
    """None when this ESI ID is a master meter (its bills are the master bills);
    else {bill date: master meter's bill number}, empty when it isn't a sub."""
    mc = await bill_pdf.master_contract(db, esi_id)
    if mc.get("cust_type") == "Master":
        return None
    if mc.get("cust_type") != "Sub":
        return {}
    r = await db.execute(text("""
        SELECT i.invoice_date, i.invoice_number
        FROM contract_renewal s
        JOIN contract_renewal m ON m.cust_id = COALESCE(NULLIF(s.master_customer_id, ''), s.bill_to_id)
             AND m.cust_type = 'Master' AND m.status = 'active'
        JOIN invoices i ON i.esi_id = m.premise_id AND i.status <> 'void'
        WHERE s.premise_id = :esi AND s.status = 'active' AND s.cust_type = 'Sub'
        ORDER BY i.id
    """), {"esi": esi_id})
    return {str(d): n for d, n in r.all()}


async def _post_one(db: AsyncSession, invoice_id: int, posted_by: str = "system") -> dict:
    """Core post logic, shared by the single-item and bulk-post endpoints.

    Raises HTTPException (404/409) before any write runs, so the bulk-post
    loop can catch them per-item and keep going -- same pattern as
    admin_billing._revert_one / bulk_revert_billing_periods.
    """
    r = await db.execute(
        text("SELECT status FROM invoices WHERE id = :id"),
        {"id": invoice_id},
    )
    row = r.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Invoice {invoice_id} not found")

    current = row[0]
    if current != "draft":
        raise HTTPException(
            status_code=409,
            detail=f"Cannot post invoice: status is '{current}', must be 'draft'",
        )

    # A bill with an open exception waits for a decision: approve it, or revert.
    pf = await bill_exceptions.period_flags(db, invoice_id)
    held = bill_exceptions.open_exceptions(pf["flags"] if pf else None)
    if held:
        raise HTTPException(
            status_code=409,
            detail=(f"Cannot post invoice: open exception(s) {held}. Revert the bill and fix the cause."
                    if any(f in bill_exceptions.REVERT_ONLY for f in held) else
                    f"Cannot post invoice: open exception(s) {held}. Approve them, or revert the bill and fix the cause."),
        )

    # Write the invoice into the account ledger and fix its balance block
    # (previous balance, payments, adjustments, amount due) as of now.
    try:
        figures = await ledger.post_invoice_to_ledger(db, invoice_id, posted_by)
    except ledger.LedgerError as e:
        raise HTTPException(status_code=409, detail=str(e))
    await db.execute(
        text("UPDATE invoices SET status = 'posted' WHERE id = :id"),
        {"id": invoice_id},
    )
    return {"id": invoice_id, "status": "posted", **figures}


@router.post("/invoices/{invoice_id}/post")
async def api_post_invoice(
    invoice_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Transition an invoice from 'draft' to 'posted'.

    'posted' is the gate before 'sent' -- an invoice must be posted before
    it can be marked sent (enforced wherever that transition is built)."""
    result = await _post_one(db, invoice_id, _who(user))
    await db.commit()
    return result


@router.post("/invoices/bulk-post")
async def bulk_post_invoices(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Bulk post -- reuses _post_one() in a loop. One failed item (404 not
    found, or 409 because it isn't 'draft') does not stop the batch; it's
    recorded as a skip with a reason and the loop continues. All successful
    items are committed together at the end.
    """
    raw_ids = body.get("invoice_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="invoice_ids must be a non-empty list")

    results = []
    for raw_id in raw_ids:
        invoice_id = int(raw_id)
        try:
            r = await _post_one(db, invoice_id, _who(user))
            results.append({"id": invoice_id, "success": True, "status": r["status"]})
        except HTTPException as e:
            results.append({"id": invoice_id, "success": False, "reason": e.detail})

    await db.commit()

    return {
        "results":   results,
        "succeeded": sum(1 for r in results if r["success"]),
        "skipped":   sum(1 for r in results if not r["success"]),
    }


@router.post("/invoices/{invoice_id}/approve-exception")
async def api_approve_exception(
    invoice_id: int,
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Approve one exception on one draft bill so it can post. Logged."""
    try:
        r = await bill_exceptions.approve(db, invoice_id, str(body.get("flag") or ""), user,
                                          str(body.get("note") or ""))
    except bill_exceptions.BillExceptionError as e:
        raise HTTPException(status_code=404 if str(e).endswith("not found") else 409, detail=str(e))
    await db.commit()
    return r


@router.post("/invoices/bulk-approve-exception")
async def bulk_approve_exception(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    """Mass approve: the same exception on many bills. One that can't be
    approved is skipped with a reason; the rest are committed together."""
    raw_ids = body.get("invoice_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="invoice_ids must be a non-empty list")
    flag, note = str(body.get("flag") or ""), str(body.get("note") or "")
    results = []
    for raw_id in raw_ids:
        try:
            await bill_exceptions.approve(db, int(raw_id), flag, user, note)
            results.append({"id": int(raw_id), "success": True})
        except bill_exceptions.BillExceptionError as e:
            results.append({"id": int(raw_id), "success": False, "reason": str(e)})
    await db.commit()
    return {"results": results,
            "succeeded": sum(1 for r in results if r["success"]),
            "skipped": sum(1 for r in results if not r["success"])}


@router.post("/invoices/bulk-generate")
async def bulk_generate_invoices(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """Bulk generate -- reuses generate_invoice() in a loop. One failed item
    (billing_period not found, not 'approved', or already invoiced) does not
    stop the batch; it's recorded as a skip with a reason and the loop
    continues. generate_invoice() commits its own write per successful item,
    same as the single-item /invoices/generate/{billing_period_id} endpoint.
    """
    raw_ids = body.get("billing_period_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="billing_period_ids must be a non-empty list")

    results = []
    for raw_id in raw_ids:
        bp_id = int(raw_id)
        r = await generate_invoice(bp_id, db)
        if r.get("status") == "ok":
            results.append({
                "id": bp_id, "success": True,
                "invoice_id": r["invoice_id"], "invoice_number": r["invoice_number"],
            })
        else:
            results.append({"id": bp_id, "success": False, "reason": r.get("reason")})

    return {
        "results":   results,
        "succeeded": sum(1 for r in results if r["success"]),
        "skipped":   sum(1 for r in results if not r["success"]),
    }


@router.get("/invoices/by-period/{billing_period_id}")
async def api_get_invoice_by_period(
    billing_period_id: int,
    db: AsyncSession = Depends(get_db),
):
    inv = await get_invoice_by_period(billing_period_id, db)
    if not inv:
        raise HTTPException(
            status_code=404,
            detail=f"No invoice for billing_period {billing_period_id}",
        )
    return inv


@router.post("/invoices/generate/{billing_period_id}")
async def api_generate_invoice(
    billing_period_id: int,
    db: AsyncSession = Depends(get_db),
):
    result = await generate_invoice(billing_period_id, db)
    if result.get("status") == "error":
        raise HTTPException(status_code=400, detail=result["reason"])
    return result


@router.get("/invoices/{invoice_id}/pdf")
async def api_invoice_pdf(
    invoice_id: int,
    download: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user=Depends(require_auth),
):
    """The customer bill as a PDF. A draft is marked DRAFT."""
    try:
        name, pdf = await bill_pdf.bill_pdf(db, invoice_id)
    except bill_pdf.BillPdfError as e:
        raise HTTPException(status_code=404, detail=str(e))
    disp = "attachment" if download else "inline"
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'{disp}; filename="{name}"'})


@router.get("/invoices/{invoice_id}/master-pdf")
async def api_master_bill_pdf(
    invoice_id: int,
    download: bool = Query(False),
    db: AsyncSession = Depends(get_db),
    user=Depends(require_auth),
):
    """The master bill (summary, master meter, charge summary, each sub meter)
    for the master meter's invoice. 409 when a sub meter has no bill that day."""
    try:
        name, pdf = await bill_pdf.master_bill_pdf(db, invoice_id)
    except bill_pdf.BillPdfError as e:
        msg = str(e)
        raise HTTPException(status_code=404 if msg.endswith("not found") else 409, detail=msg)
    disp = "attachment" if download else "inline"
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'{disp}; filename="{name}"'})


@router.get("/invoices/{invoice_id}")
async def api_get_invoice(
    invoice_id: int,
    db: AsyncSession = Depends(get_db),
):
    inv = await get_invoice(invoice_id, db)
    if not inv:
        raise HTTPException(status_code=404, detail=f"Invoice {invoice_id} not found")
    return inv
