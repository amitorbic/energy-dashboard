# =============================================================================
# routers/imports.py
# Generic file import handler — used by all modules.
# Handles column detection, mapping save/load, and commit for any file type.
# =============================================================================

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from typing import Optional
import pandas as pd
import io
import os
import json
import tempfile
from datetime import date
import re

from utils.database import get_db
from utils import ar_intake
from controllers import payment_files
from controllers.account_ledger import LedgerError
from middleware.auth import require_auth

# Every route needs a logged-in user; _require_file_type_access then checks
# the module that owns the data the file would change.
router = APIRouter(
    prefix="/api/imports", tags=["imports"], dependencies=[Depends(require_auth)]
)

# Which ORBIC module a file type writes into (matches main.py's gating of the
# collections router, operations, and the payments router, audit).
FILE_TYPE_MODULE = {
    "AR_SHEET": "operations",
    "PAYMENT_SHEET": "audit",
    "BILLING_SHEET": "audit",
    "HISTORY_SHEET": "audit",
}

# The payments module's files: checked before loading, and the same file only once.
PAYMENT_FILES = ("PAYMENT_SHEET", "HISTORY_SHEET")

ALLOWED_EXTS = (".xlsx", ".xls", ".csv")
_FILE_KEY_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _actor(user: dict) -> str:
    """Who ran the import, for the audit trail (same rule as collections)."""
    return str(user.get("username") or user.get("email") or user.get("user_id") or "unknown")


def _require_file_type_access(user: dict, file_type: str) -> None:
    if file_type not in FILE_TYPE_CONFIG:
        raise HTTPException(status_code=400, detail=f"Unknown file_type: {file_type}")
    module = FILE_TYPE_MODULE[file_type]
    modules = user.get("modules")  # legacy tokens have no claim: allowed, as in require_module
    if modules is not None and module not in modules:
        raise HTTPException(
            status_code=403,
            detail=f"The '{module}' module is not included in your ORBIC subscription",
        )


def _temp_path(file_key, filename) -> str:
    """Path of an uploaded file. file_key and filename come from the client,
    so only accept a UUID we issued and a known extension: anything else
    could point outside the upload folder (the file is read, then deleted)."""
    if not isinstance(file_key, str) or not _FILE_KEY_RE.match(file_key):
        raise HTTPException(status_code=400, detail="Invalid file_key")
    ext = os.path.splitext(filename or "")[1].lower() or ".xlsx"
    if ext not in ALLOWED_EXTS:
        raise HTTPException(status_code=400, detail="File must be .xlsx, .xls, or .csv")
    return os.path.join(TEMP_UPLOAD_DIR, f"{file_key}{ext}")

# Temp dir for files pending mapping confirmation
TEMP_UPLOAD_DIR = os.path.join(tempfile.gettempdir(), "orbic_uploads")
os.makedirs(TEMP_UPLOAD_DIR, exist_ok=True)

# =============================================================================
# SUPPORTED FILE TYPES
# Each file type defines its required + optional fields.
# Processors are registered at the bottom of this file.
# =============================================================================

_AR_SNAPSHOT_FIELDS = [
    "first_name",
    "last_name",
    "current_due",
    "aging_0_10",
    "aging_11_30",
    "aging_1_30",
    "aging_31_60",
    "aging_61_90",
    "aging_91_120",
    "aging_90_plus",
    "aging_121_150",
    "aging_151_180",
    "aging_180_plus",
    "debit_adj",
    "credit_adj",
    "category",
]

