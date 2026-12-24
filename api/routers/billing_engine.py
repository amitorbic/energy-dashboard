from datetime import date
from typing import Optional
from fastapi import APIRouter, Body, Depends, HTTPException, Query, UploadFile, File
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from utils.database import get_db
from controllers.billing_engine import ingest_867, ingest_810

router = APIRouter(prefix="/billing-engine", tags=["billing-engine"])


VALID_CATEGORIES = {
    "transmission", "distribution", "customer_charge", "metering",
    "surcharge", "tax", "misc", "excluded",
}


@router.get("/charge-mappings")
async def list_charge_mappings(
    tdsp_duns: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
):
    where = "WHERE tdsp_duns = :duns" if tdsp_duns else ""
    rows = await db.execute(text(f"""
        SELECT id, tdsp_duns, charge_code, charge_description,
               billing_category, is_taxable, is_per_unit, is_passthrough,
               notes, created_at
        FROM tdsp_charge_mappings
        {where}
        ORDER BY tdsp_duns IS NULL, tdsp_duns, charge_code
    """), {"duns": tdsp_duns} if tdsp_duns else {})
    cols = ["id", "tdsp_duns", "charge_code", "charge_description",
            "billing_category", "is_taxable", "is_per_unit", "is_passthrough",
            "notes", "created_at"]
    result = []
    for r in rows.fetchall():
        d = dict(zip(cols, r))
        if d["created_at"] is not None:
            d["created_at"] = str(d["created_at"])
        result.append(d)
    return result


@router.post("/charge-mappings", status_code=201)
async def create_charge_mapping(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    cat = body.get("billing_category", "")
    if cat not in VALID_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"billing_category must be one of {sorted(VALID_CATEGORIES)}")
    code = (body.get("charge_code") or "").strip()
    if not code:
        raise HTTPException(status_code=422, detail="charge_code is required")

    duns = body.get("tdsp_duns") or None

    # enforce uniqueness for (tdsp_duns, charge_code)
    dup = await db.execute(text("""
        SELECT id FROM tdsp_charge_mappings
        WHERE charge_code = :code
          AND (tdsp_duns = :duns OR (tdsp_duns IS NULL AND :duns IS NULL))
        LIMIT 1
    """), {"code": code, "duns": duns})
    if dup.fetchone():
        raise HTTPException(status_code=409, detail=f"Mapping for code '{code}' already exists for this TDSP")

    r = await db.execute(text("""
        INSERT INTO tdsp_charge_mappings
          (tdsp_duns, charge_code, charge_description, billing_category,
           is_taxable, is_per_unit, is_passthrough, notes)
        VALUES
          (:duns, :code, :desc, :cat, :taxable, :per_unit, :passthrough, :notes)
    """), {
        "duns":        duns,
        "code":        code,
        "desc":        body.get("charge_description") or None,
        "cat":         cat,
        "taxable":     1 if body.get("is_taxable") else 0,
        "per_unit":    1 if body.get("is_per_unit", True) else 0,
        "passthrough": 1 if body.get("is_passthrough", True) else 0,
        "notes":       body.get("notes") or None,
    })
    await db.commit()
    return {"id": r.lastrowid, "charge_code": code}


