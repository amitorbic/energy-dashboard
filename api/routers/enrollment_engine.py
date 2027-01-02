from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import bindparam, text
from utils.database import get_db
from controllers import enrollment_core as core
from controllers import enrollment_lifecycle as lifecycle
from controllers import enrollment_load
from controllers import enrollment_masters
from controllers.enrollment_core import EnrollmentError
from middleware.auth import require_auth
from pydantic import BaseModel, Field
from typing import Literal, Optional
from decimal import Decimal, InvalidOperation
from datetime import datetime, date, timedelta
import base64
import io
import re
import openpyxl

router = APIRouter(prefix="/enrollment-engine", tags=["enrollment-engine"])

# A start date further out than this is held and sent when it comes within it
# (docs/ENROLLMENT_RULES.md, "Future Date").
FUTURE_DAYS = 30

# ── Plan code lookup ──────────────────────────────────────────────────────────

_PR_LMP0 = {
    "0.00": "PR1503060001",  "2.99": "PR1503090001",
    "3.99": "PR1504230001",  "4.95": "PR1506170002",
    "4.99": "PR1503090002",  "5.00": "PR1503060003",
    "5.95": "PR1506170001",  "5.99": "PR1503050002",
    "6.95": "PR1509030001",  "7.95": "PR1503120001",
    "7.99": "PR1503060002",  "9.99": "PR1509030001",
    "10.00": "PR1503050003",
}
_PR_LMP1 = {"10.00": "PR1503050004"}
_PR_LMP2 = {"10.00": "PR1503050005"}


def _clean_fee(meter_fees) -> str:
    if not meter_fees:
        return "0.00"
    try:
        val = Decimal(str(meter_fees).replace("$", "").strip())
        return f"{val:.2f}"
    except (InvalidOperation, ValueError):
        return "0.00"


def _fee_to_pr(meter_fees, lmp) -> str:
    fee = _clean_fee(meter_fees)
    lmp_int = int(lmp or 0)
    if lmp_int == 1:
        return _PR_LMP1.get(fee, "")
    if lmp_int == 2:
        return _PR_LMP2.get(fee, "")
    return _PR_LMP0.get(fee, "")


# ── Start-date-type / MassRoll code resolution ────────────────────────────────

# TDSP duns -> (tdsp_name, priority_code) for Priority Move-In. Priority codes
# come from the "Priority Codes" reference tab in a real 2013 MassRoll
# workbook; duns values cross-checked against esi_id_master's dominant duns
# per ESI ID prefix (2026-09-21) -- 1044-prefixed ESIDs resolve to duns
# 1039940674000, matching the Oncor duns already used in migration 040.
_TDSP_BY_DUNS = {
    "957877905":     ("CenterPoint Energy", "02"),
    "007929441":     ("TNMP", "02"),
    "1039940674000": ("Oncor", "03"),
    "007924772":     ("AEP Texas Central", "99"),
    "007923311":     ("AEP Texas North", "99"),
    "026763672":     ("Sharyland", "99"),
}


def _resolve_enrol_type(rec: dict) -> str:
    """'M' (Move-In) for mvi/pmvi records, 'S' (Switch) otherwise -- confirmed
    against the reference MassRoll workbook: enrol_type is only ever S or M,
    and priority_code (not enrol_type) is what distinguishes a plain Move-In
    from a Priority Move-In."""
    return "M" if (rec.get("mvi") or rec.get("pmvi")) else "S"


def _is_business_day(d: date) -> bool:
    return d.weekday() < 5


def _add_business_days(start: date, n: int) -> date:
    d = start
    added = 0
    while added < n:
        d += timedelta(days=1)
        if _is_business_day(d):
            added += 1
    return d


def _validate_switch_date(rec: dict, effective_d: Optional[date], today: date) -> Optional[str]:
    """Self Selected Switch dates (a specific date the customer/broker chose,
    as opposed to ASAP, Meter Read, or Move-In) must land on a business day
    and be at least 3 business days out, per the reference MassRoll
    workbook's "Enrollments Guide" tab and docs/ENROLLMENT_RULES.md. ASAP,
    Meter Read, and Move-In records aren't a customer-picked calendar date
    and are exempt."""
    if _resolve_enrol_type(rec) != "S" or rec.get("asap") or rec.get("meter_read"):
        return None
    if not effective_d:
        return None
    if not _is_business_day(effective_d):
        return f"Self-selected switch date {effective_d.isoformat()} is not a business day"
    earliest = _add_business_days(today, 3)
    if effective_d < earliest:
        return (
            f"Self-selected switch date {effective_d.isoformat()} is less than"
            f" 3 business days out (earliest allowed: {earliest.isoformat()})"
        )
    return None


async def _fetch_esi_meta(db: AsyncSession, esi_ids: list) -> dict:
    """Batch-fetch duns + meter_read_cycle for a set of ESI IDs."""
    ids = tuple({e for e in esi_ids if e})
    if not ids:
        return {}
    result = await db.execute(
        text("SELECT esi_id, duns, meter_read_cycle FROM esi_id_master WHERE esi_id IN :ids"),
        {"ids": ids},
    )
    return {r[0]: {"duns": r[1], "meter_read_cycle": r[2]} for r in result.fetchall()}


async def _next_meter_read_date(db: AsyncSession, duns, cycle, after: date) -> Optional[date]:
    if not duns or not cycle:
        return None
    result = await db.execute(
        text(
            "SELECT read_date FROM tdsp_meter_read_calendar"
            " WHERE tdsp_duns = :duns AND bill_cycle = :cycle AND read_date >= :after"
            " ORDER BY read_date ASC LIMIT 1"
        ),
        {"duns": duns, "cycle": cycle, "after": after},
    )
    row = result.fetchone()
    return row[0] if row else None


