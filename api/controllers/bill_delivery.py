"""Bill delivery: print (a ZIP of single PDFs), mark mailed, email.

Each posted bill goes out by the bill mode on the customer's home
(enrollment_masterroll.bill_mode): email, print or printemail. Blank = email.
Any other value is refused with the value shown, never guessed.

A bill becomes 'sent' once every part of its mode is done (see migration 086).

Email: the address is the customer email on the bill's contract (the same
record the bill's address comes from). Unless BILL_EMAIL_SEND=live, every
bill email goes to BILL_EMAIL_TEST_TO instead, and nothing is sent when that
is not set.
"""
import asyncio
import io
import os
import zipfile
from datetime import datetime
from html import escape
from typing import Callable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import bill_pdf
from utils import email as email_util
from utils.email_routing import get_tenant_display_name

MODES = ("email", "print", "printemail")
NEEDS = {"email": {"email"}, "print": {"print", "mail"}, "printemail": {"print", "mail", "email"}}


class DeliveryError(Exception):
    pass


def normalize_mode(raw) -> str:
    """'' / None -> email. Case, spaces and joiners (&, +, -, _, /) ignored,
    so 'Print & Email' is printemail. Anything else raises."""
    v = str(raw or "").strip().lower()
    for ch in " &+-_/,":
        v = v.replace(ch, "")
    if v == "":
        return "email"
    if v == "emailprint":
        v = "printemail"
    if v not in MODES:
        raise DeliveryError(f"unknown bill mode '{raw}' on the customer's home")
    return v


async def _home_modes(db: AsyncSession, customer_ids: list[str]) -> dict[str, Optional[str]]:
    """customer_id -> raw bill_mode of its home. A customer ID with no home is left out."""
    ids = sorted({c for c in customer_ids if c})
    if not ids:
        return {}
    has_col = (await db.execute(text(
        "SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
        "AND TABLE_NAME = 'enrollment_masterroll' AND COLUMN_NAME = 'bill_mode'"))).scalar()
    if not has_col:
        raise DeliveryError("the customer's home has no bill mode yet (enrollment_masterroll.bill_mode)")
    marks = ", ".join(f":c{i}" for i in range(len(ids)))
    rows = (await db.execute(text(
        f"SELECT customer_id, bill_mode FROM enrollment_masterroll WHERE customer_id IN ({marks}) ORDER BY id"),
        {f"c{i}": c for i, c in enumerate(ids)})).all()
    return {r[0]: r[1] for r in rows}


_COLS = ("id", "invoice_number", "account_number", "esi_id", "invoice_date", "due_date", "amount_due",
         "status", "bill_mode", "printed_at", "print_batch", "mailed_at", "emailed_at", "emailed_to",
         "delivery_error")


async def _invoices(db: AsyncSession, where: str, params: dict) -> list[dict]:
    rows = (await db.execute(text(f"SELECT {', '.join(_COLS)} FROM invoices WHERE {where} ORDER BY id"), params)).all()
    return [dict(zip(_COLS, r)) for r in rows]


async def _with_modes(db: AsyncSession, invs: list[dict]) -> list[dict]:
    """Adds 'mode' (or 'mode_error') to each bill: the mode it already went out
    by, else its home's mode."""
    need = [i["account_number"] for i in invs if not i["bill_mode"]]
    homes = await _home_modes(db, need) if need else {}
    for i in invs:
        try:
            if i["bill_mode"]:
                i["mode"] = i["bill_mode"]
            elif not i["account_number"] or i["account_number"] not in homes:
                raise DeliveryError("no customer home for this bill's customer ID")
            else:
                i["mode"] = normalize_mode(homes[i["account_number"]])
        except DeliveryError as e:
            i["mode"], i["mode_error"] = None, str(e)
    return invs


def _todo(i: dict) -> list[str]:
    """Parts of the bill's mode not done yet."""
    if not i.get("mode"):
        return []
    done = {"print": i["printed_at"], "mail": i["mailed_at"], "email": i["emailed_at"]}
    return [p for p in ("print", "mail", "email") if p in NEEDS[i["mode"]] and not done[p]]


async def queue(db: AsyncSession, step: Optional[str] = None) -> list[dict]:
    """Posted bills still to go out. step: print / mail / email (None = all)."""
    invs = await _with_modes(db, await _invoices(db, "status = 'posted'", {}))
    out = []
    for i in invs:
        todo = _todo(i)
        if i.get("mode_error") or (todo and (step is None or step in todo)):
            i["todo"] = todo
            out.append(i)
    return out


async def _finish(db: AsyncSession, inv_id: int) -> bool:
    i = (await _with_modes(db, await _invoices(db, "id = :i", {"i": inv_id})))[0]
    if i.get("mode") and not _todo(i):
        await db.execute(text("UPDATE invoices SET status = 'sent', sent_at = UTC_TIMESTAMP() "
                              "WHERE id = :i AND status = 'posted'"), {"i": inv_id})
        return True
    return False


async def _one(db: AsyncSession, inv_id: int, step: str) -> dict:
    found = await _invoices(db, "id = :i", {"i": inv_id})
    if not found:
        raise DeliveryError("bill not found")
    i = (await _with_modes(db, found))[0]
    if i["status"] != "posted":
        raise DeliveryError(f"bill is '{i['status']}', only posted bills go out")
    if i.get("mode_error"):
        raise DeliveryError(i["mode_error"])
    if step not in NEEDS[i["mode"]]:
        raise DeliveryError(f"bill mode is {i['mode']}: no {step}")
    if step == "mail" and not i["printed_at"]:
        raise DeliveryError("not printed yet")
    done = {"print": i["printed_at"], "mail": i["mailed_at"], "email": i["emailed_at"]}[step]
    if done:
        extra = f" (batch {i['print_batch']})" if step == "print" else ""
        raise DeliveryError(f"already {'printed' if step == 'print' else step + 'ed'} on {done:%Y-%m-%d}{extra}")
    return i