@router.put("/charge-mappings/{mapping_id}")
async def update_charge_mapping(
    mapping_id: int,
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    cat = body.get("billing_category", "")
    if cat not in VALID_CATEGORIES:
        raise HTTPException(status_code=422, detail=f"billing_category must be one of {sorted(VALID_CATEGORIES)}")

    exists = await db.execute(
        text("SELECT id FROM tdsp_charge_mappings WHERE id = :id"),
        {"id": mapping_id},
    )
    if not exists.fetchone():
        raise HTTPException(status_code=404, detail=f"Mapping {mapping_id} not found")

    pu_raw = body.get("is_per_unit", True)
    per_unit = None if pu_raw is None else (1 if pu_raw else 0)

    await db.execute(text("""
        UPDATE tdsp_charge_mappings
           SET charge_description = :desc,
               billing_category   = :cat,
               is_taxable         = :taxable,
               is_per_unit        = :per_unit,
               is_passthrough     = :passthrough,
               notes              = :notes
         WHERE id = :id
    """), {
        "desc":        body.get("charge_description") or None,
        "cat":         cat,
        "taxable":     1 if body.get("is_taxable") else 0,
        "per_unit":    per_unit,
        "passthrough": 1 if body.get("is_passthrough", True) else 0,
        "notes":       body.get("notes") or None,
        "id":          mapping_id,
    })
    await db.commit()
    return {"id": mapping_id, "status": "updated"}


@router.delete("/charge-mappings/{mapping_id}", status_code=204)
async def delete_charge_mapping(
    mapping_id: int,
    db: AsyncSession = Depends(get_db),
):
    exists = await db.execute(
        text("SELECT id FROM tdsp_charge_mappings WHERE id = :id"),
        {"id": mapping_id},
    )
    if not exists.fetchone():
        raise HTTPException(status_code=404, detail=f"Mapping {mapping_id} not found")

    in_use = await db.execute(
        text("SELECT COUNT(*) FROM edi_810_line_items WHERE mapping_id = :id"),
        {"id": mapping_id},
    )
    count = in_use.scalar() or 0
    if count:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete: {count} line item{'s' if count != 1 else ''} reference this mapping.",
        )

    await db.execute(
        text("DELETE FROM tdsp_charge_mappings WHERE id = :id"),
        {"id": mapping_id},
    )
    await db.commit()


@router.get("/files")
async def list_edi_files(
    limit: int = Query(50, ge=1, le=200),
    edi_type: Optional[str] = Query(None, description="Filter: 867_03 or 810_02"),
    db: AsyncSession = Depends(get_db),
):
    """Recent EDI file uploads. Used by the upload history panel."""
    where = "WHERE ef.edi_type = :edi_type" if edi_type else ""
    rows = await db.execute(text(f"""
        SELECT ef.id, ef.interchange_control, ef.edi_type,
               ef.tdsp_name, ef.tdsp_duns, ef.file_date,
               ef.original_filename, ef.uploaded_by, ef.status,
               ef.records_found, ef.records_matched, ef.created_at
        FROM edi_files ef
        {where}
        ORDER BY ef.id DESC
        LIMIT :limit
    """), {"edi_type": edi_type, "limit": limit})
    cols = ["id", "interchange_control", "edi_type", "tdsp_name", "tdsp_duns",
            "file_date", "original_filename", "uploaded_by", "status",
            "records_found", "records_matched", "created_at"]
    return [dict(zip(cols, r)) for r in rows.fetchall()]


