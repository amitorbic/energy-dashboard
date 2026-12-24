"""What happens to an enrollment after it is sent: ERCOT's answers, switches
away, move-outs, and closing an account after its final bill.

ERCOT's answers reach the REP (not us), in whatever form their provider gives.
This file does not read any file format: a person on the screen, or a program
through the API, gives one plain record per answer (type, ESI ID, date,
reason). Every answer is saved; one that cannot be applied waits for a person
with the reason ('needs_review').

Billing is only read here, never written: contracts of a customer who left
stay 'active', cut to the last day, because the final bill is made from them.
"""
import json
from datetime import date
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_core as core
from controllers.enrollment_core import EnrollmentError, us_date

TYPES = {
    "accept": "Enrollment accepted",
    "reject": "Enrollment rejected",
    "complete": "Service started",
    "enrollment_cancelled": "Enrollment cancelled",
    "switch_away": "Customer switched to another REP",
    "move_out": "Customer moved out",
    "leave_cancelled": "Switch or move-out cancelled",
}


# ── Finding the home an answer is about ───────────────────────────────────────

def _one(homes: list[dict], statuses: tuple, missing: str) -> dict:
    for h in homes:
        if h["status"] in statuses:
            return h
    raise EnrollmentError(missing)


def _need_date(row: dict) -> date:
    if not row["effective_date"]:
        raise EnrollmentError("The effective date is missing")
    return row["effective_date"]


def _why(row: dict) -> str:
    return " ".join(x for x in (row["reason_code"], row["reason"]) if x)


# ── One function per kind of answer. Each returns (home, note, undo) ──────────

async def _accept(db, row, homes, user):
    home = _one(homes, core.OPEN, "No open enrollment on this ESI ID")
    await db.execute(text("UPDATE enrollment_masterroll SET ercot_status = 'accepted', ercot_start_date = :d"
                          " WHERE id = :id"), {"d": row["effective_date"], "id": home["id"]})
    note = "Accepted by ERCOT"
    if row["effective_date"]:
        note += f", service scheduled for {us_date(row['effective_date'])}"
    await core.log(db, user, "ercot_accepted", home, home["status"], home["status"], note=note)
    return home, note, None


async def _reject(db, row, homes, user):
    home = _one(homes, core.OPEN, "No open enrollment on this ESI ID")
    why = _why(row) or "no reason given"
    await core.cancel(db, home["customer_id"], user, f"Rejected by ERCOT: {why}", "rejected")
    await db.execute(text("UPDATE enrollment_masterroll SET ercot_status = 'rejected' WHERE id = :id"),
                     {"id": home["id"]})
    note = f"Rejected: {why}"
    if home.get("confirmation_sid"):
        # Back to Pending Enrollment, to be corrected and sent again.
        await db.execute(text("UPDATE confirmation_log SET enroll_check = 0 WHERE sid = :s"),
                         {"s": home["confirmation_sid"]})
        note += ". The confirmation is back in Pending Enrollment"
    return home, note, None


async def _complete(db, row, homes, user):
    home = _one(homes, core.OPEN, "No open enrollment on this ESI ID")
    day = _need_date(row)
    if day > date.today():
        raise EnrollmentError(f"Service cannot have started on a future day ({us_date(day)})")
    res = await core.activate(db, home["customer_id"], user, day)
    await db.execute(text("UPDATE enrollment_masterroll SET ercot_status = 'completed', ercot_start_date = :d"
                          " WHERE id = :id"), {"d": day, "id": home["id"]})
    return home, res["note"], None


async def _enrollment_cancelled(db, row, homes, user):
    home = _one(homes, core.OPEN, "No open enrollment on this ESI ID")
    note = f"Cancelled by ERCOT{': ' + _why(row) if _why(row) else ''}"
    await core.cancel(db, home["customer_id"], user, note)
    await db.execute(text("UPDATE enrollment_masterroll SET ercot_status = 'cancelled' WHERE id = :id"),
                     {"id": home["id"]})
    return home, note, None


