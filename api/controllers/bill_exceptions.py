"""Bill exceptions that stop a bill from posting until someone decides.

The user's rule (2026-12-22): an exception is checked on the generated bill.
If it is approved, the bill posts as it is; if not, the bill is reverted, the
cause fixed, and the bill made again from the EDI.

Exceptions live in billing_periods.flags (the JSON list the period screens
already show). Approving one swaps the flag for "approved:<flag>"; reverting
re-derives the flags, so an approval never outlives the bill it was given on.
"""
import json
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# A sub meter billed under a master gets the master's due date. Raised when the
# sub's own contract says a different number of due days.
SUB_DUE_DAYS = "sub_due_days_differ_from_master"

# Two or more active contracts cover the same days of the service period
# (user, 2026-12-23: hold the bill until enrollment fixes the contracts).
# The energy charge counts those days once per contract, so it is too high.
CONTRACT_OVERLAP = "contracts_cover_same_days"

# The ESI ID has no active enrollment with a customer ID. The customer ID is
# never blank (user, 2026-12-23): enrollment issue, fix it, then revert.
NO_CUSTOMER_ID = "no_customer_id"

# The ESI ID has two or more active enrollments (homes) at once. Never
# possible (user, 2026-12-23): a big error, red-flagged, revert only.
ESI_ENROLLED_TWICE = "esi_has_two_active_customer_ids"

# Not a hold, only a flag: the ESI ID has a going-final and an active home and
# the going-final home has no service end saved, so it is taken as still
# running (user, 2026-12-24: flag it).
GOING_FINAL_NO_END = "going_final_home_has_no_end_date"

# Not an exception, only a mark: every contract of the period is bundled, so
# the TDSP's charges are in the contract rate and are not billed again.
BUNDLED = "bundled_contract"

# The period has a bundled and a non-bundled contract. The TDSP bills the
# whole period in one amount, so it is charged in full and a person decides.
BUNDLED_MIXED = "bundled_and_non_bundled_contracts"

# Exceptions that hold a bill back from posting until approved.
HOLD = (SUB_DUE_DAYS, CONTRACT_OVERLAP, NO_CUSTOMER_ID, ESI_ENROLLED_TWICE, BUNDLED_MIXED)

# Held exceptions that cannot be approved: the bill must be reverted and the
# cause fixed (user, 2026-12-23: contracts must never cover the same days).
REVERT_ONLY = (CONTRACT_OVERLAP, NO_CUSTOMER_ID, ESI_ENROLLED_TWICE)

APPROVED = "approved:"


class BillExceptionError(Exception):
    pass


def open_exceptions(flags) -> list[str]:
    """The holding exceptions on a period that nobody has approved yet."""
    flags = json.loads(flags) if isinstance(flags, str) else (flags or [])
    return [f for f in flags if f in HOLD]


async def period_flags(db: AsyncSession, invoice_id: int):
    r = await db.execute(text("""
        SELECT i.status, i.invoice_number, i.billing_period_id, bp.flags
        FROM invoices i LEFT JOIN billing_periods bp ON bp.id = i.billing_period_id
        WHERE i.id = :id
    """), {"id": invoice_id})
    return r.mappings().first()


async def approve(db: AsyncSession, invoice_id: int, flag: str, user: dict, note: str = "") -> dict:
    """Approve one exception on one draft bill, and log who did it."""
    if flag not in HOLD:
        raise BillExceptionError(f"'{flag}' is not an exception that can be approved")
    if flag in REVERT_ONLY:
        raise BillExceptionError(f"'{flag}' cannot be approved: revert the bill, fix the cause, and bill again")
    row = await period_flags(db, invoice_id)
    if not row:
        raise BillExceptionError(f"Invoice {invoice_id} not found")
    if row["status"] != "draft":
        raise BillExceptionError(f"Invoice {invoice_id} is '{row['status']}', only a draft bill's exception can be approved")
    flags = json.loads(row["flags"]) if row["flags"] else []
    if flag not in flags:
        raise BillExceptionError(f"Invoice {invoice_id} has no open '{flag}' exception")
    flags = [APPROVED + f if f == flag else f for f in flags]
    await db.execute(text("UPDATE billing_periods SET flags = :f WHERE id = :id"),
                     {"f": json.dumps(flags), "id": row["billing_period_id"]})
    note = (note or "").strip()
    action = (f"Approved bill exception {flag} on invoice {row['invoice_number']} "
              f"(id {invoice_id}, billing_period {row['billing_period_id']})"
              + (f' note="{note}"' if note else ""))
    await db.execute(text(
        "INSERT INTO user_log (uid, user_name, broker_name, action, date, flag) "
        "VALUES (:uid, :uname, NULL, :action, :date, 'bill_exception_approve')"
    ), {"uid": user.get("user_id") or user.get("sub") or 0,
        "uname": user.get("username") or user.get("email") or "user",
        "action": action[:1000], "date": str(int(time.time()))})
    return {"id": invoice_id, "approved": flag, "open_exceptions": open_exceptions(flags)}