async def _resolve_effective_dates(db: AsyncSession, records: list) -> None:
    """Mutates each record in place: resolves the effective start date (Meter
    Read Date lookup when the meter_read flag is set), and attaches
    _duns / _priority_code / _effective_date for downstream use. ASAP is
    already resolved to today's date at form-submit time
    (app/pages/contracts/send.tsx buildPayload), so no ASAP handling is
    needed here."""
    esi_meta = await _fetch_esi_meta(db, [r.get("esiid") for r in records])
    today = date.today()

    for rec in records:
        meta = esi_meta.get(rec.get("esiid") or "", {})
        duns = meta.get("duns")
        rec["_duns"] = duns
        rec["_not_listed"] = bool(rec.get("esiid")) and rec["esiid"] not in esi_meta
        if rec.get("pmvi") and duns in _TDSP_BY_DUNS:
            rec["_priority_code"] = _TDSP_BY_DUNS[duns][1]

        raw = _parse_enrollment_date(rec.get("start_date"))
        raw_d = datetime.strptime(raw, "%Y-%m-%d").date() if raw else None
        effective_d = raw_d

        if rec.get("meter_read"):
            resolved = await _next_meter_read_date(db, duns, meta.get("meter_read_cycle"), today)
            if resolved:
                effective_d = resolved
                rec["start_date"] = resolved.isoformat()
                rec["_date_note"] = f"Meter Read Date resolved to {resolved.isoformat()}"
            else:
                rec["_date_note"] = (
                    "Meter Read Date requested but no TDSP calendar match found"
                    " -- using submitted date"
                )

        rec["_effective_date"] = effective_d
        rec["_date_error"] = _validate_switch_date(rec, effective_d, today)