async def _leave(db, row, homes, user):
    """Switch away or move-out: the customer's last day is known. The home
    goes final and their contracts end that day."""
    esi_id, day = row["esi_id"], _need_date(row)
    gone = next((h for h in homes if h["status"] == "going_final"), None)
    contracts = await core.contracts_on(db, esi_id)
    if gone:
        if any(h["status"] == "active" for h in homes):
            raise EnrollmentError(f"Customer {gone['customer_id']} is still going final on this ESI ID, "
                                  "so the present customer cannot leave yet")
        if gone["service_end"] == day:
            return gone, f"Already going final on {us_date(day)}, nothing changed", None
        on = us_date(gone["service_end"]) if gone["service_end"] else "an unknown day"
        raise EnrollmentError(f"Already going final on {on}. If the day changed, record "
                              f"'{TYPES['leave_cancelled']}' first, then this answer again")
    if not any(h["status"] == "active" for h in homes) and not any(c["status"] == "active" for c in contracts):
        raise EnrollmentError("No active customer on this ESI ID")
    home = await core._active_home(db, esi_id, homes, contracts, user)
    mine = [c for c in await core.contracts_on(db, esi_id)
            if c["status"] == "active" and (c["cust_id"] or "") in ("", home["customer_id"])]
    first = home.get("service_start") or min((c["_start"] for c in mine if c["_start"]), default=None)
    if first and day <= first:
        raise EnrollmentError(f"The last day ({us_date(day)}) is not after the first day of service ({us_date(first)})")

    undo = []
    for c in mine:
        if c["_end"] and c["_end"] <= day:
            continue
        never = bool(c["_start"] and c["_start"] >= day)
        new = {"end": c["contract_end_date"] if never else us_date(day), "status": "cancelled" if never else "active"}
        undo.append({"serial": c["serial"], "was_end": c["contract_end_date"], "was_status": c["status"], **new})
        await db.execute(text("UPDATE contract_renewal SET contract_end_date = :d, status = :st WHERE serial = :s"),
                         {"d": new["end"], "st": new["status"], "s": c["serial"]})
        await core.log(db, user, "contract_cancelled" if never else "contract_ended", home, c["status"],
                       new["status"], c["serial"], f"Was {core._span(c)}; service ends {us_date(day)}")
    await db.execute(text("UPDATE enrollment_masterroll SET service_end = :d WHERE id = :id"),
                     {"d": day, "id": home["id"]})
    why = _why(row)
    note = f"{TYPES[row['tran_type']]}, service ends {us_date(day)}{': ' + why if why else ''}"
    await core._set_home(db, user, home, "going_final", row["tran_type"], note)
    return home, note, undo


async def _leave_cancelled(db, row, homes, user):
    """The switch or move-out will not happen: the customer stays, with their
    contracts as they were."""
    home = _one(homes, ("going_final",), "Nobody is going final on this ESI ID")
    if len(homes) > 1:
        raise EnrollmentError("Another customer is already active or being enrolled on this ESI ID")
    r = await db.execute(text(
        "SELECT id, undo_data FROM ercot_responses WHERE masterroll_id = :m AND undo_data IS NOT NULL"
        " ORDER BY id DESC LIMIT 1 FOR UPDATE"), {"m": home["id"]})
    last = r.mappings().first()
    if not last:
        raise EnrollmentError("This customer did not go final because of a switch or move-out recorded here")
    changes = json.loads(last["undo_data"])
    now = {c["serial"]: c for c in (dict(m) for m in (await db.execute(text(
        "SELECT serial, status, contract_end_date FROM contract_renewal WHERE premise_id = :e FOR UPDATE"),
        {"e": row["esi_id"]})).mappings().all())}
    for u in changes:
        c = now.get(u["serial"])
        if not c or c["status"] != u["status"] or c["contract_end_date"] != u["end"]:
            raise EnrollmentError(f"Contract {u['serial']} was changed after the customer started leaving; "
                                  "a person must check it")
    for u in changes:
        await db.execute(text("UPDATE contract_renewal SET contract_end_date = :d, status = :st WHERE serial = :s"),
                         {"d": u["was_end"], "st": u["was_status"], "s": u["serial"]})
        await core.log(db, user, "contract_restored", home, u["status"], u["was_status"], u["serial"],
                       f"End date back to {u['was_end'] or 'blank'}")
    await db.execute(text("UPDATE ercot_responses SET undo_data = NULL WHERE id = :id"), {"id": last["id"]})
    await db.execute(text("UPDATE enrollment_masterroll SET service_end = NULL WHERE id = :id"), {"id": home["id"]})
    note = "The customer stays; contracts are as they were"
    await core._set_home(db, user, home, "active", "leave_cancelled", note)
    return home, note, None