async def _note_error(db: AsyncSession, inv_id: int, msg: str) -> None:
    await db.execute(text("UPDATE invoices SET delivery_error = :m WHERE id = :i"), {"m": msg[:500], "i": inv_id})


def _summary(results: list[dict]) -> dict:
    return {"results": results,
            "succeeded": sum(1 for r in results if r["success"]),
            "skipped": sum(1 for r in results if not r["success"])}


async def print_batch(db: AsyncSession, invoice_ids: list[int]) -> tuple[str, Optional[bytes], dict]:
    """ZIP of one PDF per bill. Each bill put in it is marked printed with the
    batch name. Bills that can't be printed are skipped with a reason; no ZIP
    when none could. The caller commits."""
    batch = "PRINT-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    buf, results, names = io.BytesIO(), [], set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for inv_id in invoice_ids:
            try:
                i = await _one(db, inv_id, "print")
                name, pdf = await bill_pdf.bill_pdf(db, inv_id)
            except (DeliveryError, bill_pdf.BillPdfError) as e:
                await _note_error(db, inv_id, str(e))
                results.append({"id": inv_id, "success": False, "reason": str(e)})
                continue
            if name in names:
                name = name[:-4] + f"_{inv_id}.pdf"
            names.add(name)
            z.writestr(name, pdf)
            await db.execute(text(
                "UPDATE invoices SET printed_at = UTC_TIMESTAMP(), print_batch = :b, bill_mode = :m, delivery_error = NULL "
                "WHERE id = :i"), {"b": batch, "m": i["mode"], "i": inv_id})
            results.append({"id": inv_id, "success": True, "file": name})
    summary = _summary(results)
    summary["batch"] = batch
    return batch + ".zip", (buf.getvalue() if summary["succeeded"] else None), summary


async def mark_mailed(db: AsyncSession, invoice_ids: list[int]) -> dict:
    """Mark printed bills as mailed. The caller commits."""
    results = []
    for inv_id in invoice_ids:
        try:
            await _one(db, inv_id, "mail")
        except DeliveryError as e:
            results.append({"id": inv_id, "success": False, "reason": str(e)})
            continue
        await db.execute(text("UPDATE invoices SET mailed_at = UTC_TIMESTAMP(), delivery_error = NULL WHERE id = :i"),
                         {"i": inv_id})
        results.append({"id": inv_id, "success": True, "sent": await _finish(db, inv_id)})
    return _summary(results)


async def batch_ids(db: AsyncSession, batch: str) -> list[int]:
    return [r[0] for r in (await db.execute(text("SELECT id FROM invoices WHERE print_batch = :b ORDER BY id"),
                                            {"b": batch})).all()]


def email_target(customer_email: Optional[str]) -> str:
    """Where a bill email really goes. Raises when it can't go anywhere."""
    if not (customer_email or "").strip():
        raise DeliveryError("no customer email on the contract")
    if os.getenv("BILL_EMAIL_SEND", "").strip().lower() == "live":
        return customer_email.strip()
    test_to = os.getenv("BILL_EMAIL_TEST_TO", "").strip()
    if not test_to:
        raise DeliveryError("bill email is in test mode and BILL_EMAIL_TEST_TO is not set")
    return test_to


def _email_html(inv: dict, brand: str) -> str:
    due = inv["due_date"].strftime("%m/%d/%Y") if inv.get("due_date") else ""
    amount = f"${float(inv['amount_due'] or 0):,.2f}"
    return (f"<p>Your {escape(brand)} bill {escape(str(inv['invoice_number']))} is attached.</p>"
            f"<p>Amount due: {amount}" + (f", due {due}" if due else "") + ".</p>"
            f"<p>Customer ID: {escape(str(inv['account_number'] or ''))}</p>")


# Replaced in tests; same arguments as utils.email.send_email.
send: Callable = email_util.send_email


async def email_bills(db: AsyncSession, invoice_ids: list[int]) -> dict:
    """Email each bill with its PDF attached. Committed after each email, so
    a failure later never leaves a sent email unrecorded."""
    brand = get_tenant_display_name()
    loop = asyncio.get_running_loop()
    results = []
    for inv_id in invoice_ids:
        try:
            i = await _one(db, inv_id, "email")
            data = await bill_pdf.bill_data(db, inv_id)
            to = email_target((data.get("contract") or {}).get("cust_email"))
            name = bill_pdf.bill_file_name(i["account_number"], i["invoice_number"], i["invoice_date"])
            pdf = bill_pdf.render_bill(data)
        except (DeliveryError, bill_pdf.BillPdfError) as e:
            await _note_error(db, inv_id, str(e))
            await db.commit()
            results.append({"id": inv_id, "success": False, "reason": str(e)})
            continue
        subject = f"Your {brand} bill {i['invoice_number']}"
        try:
            await loop.run_in_executor(None, lambda: send(to, subject, _email_html(i, brand), "billing", pdf, name))
        except Exception as e:  # SMTP refused, network down, ...
            msg = f"email not sent: {type(e).__name__}"
            await _note_error(db, inv_id, msg)
            await db.commit()
            results.append({"id": inv_id, "success": False, "reason": msg})
            continue
        await db.execute(text(
            "UPDATE invoices SET emailed_at = UTC_TIMESTAMP(), emailed_to = :t, bill_mode = :m, delivery_error = NULL "
            "WHERE id = :i"), {"t": to, "m": i["mode"], "i": inv_id})
        sent = await _finish(db, inv_id)
        await db.commit()
        results.append({"id": inv_id, "success": True, "sent": sent})
    return _summary(results)