FILE_TYPE_CONFIG = {
    "AR_SHEET": {
        "label": "AR Summary Sheet",
        "required": ["esiid", "customer_name", "usage_balance", "days_overdue"],
        "optional": [
            "account_number",
            "etf_amount",
            "broker_name",
            "customer_email",
            "customer_phone",
            "premise_address",
            "track",
            "stage",
            "last_payment_date",
            "last_payment_amount",
            # Kept in the weekly snapshot (collections_ar_snapshot), which is
            # what roll rates / cure rates are learned from.
            *_AR_SNAPSHOT_FIELDS,
        ],
    },
    "PAYMENT_SHEET": {
        "label": "Payment Sheet",
        "required": ["amount", "payment_date"],
        "optional": ["account_number", "esiid", "customer_name", "method", "reference_number"],
    },
    "BILLING_SHEET": {
        "label": "Billing Sheet",
        "required": ["esiid", "invoice_amount", "invoice_date"],
        "optional": ["account_number", "customer_name", "due_date", "usage_kwh"],
    },
    "HISTORY_SHEET": {
        "label": "Old history of a new REP",
        "required": ["account_number", "entry_date", "entry_name", "entry_amount"],
        "optional": ["customer_name", "esiid", "posted_on", "comments", "made_by", "old_entered_by", "old_modified_by",
                     "old_modified_date", "old_id", "plan_group", "utility_name", "market", "operating_company", "trans_type",
                     "charge_code", "charge_desc", "tax_code", "tax_desc", "quantity"],
    },
}

ALL_SYSTEM_FIELDS = {
    # Shared
    "esiid": {"label": "ESIID / Premise ID"},
    "account_number": {"label": "Account number"},
    "customer_name": {"label": "Customer name"},
    # AR sheet
    "usage_balance": {"label": "Usage balance / total due"},
    "days_overdue": {"label": "Days overdue"},
    "etf_amount": {"label": "ETF amount"},
    "broker_name": {"label": "Broker name"},
    "customer_email": {"label": "Email"},
    "customer_phone": {"label": "Phone"},
    "premise_address": {"label": "Address"},
    "track": {"label": "Customer status / track (A, I, ACTIVE, INACTIVE)"},
    "last_payment_date": {"label": "Last payment date"},
    "last_payment_amount": {"label": "Last payment amount"},
    "stage": {"label": "Stage"},
    # Payment sheet
    "amount": {"label": "Payment amount"},
    "payment_date": {"label": "Payment date"},
    "method": {"label": "Payment method"},
    "reference_number": {"label": "Reference / check number"},
    # Billing sheet
    "invoice_amount": {"label": "Invoice amount"},
    "invoice_date": {"label": "Invoice date"},
    "due_date": {"label": "Due date"},
    "usage_kwh": {"label": "Usage (kWh)"},
    # Old history of a new REP
    "entry_date": {"label": "Entry date"},
    "entry_name": {"label": "Name of the entry (late fee, transfer...)"},
    "entry_amount": {"label": "Entry amount (plus = owed, minus = credit)"},
    "posted_on": {"label": "Posted date"},
    "comments": {"label": "Comments (staff only)"},
    "made_by": {"label": "Manual or system (1000 = manual, 0 = system)"},
    "old_entered_by": {"label": "Entered by"},
    "old_modified_by": {"label": "Changed by"},
    "old_modified_date": {"label": "Changed on"},
    "old_id": {"label": "Old system's ID for the entry"},
    "plan_group": {"label": "Plan group"},
    "utility_name": {"label": "Utility"},
    "market": {"label": "Market"},
    "operating_company": {"label": "Company"},
    "trans_type": {"label": "Transaction type"},
    "charge_code": {"label": "Charge code"},
    "charge_desc": {"label": "Charge description"},
    "tax_code": {"label": "Tax code"},
    "tax_desc": {"label": "Tax description"},
    "quantity": {"label": "Quantity"},
    # AR snapshot fields
    **{f: {"label": ar_intake.AR_FIELDS[f][0]} for f in _AR_SNAPSHOT_FIELDS},
    # Always available
    "skip": {"label": "— Skip this column —"},
}


# ar_intake has finer fields than the importer stores; these carry over.
_AR_FIELD_ALIASES = {"customer_status": "track"}