_APPLY = {"accept": _accept, "reject": _reject, "complete": _complete,
          "enrollment_cancelled": _enrollment_cancelled, "switch_away": _leave, "move_out": _leave,
          "leave_cancelled": _leave_cancelled}


# ── Recording and applying ────────────────────────────────────────────────────

async def _apply(db: AsyncSession, row: dict, user: dict) -> dict:
    """Apply a saved answer. If it cannot be applied nothing changes and the
    answer waits for a person."""
    out = {"status": "applied", "masterroll_id": None, "customer_id": None, "undo": None}
    try:
        async with db.begin_nested():
            homes = await core.homes_on(db, row["esi_id"])
            home, note, undo = await _APPLY[row["tran_type"]](db, row, homes, user)
        out.update(note=note, masterroll_id=home["id"], customer_id=home["customer_id"],
                   undo=json.dumps(undo) if undo is not None else None)
    except (EnrollmentError, LookupError) as e:
        out.update(status="needs_review", note=str(e))
    await db.execute(text("""
        UPDATE ercot_responses SET status = :status, result_note = :note, masterroll_id = :m, customer_id = :c,
               undo_data = :undo, handled_by = :by, handled_at = NOW() WHERE id = :id
    """), {"status": out["status"], "note": out["note"][:1000], "m": out["masterroll_id"], "c": out["customer_id"],
           "undo": out["undo"], "by": core.actor(user)[1][:200], "id": row["id"]})
    return {"id": row["id"], "esi_id": row["esi_id"], "tran_type": row["tran_type"],
            "status": out["status"], "note": out["note"], "customer_id": out["customer_id"]}


async def record(db: AsyncSession, r: dict, user: dict, source: str) -> dict:
    """Save one answer and apply it. The same tracking number for the same ESI
    ID and type is taken once. Saves (commits) on its own, so one bad answer in
    a long list never loses the others."""
    esi_id = str(r.get("esi_id") or "").strip()
    raw_day = r.get("effective_date")
    row = {"tran_type": r["tran_type"], "esi_id": esi_id[:50],
           "tracking_no": core._s(r.get("tracking_no")), "effective_date": core.to_date(raw_day),
           "reason_code": (core._s(r.get("reason_code")) or "")[:20] or None,
           "reason": (core._s(r.get("reason")) or "")[:500] or None}
    try:
        try:
            async with db.begin_nested():
                row["id"] = await core._insert(db, "ercot_responses", {
                    **row, "source": source, "status": "needs_review",
                    "recorded_by": core.actor(user)[1][:200]})
        except IntegrityError:
            await db.rollback()
            return {"id": None, "esi_id": esi_id, "tran_type": r["tran_type"], "status": "duplicate",
                    "note": "This answer was already recorded", "customer_id": None}
        if core._s(raw_day) and not row["effective_date"]:
            note = f"'{str(raw_day)[:30]}' is not a date"
            await db.execute(text("UPDATE ercot_responses SET result_note = :n WHERE id = :id"),
                             {"n": note, "id": row["id"]})
            res = {"id": row["id"], "esi_id": esi_id, "tran_type": r["tran_type"], "status": "needs_review",
                   "note": note, "customer_id": None}
        else:
            res = await _apply(db, row, user)
        await db.commit()
        return res
    except BaseException:
        await db.rollback()
        raise


async def _waiting(db: AsyncSession, response_id: int) -> dict:
    r = await db.execute(text("SELECT * FROM ercot_responses WHERE id = :id FOR UPDATE"), {"id": response_id})
    m = r.mappings().first()
    if not m:
        raise LookupError("Answer not found")
    if m["status"] != "needs_review":
        raise EnrollmentError(f"This answer is already {m['status']}")
    return dict(m)


async def retry(db: AsyncSession, response_id: int, user: dict, effective_date: Optional[str] = None) -> dict:
    row = await _waiting(db, response_id)
    if core._s(effective_date):
        row["effective_date"] = core.to_date(effective_date)
        if not row["effective_date"]:
            raise EnrollmentError("The effective date is not a date")
        await db.execute(text("UPDATE ercot_responses SET effective_date = :d WHERE id = :id"),
                         {"d": row["effective_date"], "id": response_id})
    return await _apply(db, row, user)