def _parse_enrollment_date(d) -> Optional[str]:
    """Convert MM/DD/YYYY or YYYY-MM-DD to YYYY-MM-DD for MySQL DATE."""
    if not d:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(str(d).strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


# ── MasterRoll 2016 column layout (128 cols, A–DX) ───────────────────────────

_HEADERS = [
    "Batch_No", "Batch_File_Name", "Source", "source_line", "ENROLL_SERIAL_NO",
    "Sic_Code", "Cust_Class", "Referred_Code", "Referred_Cust_ID", "Credit_Rate2",
    "Credit_Score", "Credit_Score_Source", "Credit_Score_Date", "Cust_Type",
    "Master_Id", "Master_Ref", "Agent_Code", "Premise_ID", "Plan_Group",
    "Request_Date", "Enrol_Type", "Offcycle_Switch_Date", "Company_Name",
    "Cust_Firstname", "Cust_Lastname", "Cust_Mi", "SSN", "Phone1",
    "Cm_Address1", "Cm_Address2", "Cm_Address3", "Cm_City", "Cm_State", "Cm_Zip",
    "Phone2", "Email_Address", "Contact1", "Contact2", "Account_Rep",
    "Life_Support", "waiver_notice", "cust_status", "plan_id1", "plan_id2",
    "plan_id3", "cust_ref_id", "billto_cust_id", "lock_box", "pay_term",
    "cust_bill_type", "cust_bill_mode",
    "tax_exempt1", "tax_exempt2", "tax_exempt3", "tax_exempt4",
    "tax_exempt5", "tax_exempt6", "tax_exempt7", "tax_exempt8",
    "credit_id", "edi_bill_presenter", "deposit_plan", "deposit_amount",
    "deposit_pay_type", "deposit_aba_nbr", "deposit_account_no", "deposit_cc_no",
    "deposit_expiry_YYYY", "deposit_expiry_MM", "deposit_security_code",
    "deposit_pay_amount", "Deposit_charge", "deposit_acct_type", "deposit_card_type",
    "plan_id_t1", "plan_id_t1_rate", "plan_id_t1_rateper",
    "plan_id_t2", "plan_id_t2_rate", "plan_id_t2_rateper",
    "plan_id_t3", "plan_id_t3_rate", "plan_id_t3_rateper",
    "use_data_from_file",
    "pm_address1", "pm_address2", "pm_city", "pm_state", "pm_zip",
    "pm_county", "pm_country", "pm_duns", "pm_meter", "pm_multiplier",
    "priority_code", "multi_plan", "multi_plan_rate", "spouse_email", "cust_fax1",
    "use_cust_id", "promo_code", "cust_coments",
    "contract_ind", "contract_no", "master_contract_no",
    "contract_date", "contract_start_date", "contract_end_date", "contract_term",
    "contract_type", "calc_method", "sys_charge_code_st", "rate_type",
    "contract_rate", "adder1_rate", "adder2_rate", "agent_duns",
    "flat_chg_amt", "trueup_term", "agent_commission_rate", "contract_comments",
    "mcp_multiplier", "fixed_rate_factor", "default_contract_id",
    "enroll_product", "flow_status", "current_rate", "current_rate_json",
]

_COL = {
    "batch_no":        1,
    "batch_file_name": 2,
    "source":          3,
    "serial_no":       5,
    "cust_type":       14,
    "master_id":       15,
    "agent_code":      17,
    "premise_id":      18,
    "plan_group":      19,
    "request_date":    20,
    "enrol_type":      21,
    "offcycle_switch": 22,
    "priority_code":   95,
    "company_name":    23,
    "cust_firstname":  24,
    "cust_lastname":   25,
    "cm_address2":     30,
    "cm_city":         32,
    "cm_state":        33,
    "cm_zip":          34,
    "email_address":   36,
    "life_support":    40,
    "waiver_notice":   41,
    "cust_status":     42,
    "plan_id1":        43,
    "cust_ref_id":     46,
    "billto_cust_id":  47,
    "cust_bill_mode":  51,
    "tax_exempt1":     52,
    "contract_ind":   103,
    "contract_no":    104,
    "contract_date":  106,
    "contract_start": 107,
    "contract_term":  109,
    "contract_type":  110,
    "agent_comm":     120,
    "enroll_product": 125,
    "flow_status":    126,
    "current_rate":   127,
    "contract_rate":  114,
}


# tax_exempt1..8 in the sheet, in the order of the customer's contract screen
# (user, 2026-12-24). 100 = fully exempt, 0 = not exempt.
_SHEET_TAXES = ("city_tax_exempt", "county_tax_exempt", "state_tax_exempt", "grt_tax_exempt",
                "puc_tax_exempt", "mtacda_tax_exempt", "spdt_tax_exempt", "spdt2_tax_exempt")


def _build_row(rec: dict, batch_no: int, serial: int, t: Optional[dict] = None) -> list:
    """One line of the sheet. `t` = the contract terms saved for this meter."""
    row = [""] * 128
    if t:
        for i, flag in enumerate(_SHEET_TAXES):
            row[_COL["tax_exempt1"] - 1 + i] = t["tax"][flag]
        row[_COL["cust_type"] - 1] = t["cust_type"]
        row[_COL["master_id"] - 1] = t["master"] or ""

    try:
        rate = round(float(str(rec.get("contract_rate") or "0")) / 100, 6)
    except (ValueError, TypeError):
        rate = ""

    plan_group = rec.get("plan_group") or "C1"

    row[_COL["batch_no"] - 1]        = f"B{batch_no}"
    row[_COL["batch_file_name"] - 1] = "X2"
    row[_COL["source"] - 1]          = "BATCH"
    row[_COL["serial_no"] - 1]       = serial
    row[_COL["agent_code"] - 1]      = rec.get("broker_code") or ""
    row[_COL["premise_id"] - 1]      = rec.get("esiid") or ""
    row[_COL["plan_group"] - 1]      = plan_group
    row[_COL["request_date"] - 1]    = rec.get("start_date") or ""

    enrol_type = _resolve_enrol_type(rec)
    row[_COL["enrol_type"] - 1]      = enrol_type
    # Offcycle_Switch_Date is only for a self-selected-date Switch (a fee
    # applies); left blank for ASAP "standard" switches and for Move-Ins,
    # per the reference MassRoll workbook (massroll2012 tab, batch B3354).
    if enrol_type == "S" and not rec.get("asap"):
        row[_COL["offcycle_switch"] - 1] = rec.get("start_date") or ""
    if rec.get("pmvi") and rec.get("_priority_code"):
        row[_COL["priority_code"] - 1] = rec["_priority_code"]

    row[_COL["company_name"] - 1]    = rec.get("customer_name") or ""
    row[_COL["cust_firstname"] - 1]  = rec.get("cust_first_name") or ""
    row[_COL["cust_lastname"] - 1]   = rec.get("cust_last_name") or ""
    # Street address goes in cm_address2 (cm_address1 left blank), matching
    # the reference MassRoll workbook's real submitted rows.
    row[_COL["cm_address2"] - 1]     = rec.get("billing_address") or ""
    row[_COL["cm_city"] - 1]         = rec.get("billing_city") or ""
    row[_COL["cm_state"] - 1]        = rec.get("billing_state") or ""
    row[_COL["cm_zip"] - 1]          = rec.get("billing_zip") or ""
    row[_COL["email_address"] - 1]   = rec.get("customer_email") or ""
    row[_COL["life_support"] - 1]    = "N"
    row[_COL["waiver_notice"] - 1]   = "N"
    row[_COL["cust_status"] - 1]     = "P"
    row[_COL["plan_id1"] - 1]        = "PNCPOSTPAY"
    # Addition, consolidated billing -- Build Plan #9: link this ESI's
    # ERCOT masterroll row to the existing account it's billed under.
    if rec.get("billing_choice") == "consolidated" and rec.get("linked_cust_id"):
        row[_COL["cust_ref_id"] - 1]    = rec["linked_cust_id"]
        row[_COL["billto_cust_id"] - 1] = rec["linked_cust_id"]
    row[_COL["cust_bill_mode"] - 1]  = "Email" if rec.get("customer_email") else ""
    row[_COL["contract_ind"] - 1]    = "Y"
    row[_COL["contract_no"] - 1]     = rec.get("contract_no") or ""
    row[_COL["contract_date"] - 1]   = rec.get("start_date") or ""
    row[_COL["contract_start"] - 1]  = rec.get("start_date") or ""
    row[_COL["contract_term"] - 1]   = rec.get("term") or ""
    row[_COL["contract_type"] - 1]   = "FIXED"
    row[_COL["agent_comm"] - 1]      = rec.get("commission") or ""
    row[_COL["enroll_product"] - 1]  = _fee_to_pr(rec.get("meter_fees"), rec.get("lmp"))
    row[_COL["flow_status"] - 1]     = "-10"
    row[_COL["current_rate"] - 1]    = rate
    row[_COL["contract_rate"] - 1]   = rate

    return row


def _load_plan_group_map_query() -> str:
    return "SELECT premise_id, plan_group FROM contract_renewal WHERE premise_id IS NOT NULL"


def _expand_esiids(rows: list, plan_group_map: dict) -> list:
    """One record per ESI ID (the form allows commas or one per line). The
    plan group on record for the meter wins; otherwise the confirmation's own."""
    expanded: list = []
    for row in rows:
        ids = [e for e in re.split(r"[\s,;]+", row.get("esiid") or "") if e]
        for esid in list(dict.fromkeys(ids)) or [""]:
            nr = dict(row)
            nr["esiid"] = esid
            nr["plan_group"] = plan_group_map.get(esid) or row.get("plan_group")
            expanded.append(nr)
    return expanded


async def _apply_start_dates(db: AsyncSession, records: list) -> None:
    """A confirmation can cover several ESI IDs with different starts. One set
    for a single ESI ID replaces the confirmation's own; the rest is shared."""
    sids = sorted({r["sid"] for r in records})
    if not sids:
        return
    r = await db.execute(
        text("SELECT * FROM enrollment_start_dates WHERE confirmation_sid IN :sids")
        .bindparams(bindparam("sids", expanding=True)), {"sids": sids})
    own = {(m["confirmation_sid"], m["esi_id"]): m for m in r.mappings().all()}
    for rec in records:
        o = own.get((rec["sid"], rec["esiid"]))
        rec["own_start"] = o["start_type"] if o else None
        if o:
            rec["asap"], rec["meter_read"] = int(o["start_type"] == "asap"), int(o["start_type"] == "meter_read")
            if o["start_type"] == "date":
                rec["start_date"] = o["start_date"].isoformat()
            elif o["start_type"] == "asap":
                rec["start_date"] = date.today().isoformat()


async def _drop_enrolled(db: AsyncSession, records: list) -> list:
    """Leave out ESI IDs a partly enrolled confirmation has already enrolled.
    One whose ESI IDs are all enrolled stays, so it can still be finished."""
    counts: dict = {}
    for r in records:
        counts[r["sid"]] = counts.get(r["sid"], 0) + 1
    several = [s for s, n in counts.items() if n > 1]
    if not several:
        return records
    r = await db.execute(text("""
        SELECT DISTINCT h.confirmation_sid, h.esi_id
        FROM enrollment_history h
        JOIN contract_renewal c ON c.serial = h.contract_serial
        WHERE h.confirmation_sid IN :sids AND h.event IN ('enrolled', 'contract_added')
          AND c.status <> 'cancelled'
    """).bindparams(bindparam("sids", expanding=True)), {"sids": several})
    done = set(r.all())
    left = {r["sid"] for r in records if (r["sid"], r["esiid"]) not in done}
    return [r for r in records if r["sid"] not in left or (r["sid"], r["esiid"]) not in done]


# ── Request models ────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    record_sids: list[int]
    date_from: Optional[str] = None
    date_to: Optional[str] = None


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.get("/pending")
async def get_pending(
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    broker_code: Optional[str] = Query(None),
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    filters = ["cl.enroll_check = 0"]
    params: dict = {}

    # start_date is text, saved as MM/DD/YYYY by the contract form (a few as ISO).
    start = "COALESCE(STR_TO_DATE(cl.start_date, '%m/%d/%Y'), STR_TO_DATE(cl.start_date, '%Y-%m-%d'))"
    dates = []
    if date_from:
        dates.append(f"{start} >= :date_from")
        params["date_from"] = date_from
    if date_to:
        dates.append(f"{start} <= :date_to")
        params["date_to"] = date_to
    if dates:
        # Held ones, and those given their own start, show whatever the range is.
        filters.append(f"(({' AND '.join(dates)}) OR {start} > :held_after"
                       " OR cl.sid IN (SELECT confirmation_sid FROM enrollment_start_dates))")
        params["held_after"] = (date.today() + timedelta(days=FUTURE_DAYS)).isoformat()
    if broker_code:
        filters.append("cl.broker_code = :broker_code")
        params["broker_code"] = broker_code

    where = " AND ".join(filters)

    result = await db.execute(
        text(f"""
            SELECT
                cl.sid, cl.esiid, cl.customer_name, cl.broker_code, cl.broker_name,
                cl.start_date, cl.term, cl.contract_rate, cl.meter_fees, cl.lmp,
                cl.tax_exempt, cl.customer_email, cl.contract_no, cl.date_modified,
                cl.commission, cl.type_of_contract, cl.bundled, cl.plan_group,
                cl.asap, cl.meter_read, cl.pmvi, cl.mvi, cl.switch_flag, cl.contract_received
            FROM confirmation_log cl
            WHERE {where}
            ORDER BY cl.date_modified DESC
        """),
        params,
    )
    rows = [dict(r) for r in result.mappings().all()]

    pg_result = await db.execute(text(_load_plan_group_map_query()))
    plan_group_map = {r[0]: r[1] for r in pg_result.fetchall()}

    expanded = await _drop_enrolled(db, _expand_esiids(rows, plan_group_map))
    await _apply_start_dates(db, expanded)
    await _resolve_effective_dates(db, expanded)

    # Future Date > 30 days is held out of the pending batch per
    # docs/ENROLLMENT_RULES.md. It comes back by itself once it is within 30
    # days; the screen lists what is held.
    holdout_cutoff = date.today() + timedelta(days=FUTURE_DAYS)
    held_for_future = []
    still_pending = []
    for row in expanded:
        eff = row.get("_effective_date")
        if eff and eff > holdout_cutoff:
            held_for_future.append(row)
        else:
            still_pending.append(row)
    expanded = still_pending

    for row in expanded:
        row["effective_start_date"] = row["_effective_date"].isoformat() if row.get("_effective_date") else None
        row["enrol_type"] = _resolve_enrol_type(row)
        row["priority_code"] = row.get("_priority_code")
        row["date_note"] = row.get("_date_note")
        row["date_warning"] = row.get("_date_error")
        row["not_signed"] = not row.pop("contract_received", None)   # a warning only, it blocks nothing
        row["not_listed"] = row.get("_not_listed", False)   # a person reviews it; it blocks nothing
        for k in ("_effective_date", "_duns", "_not_listed", "_priority_code", "_date_note", "_date_error"):
            row.pop(k, None)

    plan_result = await db.execute(
        text("SELECT id, base_fee, plan_id, plan_name, paired_with FROM plan_codes WHERE active = 1 ORDER BY id")
    )
    plan_list = [dict(r) for r in plan_result.mappings().all()]

    fee_to_plan: dict = {}
    for p in plan_list:
        key = f"{float(p['base_fee']):.2f}"
        if key not in fee_to_plan:
            fee_to_plan[key] = p

    plan_by_id = {p["plan_id"]: p for p in plan_list}

    for row in expanded:
        fee = _clean_fee(row.get("meter_fees"))
        plan = fee_to_plan.get(fee)
        row["suggested_plan"] = plan["plan_id"] if plan else None
        row["suggested_plan_name"] = plan["plan_name"] if plan else None
        if plan and plan.get("paired_with"):
            paired = plan_by_id.get(plan["paired_with"])
            row["paired_plan"] = paired["plan_id"] if paired else None
            row["paired_plan_name"] = paired["plan_name"] if paired else None
        else:
            row["paired_plan"] = None
            row["paired_plan_name"] = None

    held_for_future_preview = [
        {
            "sid": r.get("sid"),
            "esiid": r.get("esiid"),
            "customer_name": r.get("customer_name"),
            "type_of_contract": r.get("type_of_contract"),
            "start_date": r["_effective_date"].isoformat(),
            "own_start": r["own_start"],
            "sends_on": (r["_effective_date"] - timedelta(days=FUTURE_DAYS)).isoformat(),
        }
        for r in sorted(held_for_future, key=lambda x: x["_effective_date"])
    ]

    return {
        "records": expanded,
        "total": len(expanded),
        "held_for_future": len(held_for_future),
        "held_for_future_records": held_for_future_preview,
    }


@router.get("/plan-codes")
async def get_plan_codes(
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    result = await db.execute(
        text("SELECT * FROM plan_codes WHERE active = 1 ORDER BY customer_type, base_fee, plan_id")
    )
    rows = [dict(r) for r in result.mappings().all()]

    grouped: dict = {}
    for row in rows:
        ctype = row.get("customer_type") or "other"
        grouped.setdefault(ctype, []).append(row)
    return grouped


async def _load_confirmations(db: AsyncSession, sids: list[int]) -> list:
    """The selected confirmations, one record per ESI ID. The rows stay locked
    until commit so two people cannot enroll the same confirmation at once."""
    if not sids:
        raise HTTPException(status_code=400, detail="No record sids provided")
    result = await db.execute(
        text("""
            SELECT
                cl.sid, cl.esiid, cl.customer_name, cl.broker_code, cl.broker_name,
                cl.start_date, cl.term, cl.contract_rate, cl.meter_fees, cl.lmp,
                cl.customer_email, cl.contract_no, cl.commission, cl.mill, cl.tax_exempt,
                cl.type_of_contract, cl.linked_cust_id, cl.billing_choice,
                cl.billing_address, cl.billing_city, cl.billing_state, cl.billing_zip,
                cl.plan_group, cl.plan_id, cl.cust_first_name, cl.cust_last_name,
                cl.asap, cl.meter_read, cl.pmvi, cl.mvi, cl.switch_flag,
                cl.bundled, cl.due_days, cl.late_fee_pct, cl.paper_bill
            FROM confirmation_log cl
            WHERE cl.sid IN :sids
            ORDER BY cl.customer_name
            FOR UPDATE
        """).bindparams(bindparam("sids", expanding=True)),
        {"sids": sids},
    )
    records = [dict(r) for r in result.mappings().all()]
    if not records:
        raise HTTPException(status_code=404, detail="No matching records found")
    pg_result = await db.execute(text(_load_plan_group_map_query()))
    expanded = _expand_esiids(records, {r[0]: r[1] for r in pg_result.fetchall()})
    await _apply_start_dates(db, expanded)
    return expanded


async def _new_batch(db: AsyncSession, payload: dict, status: str = "generated",
                     date_from=None, date_to=None) -> str:
    """The batch number is the batch's own row id, so it is never given twice."""
    r = await db.execute(
        text("""
            INSERT INTO enrollment_batches (batch_no, generated_by, record_count, date_from, date_to, status)
            VALUES ('', :by, 0, :date_from, :date_to, :status)
        """),
        {"by": core.actor(payload)[1], "date_from": date_from or None,
         "date_to": date_to or None, "status": status},
    )
    batch_no = str(r.lastrowid)
    await db.execute(text("UPDATE enrollment_batches SET batch_no = :b WHERE id = :b"), {"b": batch_no})
    return batch_no


def _outcome(rec: dict, reason: str) -> dict:
    return {"sid": rec.get("sid"), "esi_id": rec.get("esiid") or "",
            "customer_name": rec.get("customer_name", ""), "reason": reason}


async def _enroll_all(db: AsyncSession, expanded: list, enroll_one) -> dict:
    """Enroll every record; one that cannot be enrolled is skipped with its
    reason. A confirmation leaves the pending list only when every one of its
    ESI IDs is enrolled."""
    done, skipped, notes, unfinished = [], [], [], set()
    before = {sid: await core.already_enrolled(db, sid) for sid in {r["sid"] for r in expanded}}
    for rec in expanded:
        if not rec["esiid"]:
            skipped.append(_outcome(rec, "No ESI ID on the confirmation"))
            unfinished.add(rec["sid"])
            continue
        if rec["esiid"] in before[rec["sid"]]:
            skipped.append(_outcome(rec, "Already enrolled from this confirmation. Later edits to it "
                                         "were not applied to the contract"))
            continue
        try:
            res = await enroll_one(rec, core.contract_kind(rec.get("type_of_contract")))
        except EnrollmentError as e:
            skipped.append(_outcome(rec, str(e)))
            unfinished.add(rec["sid"])
            continue
        done.append((rec, res))
        notes += [_outcome(rec, n) for n in res["notes"]]
    finished = sorted({r["sid"] for r in expanded} - unfinished)
    if finished:
        await db.execute(
            text("UPDATE confirmation_log SET enroll_check = 1 WHERE sid IN :sids")
            .bindparams(bindparam("sids", expanding=True)), {"sids": finished})
    return {"done": done, "skipped": skipped, "notes": notes, "finished_sids": finished}


async def _close_batch(db: AsyncSession, batch_no: str, count: int) -> None:
    """Save the batch, or remove its empty row when nothing was enrolled."""
    if count:
        await db.execute(text("UPDATE enrollment_batches SET record_count = :n WHERE batch_no = :b"),
                         {"n": count, "b": batch_no})
    else:
        await db.execute(text("DELETE FROM enrollment_batches WHERE batch_no = :b"), {"b": batch_no})
    await db.commit()


@router.post("/generate-masterroll")
async def generate_masterroll(
    body: GenerateRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Enroll the selected confirmations that go to ERCOT and return the
    MassRoll sheet. Each one gets its home, customer ID, default contract and
    contract here, 'pending' until Mark Active."""
    try:
        expanded = await _load_confirmations(db, body.record_sids)
        await _resolve_effective_dates(db, expanded)
        batch_no = await _new_batch(db, payload, "generated", body.date_from, body.date_to)

        async def enroll_one(rec: dict, kind: str) -> dict:
            if kind in ("Renewal", "B&E"):
                raise EnrollmentError(f"A {kind} does not go to ERCOT: use Create Internal Batch")
            if rec.get("_date_error"):
                raise EnrollmentError(rec["_date_error"])
            eff = rec.get("_effective_date")
            if eff and eff > date.today() + timedelta(days=FUTURE_DAYS):
                raise EnrollmentError(f"Starts {core.us_date(eff)}, more than {FUTURE_DAYS} days away: held until "
                                      f"{core.us_date(eff - timedelta(days=FUTURE_DAYS))}")
            res = await core.enroll_new(
                db, rec, kind, rec.get("_effective_date"), batch_no, payload,
                {"enrol_type": _resolve_enrol_type(rec), "priority_code": rec.get("_priority_code"),
                 "tdsp_duns": rec.get("_duns"),
                 "tdsp_name": _TDSP_BY_DUNS.get(rec.get("_duns"), (None, None))[0]})
            if rec.get("_date_note"):
                res["notes"].append(rec["_date_note"])
            return res

        out = await _enroll_all(db, expanded, enroll_one)
        await _close_batch(db, batch_no, len(out["done"]))
    except BaseException:
        await db.rollback()
        raise
    if not out["done"]:
        raise HTTPException(status_code=409, detail={
            "message": "Nothing was enrolled", "skipped": out["skipped"],
            "finished_sids": out["finished_sids"]})

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "MasterRoll"
    ws.cell(row=1, column=1, value="enrolment_queue")
    for col_idx, header in enumerate(_HEADERS, start=1):
        ws.cell(row=2, column=col_idx, value=header)
    for serial, (rec, res) in enumerate(out["done"], start=1):
        for col_idx, value in enumerate(_build_row(rec, batch_no, serial, res["terms"]), start=1):
            if value != "":
                ws.cell(row=serial + 2, column=col_idx, value=value)
    buffer = io.BytesIO()
    wb.save(buffer)

    # JSON, not a file response: the skipped list can be long, and response
    # headers have a size limit.
    return {
        "filename": f"MasterRoll {datetime.now().strftime('%Y-%m-%d')}.xlsx",
        "file": base64.b64encode(buffer.getvalue()).decode(),
        "batch_no": batch_no, "inserted": len(out["done"]),
        "skipped": out["skipped"], "notes": out["notes"], "finished_sids": out["finished_sids"],
    }


# ── Step 3: Batch management ──────────────────────────────────────────────────

@router.get("/batches")
async def list_batches(
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    result = await db.execute(
        text("""
            SELECT id, batch_no, generated_by, generated_at,
                   record_count, date_from, date_to, status, submitted_at
            FROM enrollment_batches
            ORDER BY generated_at DESC
        """)
    )
    rows = [dict(r) for r in result.mappings().all()]

    # Coerce non-serialisable types
    for row in rows:
        if row.get("generated_at") and not isinstance(row["generated_at"], str):
            row["generated_at"] = row["generated_at"].isoformat()
        if row.get("submitted_at") and not isinstance(row["submitted_at"], str):
            row["submitted_at"] = row["submitted_at"].isoformat()

    return {"batches": rows}


@router.post("/batches/{batch_no}/submit")
async def submit_batch(
    batch_no: str,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    result = await db.execute(
        text("SELECT id FROM enrollment_batches WHERE batch_no = :batch_no"),
        {"batch_no": batch_no},
    )
    if not result.fetchone():
        raise HTTPException(status_code=404, detail="Batch not found")

    await db.execute(
        text("""
            UPDATE enrollment_batches
            SET status = 'submitted', submitted_at = NOW()
            WHERE batch_no = :batch_no
        """),
        {"batch_no": batch_no},
    )
    submitted = await core.submit_batch(db, batch_no, payload)
    await db.commit()
    return {"ok": True, "batch_no": batch_no, "status": "submitted", "submitted": submitted}


# ── Step 4: Per-batch customer view ──────────────────────────────────────────

@router.get("/batches/{batch_no}")
async def get_batch_customers(
    batch_no: str,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    batch_r = await db.execute(
        text("""
            SELECT id, batch_no, generated_by, generated_at,
                   record_count, date_from, date_to, status, submitted_at
            FROM enrollment_batches WHERE batch_no = :batch_no
        """),
        {"batch_no": batch_no},
    )
    batch_row = batch_r.mappings().fetchone()
    if not batch_row:
        raise HTTPException(status_code=404, detail="Batch not found")

    batch = dict(batch_row)
    if batch.get("generated_at") and not isinstance(batch["generated_at"], str):
        batch["generated_at"] = batch["generated_at"].isoformat()
    if batch.get("submitted_at") and not isinstance(batch["submitted_at"], str):
        batch["submitted_at"] = batch["submitted_at"].isoformat()

    cust_r = await db.execute(
        text("""
            SELECT customer_id, esi_id, company_name, status,
                   broker_code AS broker_id, broker_name, plan_group,
                   meter_fee, contract_start_date AS enrollment_date, contract_end_date,
                   enrol_type, contract_type, contract_rate, contract_term,
                   plan_id1, plan_id2, plan_id3, priority_code,
                   cust_first_name, cust_last_name, customer_email, customer_phone,
                   billing_address, billing_city, billing_state, billing_zip,
                   agent_commission_rate, mills, lmp, load_profile,
                   city_tax_exempt, county_tax_exempt, state_tax_exempt, mta_cda_tax_exempt,
                   spdt_tax_exempt, spdt2_tax_exempt, grt_tax_exempt, puc_tax_exempt,
                   tdsp_duns, tdsp_name, utility_account_number, confirmation_sid,
                   bundled, due_days, late_fee_pct, bill_mode, service_start, service_end,
                   ercot_status, ercot_start_date, 1 AS is_home
            FROM enrollment_masterroll
            WHERE batch_no = :batch_no
            ORDER BY customer_id
        """),
        {"batch_no": batch_no},
    )
    customers = [dict(r) for r in cust_r.mappings().all()]
    # Renewals and B&E add a contract to a customer who is already enrolled,
    # so they have no home in this batch. Batches from before migration 085
    # have contracts without a history line; those show as they are.
    ren_r = await db.execute(
        text("""
            SELECT c.cust_id AS customer_id, c.premise_id AS esi_id, c.company_name, c.status,
                   c.broker_code AS broker_id, c.broker_name, c.plan_group,
                   c.other_charge AS meter_fee, c.contract_start_date AS enrollment_date,
                   c.contract_end_date, c.contract_rate, c.bundled, c.due_days, c.late_fee_pct,
                   0 AS is_home
            FROM contract_renewal c
            LEFT JOIN enrollment_masterroll m
                   ON m.esi_id = c.premise_id AND m.batch_no = c.batch_no
            WHERE c.batch_no = :batch_no AND m.id IS NULL
              AND COALESCE(c.account_type, '') <> 'default'
            ORDER BY c.serial
        """),
        {"batch_no": batch_no},
    )
    customers += [dict(r) for r in ren_r.mappings().all()]
    for c in customers:
        if c.get("enrollment_date") and not isinstance(c["enrollment_date"], str):
            c["enrollment_date"] = str(c["enrollment_date"])
        if c.get("contract_end_date") and not isinstance(c["contract_end_date"], str):
            c["contract_end_date"] = str(c["contract_end_date"])

    return {"batch": batch, "customers": customers}


# ── Step 5: Activate / cancel customer ───────────────────────────────────────

async def _change(db: AsyncSession, action) -> dict:
    """Run one home change as a whole: saved completely or not at all."""
    try:
        res = await action
        await db.commit()
    except LookupError as e:
        await db.rollback()
        raise HTTPException(status_code=404, detail=str(e))
    except EnrollmentError as e:
        await db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    except BaseException:
        await db.rollback()
        raise
    return {"ok": True, **res}


@router.post("/activate/{customer_id}")
async def activate_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return await _change(db, core.activate(db, customer_id, payload))


@router.post("/cancel/{customer_id}")
async def cancel_customer(
    customer_id: str,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    res = await _change(db, core.cancel(db, customer_id, payload))
    return {**res, "status": "cancelled"}


# ── Start date of one ESI ID ─────────────────────────────────────────────────

class StartDateRequest(BaseModel):
    sid: int
    esi_id: str
    start_type: Literal["asap", "meter_read", "date", "confirmation"]   # confirmation = back to its own
    start_date: Optional[str] = None


@router.post("/start-date")
async def set_start_date(
    body: StartDateRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Set when one ESI ID of a confirmation starts, without touching the others."""
    r = await db.execute(text("SELECT sid, esiid, enroll_check FROM confirmation_log WHERE sid = :s"), {"s": body.sid})
    conf = r.mappings().first()
    esi_id = body.esi_id.strip()
    if not conf or not esi_id or esi_id not in {x["esiid"] for x in _expand_esiids([dict(conf)], {})}:
        raise HTTPException(status_code=404, detail="This ESI ID is not on that confirmation")
    if conf["enroll_check"] or esi_id in await core.already_enrolled(db, body.sid):
        raise HTTPException(status_code=409, detail="This ESI ID is already enrolled")
    day = core.to_date(body.start_date) if body.start_type == "date" else None
    if body.start_type == "date" and (not day or day < date.today()):
        raise HTTPException(status_code=400, detail="Give a start date that is today or later")
    if body.start_type == "confirmation":
        await db.execute(text("DELETE FROM enrollment_start_dates WHERE confirmation_sid = :s AND esi_id = :e"),
                         {"s": body.sid, "e": esi_id})
    else:
        await db.execute(text("""
            INSERT INTO enrollment_start_dates (confirmation_sid, esi_id, start_type, start_date, set_by)
            VALUES (:s, :e, :t, :d, :by)
            ON DUPLICATE KEY UPDATE start_type = :t, start_date = :d, set_by = :by
        """), {"s": body.sid, "e": esi_id, "t": body.start_type, "d": day, "by": core.actor(payload)[1][:200]})
    await db.commit()
    return {"ok": True}


# ── ERCOT's answers, going final, closing ─────────────────────────────────────

class ErcotResponse(BaseModel):
    tran_type: Literal["accept", "reject", "complete", "enrollment_cancelled",
                       "switch_away", "move_out", "leave_cancelled"]
    esi_id: str = Field(min_length=1, max_length=50)
    effective_date: Optional[str] = None
    tracking_no: Optional[str] = Field(None, max_length=80)
    reason_code: Optional[str] = None
    reason: Optional[str] = None


class ErcotResponses(BaseModel):
    responses: list[ErcotResponse] = Field(min_length=1, max_length=1000)
    source: Literal["manual", "api"] = "manual"


@router.get("/ercot-responses")
async def list_ercot_responses(
    status: Optional[str] = Query(None),
    limit: int = Query(200, ge=1, le=1000),
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    where = "WHERE status = :status" if status else ""
    r = await db.execute(text(f"""
        SELECT id, tran_type, esi_id, tracking_no, effective_date, reason_code, reason, source, status,
               result_note, customer_id, recorded_by, received_at, handled_by, handled_at
        FROM ercot_responses {where} ORDER BY id DESC LIMIT :n
    """), {"n": limit, **({"status": status} if status else {})})
    waiting = (await db.execute(text("SELECT COUNT(*) FROM ercot_responses WHERE status = 'needs_review'"))).scalar()
    return {"responses": [dict(m) for m in r.mappings().all()], "needs_review": waiting, "types": lifecycle.TYPES}


@router.post("/ercot-responses")
async def record_ercot_responses(
    body: ErcotResponses,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Save ERCOT's answers in the order given and apply each one. One that
    cannot be applied is kept for a person, with the reason."""
    results = [await lifecycle.record(db, x.model_dump(), payload, body.source) for x in body.responses]
    counts: dict = {}
    for x in results:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    return {"results": results, "counts": counts}


class RetryRequest(BaseModel):
    effective_date: Optional[str] = None


@router.post("/ercot-responses/{response_id}/retry")
async def retry_ercot_response(
    response_id: int,
    body: RetryRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return await _change(db, lifecycle.retry(db, response_id, payload, body.effective_date))


class DismissRequest(BaseModel):
    note: str


@router.post("/ercot-responses/{response_id}/dismiss")
async def dismiss_ercot_response(
    response_id: int,
    body: DismissRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return await _change(db, lifecycle.dismiss(db, response_id, payload, body.note))


@router.get("/going-final")
async def list_going_final(
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return {"customers": await lifecycle.going_final(db)}


@router.post("/going-final/close")
async def close_going_final(
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Close every customer whose final bill is posted (the daily run does the same)."""
    return await _change(db, lifecycle.close_finished(db, payload))


# ── Create Internal Batch (no Excel — Renewals / Assignments / B&E) ───────────

class InternalBatchRequest(BaseModel):
    record_sids: list[int]


@router.post("/create-internal-batch")
async def create_internal_batch(
    body: InternalBatchRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Renewals, B&E and Assignments that do not go to ERCOT. A Renewal or B&E
    adds its contract to the customer at once. An Assignment makes a new
    customer, active at once if its start date has come, else pending."""
    try:
        expanded = await _load_confirmations(db, body.record_sids)
        batch_no = await _new_batch(db, payload, "internal")

        async def enroll_one(rec: dict, kind: str) -> dict:
            start = core.to_date(rec.get("start_date"))
            if kind in ("Renewal", "B&E"):
                return await core.enroll_existing(db, rec, kind, start, batch_no, payload)
            if kind != "Assignment":
                raise EnrollmentError(f"A {kind} enrollment goes to ERCOT: use Generate MassRoll")
            if rec.get("mvi") or rec.get("pmvi") or rec.get("switch_flag"):
                raise EnrollmentError("This Assignment has a move-in or switch, so it goes to ERCOT: "
                                      "use Generate MassRoll")
            res = await core.enroll_new(db, rec, kind, start, batch_no, payload, {})
            if start <= date.today():
                cid = res["home"]["customer_id"]
                try:
                    async with db.begin_nested():
                        await core.activate(db, cid, payload)
                except EnrollmentError as e:
                    res["notes"].append(f"Enrolled but not active yet: {e}")
            else:
                res["notes"].append(f"Starts {core.us_date(start)}: mark it active on that day")
            return res

        out = await _enroll_all(db, expanded, enroll_one)
        await _close_batch(db, batch_no, len(out["done"]))
    except BaseException:
        await db.rollback()
        raise
    return {"batch_no": batch_no if out["done"] else None, "inserted": len(out["done"]),
            "skipped": out["skipped"], "notes": out["notes"], "finished_sids": out["finished_sids"]}


# ── Existing customers: give every customer who has contracts a home ─────────

@router.get("/existing-customers/check")
async def check_existing_customers(
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """Trial run: totals and problems. Saves nothing."""
    return enrollment_load.report(await enrollment_load.plan(db))


class ExistingLoadRequest(BaseModel):
    expected: int   # customers to create, as shown by the trial run


@router.post("/existing-customers/load")
async def load_existing_customers(
    body: ExistingLoadRequest,
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return await _change(db, enrollment_load.load(db, body.expected, payload))


# ── Master and sub accounts, from a filled MassRoll sheet ────────────────────

_MAX_SHEET = 20 * 1024 * 1024


async def _sheet(file: UploadFile) -> bytes:
    data = await file.read(_MAX_SHEET + 1)
    if len(data) > _MAX_SHEET:
        raise HTTPException(status_code=413, detail="The file is larger than 20 MB")
    return data


@router.post("/masters/check")
async def check_masters(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    """What the sheet would change. Saves nothing."""
    try:
        return enrollment_masters.report(await enrollment_masters.plan(db, await _sheet(file)))
    except EnrollmentError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/masters/save")
async def save_masters(
    file: UploadFile = File(...),
    expected: int = Form(...),
    db: AsyncSession = Depends(get_db),
    payload: dict = Depends(require_auth),
):
    return await _change(db, enrollment_masters.save(db, await _sheet(file), expected, payload))


# ── The enrollment agent ──────────────────────────────────────────────────────

from routers import enrollment_agent as _agent  # noqa: E402  (it uses this file's functions)

router.include_router(_agent.router)