async def _ar_layouts(db: AsyncSession) -> dict:
    """Approved AR layouts: {fingerprint: {"headers": [...], "mapping": {...}}}."""
    rows = (
        await db.execute(text("SELECT fingerprint, headers, mapping FROM collections_ar_layouts"))
    ).fetchall()
    return {r[0]: {"headers": json.loads(r[1]), "mapping": json.loads(r[2])} for r in rows}


async def _latest_ar_as_of(db: AsyncSession):
    return (await db.execute(text("SELECT MAX(as_of) FROM collections_ar_imports"))).scalar()


def _parse_as_of(v):
    try:
        return date.fromisoformat(str(v)[:10]) if v else None
    except ValueError:
        raise HTTPException(status_code=400, detail="as_of must be YYYY-MM-DD")


def _read_table(path: str, file_type: str = "") -> "pd.DataFrame":
    """Whole first sheet, every cell as text. An old history workbook can start
    with a summary sheet, so there it is the sheet with the most rows.

    Letting pandas guess types turns a 22-digit ESIID into a float
    (1.0443720000e+21) and silently corrupts the account key.
    """
    if path.lower().endswith(".csv"):
        return pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[""])
    if file_type == "HISTORY_SHEET":
        sheets = pd.read_excel(path, dtype=str, sheet_name=None)
        name = max(sheets, key=lambda n: len(sheets[n]))
        df = sheets[name]
        df.attrs["sheet"] = (str(name), len(sheets))
        return df
    return pd.read_excel(path, dtype=str)


# =============================================================================
# AUTO-DETECT MAPPING
# Tries to guess the right system field from column name keywords.
# =============================================================================


# Payment sheets only: whole column names the keywords below don't know.
PAYMENT_COLUMNS = {
    "amount": "amount", "payment amount": "amount", "amount paid": "amount", "paid amount": "amount",
    "account number": "account_number", "account": "account_number", "customer number": "account_number",
    "method": "method", "payment method": "method", "payment type": "method",
    "reference number": "reference_number", "reference no": "reference_number", "reference": "reference_number",
    "check number": "reference_number", "check no": "reference_number",
    "date paid": "payment_date", "paid date": "payment_date",
}


def payment_mapping(columns: list) -> dict:
    """auto_detect_mapping, then the whole names above for fields no column has yet."""
    mapping = auto_detect_mapping(columns, "PAYMENT_SHEET")
    for col in columns:
        field = PAYMENT_COLUMNS.get(" ".join(str(col).lower().replace(".", " ").replace("_", " ").split()))
        if field and mapping[col] == "skip" and field not in mapping.values():
            mapping[col] = field
    return mapping


def auto_detect_mapping(columns: list, file_type: str) -> dict:
    mapping = {}
    for col in columns:
        lower = col.lower().strip()
        matched = "skip"

        if any(k in lower for k in ["premise", "esiid", "esi id", "esi_id"]):
            matched = "esiid"
        elif any(
            k in lower
            for k in ["company name", "comp name", "customer name", "cust name"]
        ):
            matched = "customer_name"
        elif any(
            k in lower
            for k in [
                "total due",
                "balance due",
                "amount due",
                "total due amount",
                "pay term",
            ]
        ):
            matched = "usage_balance"
        elif any(
            k in lower for k in ["days past", "days over", "days due", "past due days"]
        ):
            matched = "days_overdue"
        elif any(k in lower for k in ["cust id", "customer id", "account no", "acct"]):
            matched = "account_number"
        elif any(k in lower for k in ["agent name", "broker name", "broker"]):
            matched = "broker_name"
        elif "email" in lower:
            matched = "customer_email"
        elif any(k in lower for k in ["phone 1", "phone1", "primary phone"]):
            matched = "customer_phone"
        elif any(k in lower for k in ["address", "addr"]):
            matched = "premise_address"
        elif "etf" in lower:
            matched = "etf_amount"
        elif any(
            k in lower for k in ["last pay amount", "last payment amount", "pay amount"]
        ):
            matched = "amount"
        elif any(k in lower for k in ["last payment date", "payment date", "pay date"]):
            matched = "payment_date"
        elif any(k in lower for k in ["invoice amount", "inv amount", "total inv"]):
            matched = "invoice_amount"
        elif any(k in lower for k in ["invoice date", "inv date", "bill date"]):
            matched = "invoice_date"
        elif "due date" in lower:
            matched = "due_date"
        elif any(k in lower for k in ["kwh", "usage", "consumption"]):
            matched = "usage_kwh"

        # Only assign if relevant to this file type
        config = FILE_TYPE_CONFIG.get(file_type, {})
        relevant = config.get("required", []) + config.get("optional", [])
        if matched not in relevant:
            matched = "skip"

        mapping[col] = matched

    return mapping