async def dismiss(db: AsyncSession, response_id: int, user: dict, note: str) -> dict:
    row = await _waiting(db, response_id)
    if not core._s(note):
        raise EnrollmentError("Say why this answer needs no action")
    note = f"{row['result_note'] or ''} | Dismissed: {note.strip()}"[-1000:]
    await db.execute(text("UPDATE ercot_responses SET status = 'dismissed', result_note = :n, handled_by = :by,"
                          " handled_at = NOW() WHERE id = :id"),
                     {"n": note, "by": core.actor(user)[1][:200], "id": response_id})
    return {"id": response_id, "status": "dismissed"}


# ── Closing after the final bill ──────────────────────────────────────────────

async def going_final(db: AsyncSession, today: Optional[date] = None) -> list[dict]:
    """Every customer who is leaving, and whether the account can close. It can
    when the last day has passed, the bill up to that day is posted, and no
    meter data of theirs is still unbilled. Reads only."""
    today = today or date.today()
    r = await db.execute(text(
        "SELECT * FROM enrollment_masterroll WHERE status = 'going_final' ORDER BY service_end, id"))
    out = []
    for h in [dict(m) for m in r.mappings().all()]:
        ids = {"e": h["esi_id"], "c": h["customer_id"]}
        end = h["service_end"]
        if not end:
            # Went final before the last day was kept: their contracts end on it.
            ends = [core.to_date(x[0]) for x in (await db.execute(text(
                "SELECT contract_end_date FROM contract_renewal WHERE premise_id = :e AND cust_id = :c"
                " AND status = 'active'"), ids)).all()]
            end = max((d for d in ends if d), default=None)
        invoice, why = None, ""
        if not end:
            why = "The last day of service is not known"
        elif end > today:
            why = f"Service ends {us_date(end)}"
        else:
            r = await db.execute(text("""
                SELECT i.id, i.invoice_number FROM invoices i
                JOIN billing_periods p ON p.id = i.billing_period_id
                LEFT JOIN edi_867_usage u ON u.id = p.edi_867_id
                WHERE i.esi_id = :e AND i.account_number = :c AND i.status IN ('posted', 'sent', 'paid')
                  AND p.status <> 'cancelled' AND (p.service_end >= :d OR u.purpose = 'ORIGINAL_FINAL')
                ORDER BY p.service_end DESC, i.id DESC LIMIT 1
            """), {**ids, "d": end})
            invoice = r.mappings().first()
            r = await db.execute(text("""
                SELECT COUNT(*) FROM edi_867_usage u
                LEFT JOIN billing_periods p ON p.edi_867_id = u.id AND p.status <> 'cancelled'
                LEFT JOIN invoices i ON i.billing_period_id = p.id AND i.status IN ('posted', 'sent', 'paid')
                WHERE u.esi_id = :e AND u.is_live = 1 AND i.id IS NULL
                  AND u.service_start < :d AND (:s IS NULL OR u.service_end > :s)
            """), {"e": h["esi_id"], "d": end, "s": h["service_start"] or h["contract_start_date"]})
            unbilled = r.scalar()
            if not invoice:
                why = "Waiting for the final bill to be posted"
            elif unbilled:
                why = f"{unbilled} meter reading(s) up to the last day are not billed yet"
        out.append({"id": h["id"], "esi_id": h["esi_id"], "customer_id": h["customer_id"],
                    "company_name": h["company_name"], "service_end": end,
                    "invoice_number": invoice["invoice_number"] if invoice else None,
                    "can_close": not why, "waiting_for": why})
    return out


async def close_finished(db: AsyncSession, user: dict, dry_run: bool = False) -> dict:
    """Close every leaving customer whose final bill is posted."""
    rows = await going_final(db)
    ready = [x for x in rows if x["can_close"]]
    closed = 0
    for x in ([] if dry_run else ready):
        r = await db.execute(text("SELECT * FROM enrollment_masterroll WHERE id = :id FOR UPDATE"), {"id": x["id"]})
        home = dict(r.mappings().first())
        if home["status"] != "going_final":
            continue
        await db.execute(text("UPDATE contract_renewal SET status = 'closed'"
                              " WHERE premise_id = :e AND cust_id = :c AND status = 'active'"),
                         {"e": x["esi_id"], "c": x["customer_id"]})
        await db.execute(text("UPDATE enrollment_masterroll SET closed_at = NOW(), service_end = :d WHERE id = :id"),
                         {"d": x["service_end"], "id": x["id"]})
        await core._set_home(db, user, home, "closed", "closed", f"Final bill {x['invoice_number']} is posted")
        closed += 1
    return {"going_final": len(rows), "ready": len(ready), "closed": closed}