@router.get("/periods")
async def list_billing_periods(
    status: Optional[str] = Query(None, description="draft/reviewed/approved/invoiced"),
    esi_id: Optional[str] = Query(None, description="Partial ESI ID match"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """List billing periods with optional status and ESI ID filters."""
    conditions = ["1=1"]
    params: dict = {"limit": limit, "offset": offset}

    if status:
        conditions.append("bp.status = :status")
        params["status"] = status
    if esi_id:
        conditions.append("bp.esi_id LIKE :esi_id")
        params["esi_id"] = f"%{esi_id.strip()}%"

    where = " AND ".join(conditions)

    rows = await db.execute(text(f"""
        SELECT bp.id, bp.esi_id, bp.service_start, bp.service_end,
               bp.billing_days, bp.usage_kwh, bp.contract_rate, bp.meter_fee,
               bp.has_810, bp.flags, bp.status, bp.created_at,
               COALESCE(ch.tdsp_total, 0)                              AS tdsp_total,
               COALESCE(ch.tdsp_total, 0)
                 + COALESCE(bp.energy_charge, 0)
                 + COALESCE(bp.meter_fee, 0)                           AS total_charge
        FROM billing_periods bp
        LEFT JOIN (
            SELECT billing_period_id, SUM(amount) AS tdsp_total
            FROM billing_period_charges
            WHERE charge_source = 'tdsp'
            GROUP BY billing_period_id
        ) ch ON ch.billing_period_id = bp.id
        WHERE {where}
        ORDER BY bp.created_at DESC
        LIMIT :limit OFFSET :offset
    """), params)

    cols = [
        "id", "esi_id", "service_start", "service_end",
        "billing_days", "usage_kwh", "contract_rate", "meter_fee",
        "has_810", "flags", "status", "created_at",
        "tdsp_total", "total_charge",
    ]
    return [dict(zip(cols, r)) for r in rows.fetchall()]


@router.get("/review/unmatched-esi")
async def review_unmatched_esi(
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """867 ESI IDs that had no active contract at ingest time."""
    rows = await db.execute(text("""
        SELECT u.id, u.esi_id, u.service_start, u.service_end,
               u.usage_kwh, u.tdsp_name, u.created_at,
               ef.original_filename, ef.file_date
        FROM edi_867_usage u
        JOIN edi_files ef ON ef.id = u.edi_file_id
        WHERE u.status = 'no_contract'
        ORDER BY u.created_at DESC
        LIMIT :limit
    """), {"limit": limit})
    cols = ["id", "esi_id", "service_start", "service_end",
            "usage_kwh", "tdsp_name", "created_at",
            "original_filename", "file_date"]
    return [dict(zip(cols, r)) for r in rows.fetchall()]


@router.get("/review/unknown-charges")
async def review_unknown_charges(
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """810 line items with no matching tdsp_charge_mappings row."""
    rows = await db.execute(text("""
        SELECT li.id, li.esi_id, li.charge_code, li.charge_description,
               li.charge_amount, li.tdsp_name, li.service_start, li.service_end,
               li.created_at, ef.original_filename
        FROM edi_810_line_items li
        JOIN edi_files ef ON ef.id = li.edi_file_id
        WHERE li.status = 'unmapped'
        ORDER BY li.created_at DESC
        LIMIT :limit
    """), {"limit": limit})
    cols = ["id", "esi_id", "charge_code", "charge_description",
            "charge_amount", "tdsp_name", "service_start", "service_end",
            "created_at", "original_filename"]
    return [dict(zip(cols, r)) for r in rows.fetchall()]


# A period with one of these flags can't be approved, one by one or in bulk.
_APPROVE_BLOCKING = ("expired_contract", "contract_coverage_gap")


@router.get("/review/ready-to-bill")
async def review_ready_to_bill(
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
):
    """Billing periods in the EDI that are not billed yet: has 810, no
    expired-contract flag. No single rate is needed (user, 2026-12-23): a
    period split across contracts has none; the contracts are checked when
    the bill is generated."""
    rows = await db.execute(text("""
        SELECT bp.id, bp.esi_id, bp.service_start, bp.service_end,
               bp.billing_days, bp.usage_kwh, bp.contract_rate,
               bp.meter_fee, bp.flags, bp.status, bp.created_at
        FROM billing_periods bp
        WHERE bp.status IN ('draft', 'reviewed')
          AND bp.has_810 = 1
          AND (bp.flags IS NULL OR NOT JSON_CONTAINS(bp.flags, '"expired_contract"'))
        ORDER BY bp.service_end DESC
        LIMIT :limit
    """), {"limit": limit})
    cols = ["id", "esi_id", "service_start", "service_end",
            "billing_days", "usage_kwh", "contract_rate",
            "meter_fee", "flags", "status", "created_at"]
    return [dict(zip(cols, r)) for r in rows.fetchall()]


# Before-billing exceptions worked out for each period (not stored); the flags
# the engine stores on the period are exceptions too.
#   waiting_for_810        usage (867) is in, the utility's 810 isn't yet
#   first_bill             no bill yet for this ESI ID and its customer ID
#   final_bill             the 867 is ORIGINAL_FINAL, or the home is going final
#   prior_usage_not_billed this ESI ID has an earlier period not billed yet;
#                          the later one can still be billed first (user, 2026-12-24)
# A period with one of these can't be generated: shown under its filter, skipped by Generate.
_CANT_GENERATE = _APPROVE_BLOCKING + ("waiting_for_810",)
_NOT_BILLED = "('draft', 'reviewed', 'approved')"


def _received_range(date_from: Optional[str], date_to: Optional[str]) -> tuple[date, date]:
    """The 867 received date range (the date inside the EDI file); default the
    last 12 months up to today (user, 2026-12-24)."""
    try:
        d_to = date.fromisoformat(date_to) if date_to else date.today()
        d_from = date.fromisoformat(date_from) if date_from else \
            d_to.replace(year=d_to.year - 1, day=min(d_to.day, 28) if d_to.month == 2 else d_to.day)
    except ValueError:
        raise HTTPException(status_code=422, detail="Dates must be YYYY-MM-DD")
    if d_from > d_to:
        raise HTTPException(status_code=422, detail="The from date is after the to date")
    return d_from, d_to


@router.get("/review/ready-to-generate")
async def review_ready_to_generate(
    date_from: Optional[str] = Query(None, description="867 received from, YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="867 received to, YYYY-MM-DD"),
    exception: Optional[str] = Query(None, description="Only periods with this exception; 'none' = no exceptions"),
    limit: int = Query(2000, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Billing Review's Ready to generate bucket: every period not billed yet
    (draft, reviewed or approved) whose 867 was received in the date range,
    each with its before-billing exceptions. counts covers every period in the
    range (for the filter buttons); rows are the ones with the picked exception,
    newest service end first, up to limit; total is how many that is."""
    import json
    d_from, d_to = _received_range(date_from, date_to)
    rows = (await db.execute(text(f"""
        SELECT bp.id, bp.esi_id, bp.service_start, bp.service_end,
               bp.billing_days, bp.usage_kwh, bp.has_810, bp.flags,
               bp.status, bp.created_at, f.file_date,
               (u.purpose = 'ORIGINAL_FINAL' OR EXISTS (
                    SELECT 1 FROM enrollment_masterroll m
                    WHERE m.esi_id = bp.esi_id AND m.status = 'going_final')) AS final_bill,
               NOT EXISTS (
                    SELECT 1 FROM invoices i
                    WHERE i.esi_id = bp.esi_id AND i.billing_period_id <> bp.id
                      AND i.account_number IN (
                          SELECT m.customer_id FROM enrollment_masterroll m
                          WHERE m.esi_id = bp.esi_id AND m.status IN ('active', 'going_final')))
                                                                        AS first_bill,
               EXISTS (
                    SELECT 1 FROM billing_periods p2
                    WHERE p2.esi_id = bp.esi_id AND p2.id <> bp.id
                      AND p2.status IN {_NOT_BILLED}
                      AND p2.service_start < bp.service_start)          AS prior_unbilled,
               u.purpose
        FROM billing_periods bp
        JOIN edi_867_usage u ON u.id = bp.edi_867_id
        JOIN edi_files f ON f.id = u.edi_file_id
        WHERE bp.status IN {_NOT_BILLED}
          AND f.file_date BETWEEN :d_from AND :d_to
        ORDER BY bp.service_end DESC, bp.id DESC
    """), {"d_from": d_from, "d_to": d_to})).fetchall()

    from controllers import prebill_exceptions
    extra = await prebill_exceptions.exceptions_for(db, [
        {"id": r[0], "esi_id": r[1], "service_start": r[2], "service_end": r[3], "usage_kwh": r[5],
         "has_810": r[6], "purpose": r[14], "first_bill": r[12], "final_bill": r[11]} for r in rows])

    counts: dict = {}
    picked = []
    for r in rows:
        exc = []
        if not r[6]:
            exc.append("waiting_for_810")
        exc += [f for f in (json.loads(r[7]) if r[7] else []) if f not in exc]
        if r[12]:
            exc.append("first_bill")
        if r[11]:
            exc.append("final_bill")
        if r[13]:
            exc.append("prior_usage_not_billed")
        exc += [e for e in extra.get(r[0], []) if e not in exc]
        for e in exc:
            counts[e] = counts.get(e, 0) + 1
        if not exc:
            counts["none"] = counts.get("none", 0) + 1
        if exception is None or (exception == "none" and not exc) or exception in exc:
            picked.append({
                "id": r[0], "esi_id": r[1], "service_start": r[2], "service_end": r[3],
                "billing_days": r[4], "usage_kwh": r[5], "has_810": r[6], "status": r[8],
                "created_at": r[9], "received": r[10], "exceptions": exc,
            })
    return {"rows": picked[:limit], "total": len(picked), "all": len(rows), "counts": counts,
            "cant_generate": list(_CANT_GENERATE),
            "open": list(prebill_exceptions.OPEN), "date_from": d_from, "date_to": d_to}


@router.get("/review/generated")
async def review_generated(
    date_from: Optional[str] = Query(None, description="867 received from, YYYY-MM-DD"),
    date_to: Optional[str] = Query(None, description="867 received to, YYYY-MM-DD"),
    exception: Optional[str] = Query(None, description="Only bills with this exception; 'none' = no exceptions"),
    limit: int = Query(2000, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Billing Review's Generated bucket: every bill made but not posted yet
    (draft) whose 867 was received in the date range, with its after-billing
    exceptions (controllers/postbill_exceptions) and the holds that stop it
    posting (controllers/bill_exceptions.HOLD). counts covers every bill in
    the range; rows are the ones with the picked exception."""
    from controllers import postbill_exceptions as post
    from controllers import bill_exceptions
    d_from, d_to = _received_range(date_from, date_to)
    rows = [dict(r) for r in (await db.execute(text("""
        SELECT i.id, i.invoice_number, i.billing_period_id, i.esi_id, i.account_number,
               i.invoice_date, i.due_date, i.total_amount, i.supplier_charge, i.tdsp_total,
               i.tax_total, i.previous_balance, i.payments_total, i.amount_due,
               bp.service_start, bp.service_end, bp.billing_days, bp.usage_kwh,
               bp.energy_charge, bp.meter_fee, bp.contract_rate, bp.flags,
               u.purpose, f.file_date AS received
        FROM invoices i
        JOIN billing_periods bp ON bp.id = i.billing_period_id
        JOIN edi_867_usage u ON u.id = bp.edi_867_id
        JOIN edi_files f ON f.id = u.edi_file_id
        WHERE i.status = 'draft'
          AND f.file_date BETWEEN :d_from AND :d_to
        ORDER BY bp.service_end DESC, i.id DESC
    """), {"d_from": d_from, "d_to": d_to})).mappings().fetchall()]

    found = await post.exceptions_for(db, rows)
    counts: dict = {}
    picked = []
    for r in rows:
        holds = bill_exceptions.open_exceptions(r["flags"])
        exc = holds + [e for e in found.get(r["id"], []) if e not in holds]
        for e in exc:
            counts[e] = counts.get(e, 0) + 1
        if not exc:
            counts["none"] = counts.get("none", 0) + 1
        if exception is None or (exception == "none" and not exc) or exception in exc:
            picked.append({
                "id": r["id"], "invoice_number": r["invoice_number"],
                "billing_period_id": r["billing_period_id"], "esi_id": r["esi_id"],
                "service_start": r["service_start"], "service_end": r["service_end"],
                "received": r["received"], "usage_kwh": r["usage_kwh"],
                "total_amount": r["total_amount"], "amount_due": r["amount_due"],
                "due_date": r["due_date"], "exceptions": exc, "holds": holds,
            })
    return {"rows": picked[:limit], "total": len(picked), "all": len(rows), "counts": counts,
            "checks": [{"key": k, "number": n, "label": label} for k, n, label in post.CHECKS],
            "holds": list(bill_exceptions.HOLD), "revert_only": list(bill_exceptions.REVERT_ONLY),
            "open": post.OPEN, "date_from": d_from, "date_to": d_to}


@router.get("/review/810-without-867")
async def review_810_without_867(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Unknown bucket: utility invoices (810) received in the date range with no
    billing period yet, i.e. no matching 867. One row per 810 document."""
    d_from, d_to = _received_range(date_from, date_to)
    where = """FROM edi_810_line_items li
        JOIN edi_files f ON f.id = li.edi_file_id
        WHERE li.billing_period_id IS NULL AND li.status <> 'cancelled'
          AND f.file_date BETWEEN :d_from AND :d_to"""
    p = {"d_from": d_from, "d_to": d_to, "limit": limit}
    total = (await db.execute(text(f"""SELECT COUNT(*) FROM (SELECT 1 {where}
        GROUP BY li.esi_id, li.document_tracking_number, li.edi_file_id) x"""), p)).scalar()
    rows = await db.execute(text(f"""
        SELECT li.esi_id, li.document_tracking_number, MIN(li.service_start), MAX(li.service_end),
               SUM(li.charge_amount), MAX(li.tdsp_name), f.file_date
        {where}
        GROUP BY li.esi_id, li.document_tracking_number, li.edi_file_id, f.file_date
        ORDER BY f.file_date DESC, li.esi_id
        LIMIT :limit"""), p)
    cols = ["esi_id", "document_tracking_number", "service_start", "service_end",
            "charge_total", "tdsp_name", "received"]
    return {"rows": [dict(zip(cols, r)) for r in rows.fetchall()], "total": total}


@router.get("/review/no-transactions")
async def review_no_transactions(
    days: int = Query(30, ge=1, le=3650),
    limit: int = Query(500, ge=1, le=5000),
    db: AsyncSession = Depends(get_db),
):
    """Unknown bucket: ESI IDs with an active (or going final) home whose last
    867 was received more than `days` days ago, or never."""
    cutoff = date.fromordinal(date.today().toordinal() - days)
    where = """FROM (
            SELECT m.esi_id, MIN(m.status) AS home_status,
                   (SELECT MAX(f.file_date) FROM edi_867_usage u
                    JOIN edi_files f ON f.id = u.edi_file_id
                    WHERE u.esi_id = m.esi_id) AS last_867
            FROM enrollment_masterroll m
            WHERE m.status IN ('active', 'going_final')
            GROUP BY m.esi_id) x
        WHERE x.last_867 IS NULL OR x.last_867 < :cutoff"""
    p = {"cutoff": cutoff, "limit": limit}
    total = (await db.execute(text("SELECT COUNT(*) " + where), p)).scalar()
    rows = await db.execute(text(f"""SELECT x.esi_id, x.home_status, x.last_867 {where}
        ORDER BY x.last_867 IS NOT NULL, x.last_867, x.esi_id LIMIT :limit"""), p)
    today = date.today()
    out = [{"esi_id": e, "home_status": st, "last_867": d,
            "days_since": (today - d).days if d else None} for e, st, d in rows.fetchall()]
    return {"rows": out, "total": total, "days": days}


@router.post("/upload/867")
async def upload_867(
    file: UploadFile = File(...),
    uploaded_by: str = "admin",
    db: AsyncSession = Depends(get_db),
):
    content = (await file.read()).decode("utf-8", errors="replace")
    result = await ingest_867(content, file.filename or "867_upload.txt", uploaded_by, db)
    if result.get("status") == "duplicate":
        raise HTTPException(status_code=409, detail=result["message"])
    return result


@router.get("/periods/{period_id}")
async def get_billing_period(
    period_id: int,
    db: AsyncSession = Depends(get_db),
):
    """Single billing period with its charge line items."""
    bp_r = await db.execute(text("""
        SELECT bp.id, bp.esi_id, bp.service_start, bp.service_end,
               bp.billing_days, bp.usage_kwh, bp.contract_rate, bp.meter_fee,
               bp.energy_charge, bp.has_810, bp.flags, bp.status, bp.created_at
        FROM billing_periods bp
        WHERE bp.id = :id
    """), {"id": period_id})
    bp = bp_r.fetchone()
    if not bp:
        raise HTTPException(status_code=404, detail=f"Billing period {period_id} not found")

    cols = ["id", "esi_id", "service_start", "service_end",
            "billing_days", "usage_kwh", "contract_rate", "meter_fee",
            "energy_charge", "has_810", "flags", "status", "created_at"]
    result = dict(zip(cols, bp))
    # coerce date objects to strings for JSON serialisation
    for k in ("service_start", "service_end", "created_at"):
        if result[k] is not None:
            result[k] = str(result[k])

    ch_r = await db.execute(text("""
        SELECT id, charge_source, charge_category, charge_code,
               description, amount, quantity, unit_rate, unit,
               is_taxable, sort_order
        FROM billing_period_charges
        WHERE billing_period_id = :id
        ORDER BY sort_order, id
    """), {"id": period_id})
    charge_cols = ["id", "charge_source", "charge_category", "charge_code",
                   "description", "amount", "quantity", "unit_rate", "unit",
                   "is_taxable", "sort_order"]
    result["charges"] = [dict(zip(charge_cols, r)) for r in ch_r.fetchall()]
    return result


@router.post("/periods/bulk-approve")
async def bulk_approve_periods(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """Mass approve: draft or reviewed → approved in one call, with the same
    checks as PATCH /periods/{id}/status. One that can't be approved is skipped
    with a reason; the rest are committed together."""
    import json
    raw_ids = body.get("billing_period_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="billing_period_ids must be a non-empty list")
    try:
        ids = list(dict.fromkeys(int(i) for i in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="billing_period_ids must be numbers")

    rows = await db.execute(
        text("SELECT id, status, flags FROM billing_periods WHERE id IN :ids FOR UPDATE")
        .bindparams(bindparam("ids", expanding=True)),
        {"ids": ids},
    )
    found = {r[0]: (r[1], r[2]) for r in rows.fetchall()}

    results, approve = [], []
    for bp_id in ids:
        reason = None
        if bp_id not in found:
            reason = f"Billing period {bp_id} not found"
        else:
            status, flags_raw = found[bp_id]
            flags = json.loads(flags_raw) if flags_raw else []
            blocking = [f for f in flags if f in _APPROVE_BLOCKING]
            if status not in ("draft", "reviewed"):
                reason = f"Already {status}"
            elif blocking:
                reason = ("Blocked by " + ", ".join(f.replace("_", " ") for f in blocking)
                          + ". Resolve the contract issue before approving.")
        if reason:
            results.append({"id": bp_id, "success": False, "reason": reason})
        else:
            approve.append(bp_id)
            results.append({"id": bp_id, "success": True})

    if approve:
        await db.execute(
            text("UPDATE billing_periods SET status = 'approved' WHERE id IN :ids")
            .bindparams(bindparam("ids", expanding=True)),
            {"ids": approve},
        )
    await db.commit()
    return {"results": results, "succeeded": len(approve), "skipped": len(ids) - len(approve)}


@router.post("/periods/bulk-generate")
async def bulk_generate_periods(
    body: dict = Body(...),
    db: AsyncSession = Depends(get_db),
):
    """Ready to generate → Generate: approve each period (same checks as
    approving one) and make its bill. A period still waiting for its 810 is
    skipped (user, 2026-12-24). A draft or reviewed period is approved
    first; an approved one only gets its bill. Exceptions found on the bill are
    still checked at posting. One period that can't go is skipped with a reason;
    each is committed on its own, so one failure never undoes the others."""
    import json
    from controllers.invoice_engine import generate_invoice
    raw_ids = body.get("billing_period_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="billing_period_ids must be a non-empty list")
    try:
        ids = list(dict.fromkeys(int(i) for i in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="billing_period_ids must be numbers")

    results = []
    for bp_id in ids:
        row = (await db.execute(
            text("SELECT status, flags, has_810 FROM billing_periods WHERE id = :id FOR UPDATE"), {"id": bp_id}
        )).first()
        reason = None
        if not row:
            reason = f"Billing period {bp_id} not found"
        else:
            status, flags_raw, has_810 = row
            flags = json.loads(flags_raw) if flags_raw else []
            blocking = [f for f in flags if f in _APPROVE_BLOCKING]
            if status not in ("draft", "reviewed", "approved"):
                reason = f"Already {status}"
            elif blocking:
                reason = ("Blocked by " + ", ".join(f.replace("_", " ") for f in blocking)
                          + ". Fix the contracts in enrollment, then revert the period.")
            elif not has_810:
                reason = "Waiting for the 810 (utility invoice); it can be generated once the 810 is in."
        if reason:
            await db.rollback()
            results.append({"id": bp_id, "success": False, "reason": reason})
            continue
        if status != "approved":
            await db.execute(text("UPDATE billing_periods SET status = 'approved' WHERE id = :id"), {"id": bp_id})
            await db.commit()
        r = await generate_invoice(bp_id, db)
        if r.get("status") == "ok":
            results.append({"id": bp_id, "success": True,
                            "invoice_id": r["invoice_id"], "invoice_number": r["invoice_number"]})
        else:
            await db.rollback()
            results.append({"id": bp_id, "success": False,
                            "reason": f"Approved, but the bill wasn't made: {r.get('reason')}"})

    ok = sum(1 for x in results if x["success"])
    return {"results": results, "succeeded": ok, "skipped": len(results) - ok}


@router.patch("/periods/{period_id}/status")
async def update_period_status(
    period_id: int,
    body: dict,
    db: AsyncSession = Depends(get_db),
):
    """Advance a billing period through draft → reviewed → approved.
    Transition to 'invoiced' is handled by POST /invoices/generate/{id}."""
    new_status = (body.get("status") or "").strip()
    allowed = {"reviewed", "approved"}
    if new_status not in allowed:
        raise HTTPException(
            status_code=400,
            detail=f"status must be one of {sorted(allowed)}",
        )

    bp_r = await db.execute(
        text("SELECT status FROM billing_periods WHERE id = :id"),
        {"id": period_id},
    )
    row = bp_r.fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Billing period {period_id} not found")

    current = row[0]
    transitions = {"draft": "reviewed", "reviewed": "approved"}
    if transitions.get(current) != new_status:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot transition from '{current}' to '{new_status}'",
        )

    if new_status == "approved":
        import json
        flags_r = await db.execute(
            text("SELECT flags FROM billing_periods WHERE id = :id"),
            {"id": period_id},
        )
        flags_raw = flags_r.scalar()
        flags = json.loads(flags_raw) if flags_raw else []
        blocking = [f for f in flags if f in _APPROVE_BLOCKING]
        if blocking:
            raise HTTPException(
                status_code=409,
                detail=f"Cannot approve: period has blocking flag(s): {blocking}. "
                       "Resolve the contract issue before approving.",
            )

    await db.execute(
        text("UPDATE billing_periods SET status = :s WHERE id = :id"),
        {"s": new_status, "id": period_id},
    )
    await db.commit()
    return {"id": period_id, "status": new_status}


@router.post("/upload/810")
async def upload_810(
    file: UploadFile = File(...),
    uploaded_by: str = "admin",
    db: AsyncSession = Depends(get_db),
):
    content = (await file.read()).decode("utf-8", errors="replace")
    result = await ingest_810(content, file.filename or "810_upload.txt", uploaded_by, db)
    if result.get("status") == "duplicate":
        raise HTTPException(status_code=409, detail=result["message"])
    return result


# ── The billing agent ─────────────────────────────────────────────────────────

from routers import billing_agent as _agent  # noqa: E402  (it uses this file's review functions)

router.include_router(_agent.router)