# =============================================================================
# STEP 1 — DETECT COLUMNS
# Upload file, get headers + sample rows back.
# Returns saved mapping if one exists for this file_type.
# =============================================================================


@router.post("/detect-columns")
async def detect_columns(
    file: UploadFile = File(...),
    file_type: str = Query(..., description="AR_SHEET | PAYMENT_SHEET | BILLING_SHEET | HISTORY_SHEET"),
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    _require_file_type_access(user, file_type)
    if not (file.filename or "").lower().endswith(ALLOWED_EXTS):
        raise HTTPException(status_code=400, detail="File must be .xlsx, .xls, or .csv")

    content = await file.read()

    # Save file to temp dir with a unique key
    import uuid

    file_key = str(uuid.uuid4())
    ext = os.path.splitext(file.filename)[1].lower()
    temp_path = os.path.join(TEMP_UPLOAD_DIR, f"{file_key}{ext}")
    with open(temp_path, "wb") as f:
        f.write(content)

    # Billing sheets are plain data. Macro / embedded-object files are how
    # malware arrives in this channel ("past due invoice.xls"): refuse them.
    if ext != ".csv":
        why = ar_intake.active_content(temp_path)
        if why:
            os.remove(temp_path)
            raise HTTPException(
                status_code=400,
                detail=f"File refused: it contains active content ({why}). "
                "Export the sheet as plain .xlsx or .csv and upload that.",
            )

    try:
        df_full = _read_table(temp_path, file_type)
    except Exception as e:
        os.remove(temp_path)
        raise HTTPException(status_code=400, detail=f"Could not parse file: {e}")

    columns = list(df_full.columns)
    sample_rows = df_full.head(5).fillna("").astype(str).to_dict(orient="records")
    total_rows = len(df_full)

    # Load saved mapping for this file_type. AR sheets keep one mapping per
    # layout (collections_ar_layouts, looked up below); a single mapping
    # reused across layouts is how a customer id got mapped as the ESIID.
    saved_mapping = None
    if file_type != "AR_SHEET":
        result = await db.execute(
            text("SELECT mapping FROM column_mappings WHERE file_type = :ft LIMIT 1"),
            {"ft": file_type},
        )
        row = result.fetchone()
        saved_mapping = json.loads(row[0]) if row and row[0] else None
        # Each old system has its own layout: a mapping saved for another one is no use.
        if file_type == "HISTORY_SHEET" and saved_mapping and set(saved_mapping) != set(columns):
            saved_mapping = None
        # A payment sheet with other column names: the saved choices don't fit it.
        if file_type == "PAYMENT_SHEET" and saved_mapping and any(
                f != "skip" and c not in columns for c, f in saved_mapping.items()):
            saved_mapping = None

    config = FILE_TYPE_CONFIG[file_type]
    warnings: list[str] = []
    ar_extra: dict = {}
    column_notes: dict = {}

    if file_type == "AR_SHEET":
        # Evidence-based proposal: header words AND value shapes must agree,
        # and the key columns are decided by shape (tested on 300+ weekly sheets).
        data = df_full.where(df_full.notna(), None).values.tolist()
        profiles = ar_intake.profile(columns, data)
        proposals = ar_intake.propose_mapping(profiles)
        allowed = set(config["required"] + config["optional"])
        proposed = {}
        for pr in proposals:
            field = _AR_FIELD_ALIASES.get(pr.field, pr.field)
            proposed[pr.column] = field if field in allowed else "skip"
            if pr.field != "skip":
                column_notes[pr.column] = {
                    "field": pr.field,
                    "confidence": pr.confidence,
                    "evidence": pr.evidence,
                }
        warnings = ar_intake.mapping_warnings(proposals, profiles)

        # A layout approved before wins over the legacy single AR mapping.
        fp = ar_intake.fingerprint(columns)
        layouts = await _ar_layouts(db)
        if fp in layouts:
            saved_mapping = layouts[fp]["mapping"]
        else:
            near, sim = ar_intake.match_layout(
                columns, {k: v["headers"] for k, v in layouts.items()}
            )
            if near and sim >= 0.8:
                base = layouts[near]["mapping"]
                d = ar_intake.drift(base, profiles)
                saved_mapping = {
                    c: base.get(c, proposed.get(c, "skip")) for c in columns
                }
                if d.new:
                    warnings.append(
                        "New columns since this layout was approved: "
                        + ", ".join(d.new) + " (proposed below)."
                    )
                if d.missing:
                    warnings.append(
                        "Columns gone since last time: " + ", ".join(d.missing) + "."
                    )
                if d.shape_changed:
                    warnings.append(
                        "Values no longer fit their mapping: "
                        + ", ".join(d.shape_changed) + "."
                    )
        if saved_mapping:
            problem = ar_intake.key_column_problem(saved_mapping, profiles)
            if problem:
                warnings.insert(
                    0,
                    f"Saved mapping not used: {problem}. Showing a fresh proposal "
                    "instead. Check it, then tick 'save mapping'.",
                )
                saved_mapping = None
        guessed = ar_intake.sheet_date(file.filename)
        as_of = guessed or date.today()
        latest = await _latest_ar_as_of(db)
        if latest and as_of < latest:
            warnings.append(
                f"Week {as_of} is older than the latest imported week ({latest}): "
                "it will be kept as history only, current balances stay as they are."
            )
        ar_extra = {
            "fingerprint": fp,
            "as_of": as_of.isoformat(),
            "as_of_guessed": guessed is not None,
            "latest_as_of": latest.isoformat() if latest else None,
        }
        suggested_mapping = saved_mapping or proposed
    else:
        suggested_mapping = saved_mapping or (
            payment_files.history_mapping(columns) if file_type == "HISTORY_SHEET"
            else payment_mapping(columns) if file_type == "PAYMENT_SHEET"
            else auto_detect_mapping(columns, file_type))
        sheet, sheets = df_full.attrs.get("sheet", ("", 1))
        if sheets > 1:
            warnings.append(f"The file has {sheets} sheets. Only the longest one is read: \"{sheet}\", {total_rows:,} rows. "
                            "If that is the wrong one, save the right sheet as its own file.")
        ar_extra = {}

    return {
        "file_key": file_key,
        "filename": file.filename,
        "file_type": file_type,
        "columns": columns,
        "sample_rows": sample_rows,
        "total_rows": total_rows,
        "suggested_mapping": suggested_mapping,
        "is_saved_mapping": saved_mapping is not None,
        "warnings": warnings,
        "column_notes": column_notes,
        **ar_extra,
        "required_fields": config["required"],
        "optional_fields": config["optional"],
        "system_fields": [
            {
                "value": k,
                "label": v["label"],
                "required": k in config["required"],
            }
            for k, v in ALL_SYSTEM_FIELDS.items()
            if k in config["required"] + config["optional"] + ["skip"]
        ],
    }


# =============================================================================
# STEP 2 — SAVE MAPPING
# Persist column mapping for this file_type so it auto-loads next time.
# =============================================================================


@router.post("/save-mapping")
async def save_mapping(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    file_type = payload.get("file_type")
    mapping = payload.get("mapping", {})

    if not file_type or file_type not in FILE_TYPE_CONFIG:
        raise HTTPException(status_code=400, detail="Invalid file_type")
    _require_file_type_access(user, file_type)
    if not mapping:
        raise HTTPException(status_code=400, detail="Mapping cannot be empty")

    if file_type == "AR_SHEET":
        # The mapping lists every column of the sheet (skips included), so
        # its keys are the layout.
        columns = list(mapping.keys())
        await db.execute(
            text(
                """
                INSERT INTO collections_ar_layouts (fingerprint, headers, mapping, approved_by)
                VALUES (:fp, :h, :m, :by)
                ON DUPLICATE KEY UPDATE headers = :h, mapping = :m, approved_by = :by
            """
            ),
            {"fp": ar_intake.fingerprint(columns), "h": json.dumps(columns),
             "m": json.dumps(mapping), "by": _actor(user)},
        )
        await db.commit()
        return {"status": "saved", "file_type": file_type}
    await db.execute(
        text(
            """
            INSERT INTO column_mappings (file_type, mapping, mapped_by)
            VALUES (:ft, :mapping, :by)
            ON DUPLICATE KEY UPDATE mapping = :mapping, mapped_by = :by, updated_at = NOW()
        """
        ),
        {"ft": file_type, "mapping": json.dumps(mapping), "by": _actor(user)},
    )
    await db.commit()
    return {"status": "saved", "file_type": file_type}


# =============================================================================
# CHECK (payment files only)
# What the file holds with this mapping: rows, total, problems. Saves nothing.
# =============================================================================


@router.post("/check")
async def check_file(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    file_type, mapping = payload.get("file_type"), payload.get("mapping")
    if file_type not in PAYMENT_FILES or not isinstance(mapping, dict):
        raise HTTPException(status_code=400, detail="Give file_type PAYMENT_SHEET or HISTORY_SHEET, and the mapping")
    _require_file_type_access(user, file_type)
    missing = [r for r in FILE_TYPE_CONFIG[file_type]["required"] if r not in mapping.values()]
    if missing:
        raise HTTPException(status_code=400, detail=f"Missing required field mappings: {', '.join(missing)}")
    path = _temp_path(payload.get("file_key"), payload.get("filename"))
    if not os.path.exists(path):
        raise HTTPException(status_code=400, detail="Upload session expired — please re-upload the file.")
    rows = _apply_mapping(
        _read_table(path, file_type).fillna("").astype(str).to_dict(orient="records"), mapping, file_type)
    found = (await payment_files.check_history(db, rows) if file_type == "HISTORY_SHEET"
             else payment_files.check_payments(rows))
    return {**found, "refused": await payment_files.loaded_before(db, file_type, payment_files.file_hash(path))}


# =============================================================================
# STEP 3 — COMMIT
# Re-read the temp file, apply mapping, run the appropriate processor.
# =============================================================================


@router.post("/commit")
async def commit_import(
    payload: dict,
    db: AsyncSession = Depends(get_db),
    user: dict = Depends(require_auth),
):
    file_key = payload.get("file_key")
    file_type = payload.get("file_type")
    mapping = payload.get("mapping", {})
    save = payload.get("save_mapping", False)
    filename = payload.get("filename", "")

    if not file_key or not file_type or not mapping:
        raise HTTPException(
            status_code=400, detail="file_key, file_type, and mapping are required"
        )
    _require_file_type_access(user, file_type)

    # Validate required fields
    config = FILE_TYPE_CONFIG.get(file_type, {})
    required = config.get("required", [])
    mapped_values = set(v for v in mapping.values() if v and v != "skip")
    missing = [r for r in required if r not in mapped_values]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Missing required field mappings: {', '.join(missing)}",
        )

    # Find temp file
    temp_path = _temp_path(file_key, filename)
    ext = os.path.splitext(temp_path)[1]
    if not os.path.exists(temp_path):
        raise HTTPException(
            status_code=400,
            detail="Upload session expired — please re-upload the file.",
        )

    # Read file
    try:
        df = _read_table(temp_path, file_type)
        raw_rows = df.fillna("").astype(str).to_dict(orient="records")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not read file: {e}")

    # Save mapping if requested (AR sheets: per layout, further down)
    if save and file_type != "AR_SHEET":
        await db.execute(
            text(
                """
                INSERT INTO column_mappings (file_type, mapping, mapped_by)
                VALUES (:ft, :mapping, :by)
                ON DUPLICATE KEY UPDATE mapping = :mapping, mapped_by = :by, updated_at = NOW()
            """
            ),
            {"ft": file_type, "mapping": json.dumps(mapping), "by": _actor(user)},
        )

    # Apply mapping to rows
    mapped_rows = _apply_mapping(raw_rows, mapping, file_type)

    if file_type == "AR_SHEET":
        columns = list(df.columns)
        fp = ar_intake.fingerprint(columns)
        if save:
            await db.execute(
                text(
                    """
                    INSERT INTO collections_ar_layouts (fingerprint, headers, mapping, approved_by)
                    VALUES (:fp, :h, :m, :by)
                    ON DUPLICATE KEY UPDATE headers = :h, mapping = :m, approved_by = :by
                """
                ),
                {"fp": fp, "h": json.dumps([str(c) for c in columns]),
                 "m": json.dumps(mapping), "by": _actor(user)},
            )
        as_of = _parse_as_of(payload.get("as_of")) or ar_intake.sheet_date(filename) or date.today()
        from controllers.collections import process_ar_import, record_ar_snapshot

        latest = await _latest_ar_as_of(db)
        history_only = bool(latest and as_of < latest)
        if history_only:
            stats = {"created": 0, "updated": 0, "skipped": 0, "errors": []}
        else:
            stats = await process_ar_import(db, mapped_rows, _actor(user))
        snap = await record_ar_snapshot(
            db, mapped_rows, as_of=as_of, filename=filename, fingerprint=fp,
            actor=_actor(user), stats=stats, source="UPLOAD",
        )
        result = {
            "file_type": "AR_SHEET",
            "status": "COMPLETED" if not stats["errors"] else "COMPLETED_WITH_ERRORS",
            "created": stats["created"],
            "updated": stats["updated"],
            "skipped": stats["skipped"],
            "errors": stats["errors"],
            "as_of": as_of.isoformat(),
            "history_only": history_only,
            "snapshot_lines": snap["lines"],
        }
    elif file_type in PAYMENT_FILES:
        try:
            file_id = await payment_files.mark_loaded(
                db, file_type, payment_files.file_hash(temp_path), filename, _actor(user))
            if file_type == "HISTORY_SHEET":
                result = await payment_files.load_history(db, mapped_rows, file_id)
                await db.commit()
            else:
                result = await _process_payment_sheet(db, mapped_rows, _actor(user), file_id)
        except LedgerError as e:
            raise HTTPException(status_code=409, detail=str(e))
    else:
        # Route to the appropriate processor
        result = await _process(db, file_type, mapped_rows, _actor(user))

    # Cleanup temp file
    try:
        os.remove(temp_path)
    except Exception:
        pass

    return result


# =============================================================================
# APPLY MAPPING
# Transforms raw sheet rows into normalized dicts using the mapping.
# =============================================================================


def _apply_mapping(raw_rows: list, mapping: dict, file_type: str) -> list:
    mapped_rows = []
    for row in raw_rows:
        mapped = {}
        for src_col, dest_field in mapping.items():
            if not dest_field or dest_field == "skip":
                continue
            val = row.get(src_col, "")

            # Several sheet columns can map to one field (e.g. three name
            # columns -> customer_name). A blank one must not wipe a value an
            # earlier column already supplied.
            if dest_field in mapped and (val is None or str(val).strip() in ("", "nan")):
                continue

            # Type coercions. A payment's amount stays as the file has it, so one that
            # can't be read is shown as unreadable, not as 0.
            if file_type == "PAYMENT_SHEET" and dest_field == "amount":
                val = str(val).strip()
            elif dest_field in (
                "usage_balance",
                "etf_amount",
                "last_payment_amount",
                "current_due",
                "debit_adj",
                "credit_adj",
                *[f for f in _AR_SNAPSHOT_FIELDS if f.startswith("aging_")],
                "amount",
                "invoice_amount",
            ):
                try:
                    val = float(re.sub(r"[$,]", "", str(val)) or 0)
                except Exception:
                    val = 0.0
            elif dest_field in ("days_overdue",):
                try:
                    val = int(float(str(val).strip() or 0))
                except Exception:
                    val = 0
            else:
                val = str(val).strip()

            mapped[dest_field] = val
        mapped_rows.append(mapped)
    return mapped_rows


# =============================================================================
# PROCESSORS
# Each file type has its own processor function.
# Add new file types here without touching the endpoints above.
# =============================================================================


async def _process(db: AsyncSession, file_type: str, rows: list, actor: str) -> dict:
    if file_type == "AR_SHEET":
        return await _process_ar_sheet(db, rows, actor)
    elif file_type == "PAYMENT_SHEET":
        return await _process_payment_sheet(db, rows, actor)
    elif file_type == "BILLING_SHEET":
        return await _process_billing_sheet(db, rows)
    else:
        raise HTTPException(status_code=400, detail=f"No processor for {file_type}")


async def _process_ar_sheet(db: AsyncSession, rows: list, actor: str) -> dict:
    from controllers.collections import process_ar_import

    stats = await process_ar_import(db, rows, actor)
    return {
        "file_type": "AR_SHEET",
        "status": "COMPLETED" if not stats["errors"] else "COMPLETED_WITH_ERRORS",
        "created": stats["created"],
        "updated": stats["updated"],
        "skipped": stats["skipped"],
        "errors": stats["errors"],
    }


async def _process_payment_sheet(db: AsyncSession, rows: list, actor: str, file_id: Optional[int] = None) -> dict:
    """Every row goes to the waiting list; a person posts it from there. Rows with
    something missing or unreadable go too, marked with what is wrong."""
    from controllers.payments_waiting import add_waiting, read_amount

    processed, total = 0, payment_files.ZERO
    errors = []

    for number, row in payment_files.payment_rows(rows):
        try:
            async with db.begin_nested():
                await add_waiting(
                    db, actor, source="PAYMENT_SHEET", customer_id=row.get("account_number"),
                    esi_id=row.get("esiid"), customer_name=row.get("customer_name"),
                    amount=row.get("amount"), payment_date=row.get("payment_date"),
                    method=row.get("method"), reference_number=row.get("reference_number"),
                    file_row=number)
            processed += 1
            total += read_amount(row.get("amount")) or 0
        except Exception as e:
            errors.append(
                {"row": number, "esiid": row.get("esiid", ""), "error": str(e)}
            )
    if file_id is not None:
        await payment_files.finish_file(db, file_id, processed, total)
    await db.commit()

    return {
        "file_type": "PAYMENT_SHEET",
        "status": "COMPLETED" if not errors else "COMPLETED_WITH_ERRORS",
        "processed": processed,
        "total": float(total),
        "errors": errors,
    }


async def _process_billing_sheet(db: AsyncSession, rows: list) -> dict:
    # Placeholder — wire to billing module when ready
    return {
        "file_type": "BILLING_SHEET",
        "status": "COMPLETED",
        "processed": len(rows),
        "errors": [],
        "note": "Billing processor not yet connected",
    }
