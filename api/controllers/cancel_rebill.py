"""Cancel / rebill bucket.

There are two kinds of cancel/rebill:

  1. The REP's own wrong bill: reverted and billed again before posting
     (everyday), or unposted and reverted (rare). That is the existing
     revert / unpost in routers/admin_billing.py, not this file.

  2. The utility (TDSP) cancels or replaces usage (867) or charges (810) it
     already sent. That is this file. Whenever it arrives -- before the bill
     is posted or months after -- it never changes a bill on its own. It is
     stored and lands in its own bucket (cancel_rebill_queue), apart from the
     normal bills, and the period it points at gets the flag
     'cancel_rebill_pending' so the exception check sees it. A person then
     decides, one at a time or many at once:

       rebill         bill with the corrected usage / charges. Only while
                      the bill for that period is not posted; a draft bill
                      is deleted, as revert does.
       to_adjustment  keep the bill as it was; the difference is applied as
                      an adjustment (adjustment module, later).
       dismissed      nothing to do; a note is required.

Nothing already stored is deleted except a draft invoice on rebill.
"""
import json
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import account_ledger as ledger

FLAG = "cancel_rebill_pending"
ACTIONS = ("rebill", "to_adjustment", "dismiss")


class RebillError(Exception):
    pass


def classify_purpose(purpose: Optional[str], original_tracking: Optional[str] = None) -> str:
    """One document -> 'original' | 'cancel' | 'replace' | 'unknown'.

    The main sign (per the user, 2026-12-22): a cancel/rebill carries an
    Original_Tracking_Number (field 15); a normal document leaves it blank.
    Document_Purpose (field 3) may or may not say cancel/rebill, so it only
    decides which kind:
      - says CANCEL...                     -> cancel
      - says REPLACE... / REBILL...        -> replace
      - Original_Tracking_Number filled,
        purpose ORIGINAL... or blank       -> replace (it carries new figures
                                              for what it points at)
      - no Original_Tracking_Number,
        purpose ORIGINAL..., or blank      -> original (ORIGINAL_FINAL = final bill)
      - anything else                      -> unknown
    Everything but 'original' goes to the cancel/rebill bucket.
    """
    p = (purpose or "").strip().upper()
    if p.startswith("CANCEL"):
        return "cancel"
    if p.startswith("REPLACE") or p.startswith("REBILL"):
        return "replace"
    if p == "" or p.startswith("ORIGINAL"):
        return "replace" if (original_tracking or "").strip() else "original"
    return "unknown"


async def _one(db: AsyncSession, sql: str, params: dict) -> Optional[dict]:
    r = await db.execute(text(sql), params)
    row = r.mappings().fetchone()
    return dict(row) if row else None


async def last_cancelled_period(db: AsyncSession, esi_id: str, svc_start, svc_end) -> Optional[int]:
    row = await _one(db, """
        SELECT id FROM billing_periods
        WHERE esi_id = :e AND service_start = :s AND service_end = :n
          AND status = 'cancelled'
        ORDER BY id DESC LIMIT 1
    """, {"e": esi_id, "s": svc_start, "n": svc_end})
    return row["id"] if row else None


async def live_usage(db: AsyncSession, esi_id: str, svc_start, svc_end,
                     tracking: Optional[str] = None) -> Optional[dict]:
    """The 867 usage for this ESI + service dates that is still in force.
    With tracking (a cancel's Original_Tracking_Number), that document is
    tried first."""
    cols = "id, billing_period_id, status, usage_kwh"
    if tracking:
        row = await _one(db, f"""
            SELECT {cols} FROM edi_867_usage
            WHERE esi_id = :e AND document_tracking_number = :t
              AND status IN ('unmatched', 'matched', 'no_contract')
        """, {"e": esi_id, "t": tracking})
        if row:
            return row
    return await _one(db, f"""
        SELECT {cols} FROM edi_867_usage
        WHERE esi_id = :e AND service_start = :s AND service_end = :n
          AND status IN ('unmatched', 'matched', 'no_contract')
        ORDER BY id DESC LIMIT 1
    """, {"e": esi_id, "s": svc_start, "n": svc_end})


async def _live_period_id(db: AsyncSession, esi_id: str, svc_start, svc_end) -> Optional[int]:
    row = await _one(db, """
        SELECT id FROM billing_periods
        WHERE esi_id = :e AND service_start = :s AND service_end = :n
          AND status <> 'cancelled'
        ORDER BY id DESC LIMIT 1
    """, {"e": esi_id, "s": svc_start, "n": svc_end})
    return row["id"] if row else None


async def _target_810_lines(db: AsyncSession, q: dict, first_line: dict) -> list:
    """Charge lines in force that a cancel/replace document points at, same
    ESI: the document named by Original_Tracking_Number; else lines with its
    Original_Document_ID; else the same service dates."""
    p = {"e": q["esi_id"], "s": q["service_start"], "n": q["service_end"],
         "mt": q["document_tracking_number"] or "",
         "t": q["original_tracking_number"], "o": first_line.get("original_document_id")}
    if p["t"]:
        where = "document_tracking_number = :t"
    elif p["o"]:
        where = "original_document_id = :o AND document_tracking_number <> :mt"
    else:
        where = "service_start = :s AND service_end = :n AND document_tracking_number <> :mt"
    r = await db.execute(text(f"""
        SELECT id, billing_period_id, charge_amount FROM edi_810_line_items
        WHERE esi_id = :e AND {where}
          AND status IN ('unmapped', 'mapped', 'excluded')
    """), p)
    return [tuple(x) for x in r.fetchall()]


# ── flag on the period ────────────────────────────────────────────────────────

async def _set_flag(db: AsyncSession, bp_id: Optional[int], on: bool) -> None:
    """Add the flag, or take it off once no open bucket item points at the period."""
    if not bp_id:
        return
    row = await _one(db, "SELECT flags FROM billing_periods WHERE id = :id", {"id": bp_id})
    if row is None:
        return
    flags = json.loads(row["flags"]) if row["flags"] else []
    if on:
        if FLAG in flags:
            return
        flags.append(FLAG)
    else:
        if FLAG not in flags:
            return
        still = await _one(db, """
            SELECT COUNT(*) AS n FROM cancel_rebill_queue
            WHERE target_billing_period_id = :bp AND status = 'open'
        """, {"bp": bp_id})
        if still["n"]:
            return
        flags.remove(FLAG)
    await db.execute(text("UPDATE billing_periods SET flags = :f WHERE id = :id"),
                     {"f": json.dumps(flags) if flags else None, "id": bp_id})


# ── arriving: into the bucket ─────────────────────────────────────────────────

async def _insert_queue(db: AsyncSession, row: dict) -> int:
    cols = ", ".join(row)
    vals = ", ".join(f":{k}" for k in row)
    r = await db.execute(text(f"INSERT INTO cancel_rebill_queue ({cols}) VALUES ({vals})"), row)
    return r.lastrowid


async def queue_867(db: AsyncSession, usage_id: int, rec: dict, kind: str,
                    edi_file_id: Optional[int]) -> dict:
    """An 867 cancel / replace / unrecognised document, already stored as
    edi_867_usage row usage_id with status 'held'. Put it in the bucket."""
    target = await live_usage(db, rec["esi_id"], rec["service_start"], rec["service_end"],
                              rec.get("original_tracking_number"))
    bp_id = target["billing_period_id"] if target else None
    qid = await _insert_queue(db, {
        "edi_type": "867", "kind": kind, "purpose": (rec.get("purpose") or "")[:20] or None,
        "edi_file_id": edi_file_id, "esi_id": rec["esi_id"],
        "service_start": rec["service_start"], "service_end": rec["service_end"],
        "document_tracking_number": rec.get("document_tracking_number"),
        "original_tracking_number": rec.get("original_tracking_number"),
        "edi_867_id": usage_id,
        "target_867_id": target["id"] if target else None,
        "target_billing_period_id": bp_id,
        "kwh_before": target["usage_kwh"] if target else None,
        "kwh_after": rec.get("usage_kwh") if kind == "replace" else None,
    })
    await _set_flag(db, bp_id, True)
    return {"queue_id": qid, "target_billing_period_id": bp_id,
            "found_original": bool(target)}


async def queue_810(db: AsyncSession, lines: list, edi_file_id: Optional[int]) -> dict:
    """One 810 cancel / replace / unrecognised document (all its lines,
    already stored with status 'held'). Put it in the bucket."""
    first = lines[0]
    q = {"esi_id": first["esi_id"], "service_start": first["service_start"],
         "service_end": first["service_end"],
         "document_tracking_number": first.get("document_tracking_number"),
         "original_tracking_number": first.get("original_tracking_number")}
    targets = await _target_810_lines(db, q, first)
    bp_id = next((t[1] for t in targets if t[1] is not None), None)
    if bp_id is None:
        bp_id = await _live_period_id(db, q["esi_id"], q["service_start"], q["service_end"])
    amount = sum((Decimal(str(x["charge_amount"])) for x in lines
                  if x.get("charge_amount") is not None), Decimal("0"))
    old_amount = sum((Decimal(str(t[2])) for t in targets), Decimal("0")) if targets else None
    qid = await _insert_queue(db, {
        "edi_type": "810", "kind": first["kind"],
        "purpose": (first.get("purpose") or "")[:20] or None,
        "edi_file_id": edi_file_id, **q,
        "line_count": len(lines), "document_amount": amount, "old_charge_amount": old_amount,
        "target_810_count": len(targets), "target_billing_period_id": bp_id,
    })
    await _set_flag(db, bp_id, True)
    return {"queue_id": qid, "target_billing_period_id": bp_id,
            "target_lines": len(targets)}


# ── deciding ──────────────────────────────────────────────────────────────────

async def _open_item(db: AsyncSession, qid: int) -> dict:
    q = await _one(db, "SELECT * FROM cancel_rebill_queue WHERE id = :id FOR UPDATE", {"id": qid})
    if not q:
        raise RebillError(f"Cancel/rebill {qid} not found")
    if q["status"] != "open":
        raise RebillError(f"Cancel/rebill {qid} is already {q['status']}")
    return q


async def _close(db: AsyncSession, q: dict, status: str, by: str, note: Optional[str],
                 new_bp: Optional[int] = None) -> None:
    await db.execute(text("""
        UPDATE cancel_rebill_queue SET status = :st, decided_by = :by, decided_at = :at,
               note = :note, new_billing_period_id = :nb
        WHERE id = :id
    """), {"st": status, "by": by, "at": datetime.now(),
           "note": note[:255] if note else None, "nb": new_bp, "id": q["id"]})
    await _set_flag(db, q["target_billing_period_id"], False)


async def _clear_draft_invoice(db: AsyncSession, bp_id: Optional[int]) -> Optional[str]:
    """A rebill is only allowed while the period's bill is a draft (or there
    is none). The draft is deleted, as revert does."""
    if not bp_id:
        return None
    inv = await _one(db, "SELECT id, invoice_number, status FROM invoices WHERE billing_period_id = :bp",
                     {"bp": bp_id})
    if not inv:
        return None
    if inv["status"] != "draft":
        raise RebillError(
            f"Bill {inv['invoice_number']} is already {inv['status']}: send this one to "
            f"adjustments, or unpost and revert the bill first")
    await db.execute(text("DELETE FROM invoices WHERE id = :id"), {"id": inv["id"]})
    return inv["invoice_number"]


async def _rebill_867(db: AsyncSession, q: dict, by: str) -> dict:
    from controllers.billing_engine import build_period_from_usage
    bp = None
    if q["target_billing_period_id"]:
        bp = await _one(db, "SELECT id, status FROM billing_periods WHERE id = :id",
                        {"id": q["target_billing_period_id"]})
        if bp and bp["status"] == "cancelled":
            bp = None
    deleted = await _clear_draft_invoice(db, bp["id"] if bp else None)
    if q["target_867_id"]:
        await db.execute(text("""
            UPDATE edi_867_usage SET status = 'cancelled', cancelled_by_id = :c
            WHERE id = :u AND status IN ('unmatched', 'matched', 'no_contract')
        """), {"c": q["edi_867_id"], "u": q["target_867_id"]})
    if bp:
        await db.execute(text("""
            UPDATE billing_periods SET status = 'cancelled', cancelled_at = :at,
                   cancelled_by = :by, cancel_reason = :why
            WHERE id = :id
        """), {"at": datetime.now(), "by": by,
               "why": f"Cancel/rebill {q['id']} (867 {q['kind']})", "id": bp["id"]})
        # Free the 810 lines still good, so the new period picks them up.
        await db.execute(text("""
            UPDATE edi_810_line_items SET billing_period_id = NULL
            WHERE billing_period_id = :bp AND status = 'mapped'
        """), {"bp": bp["id"]})
    new_bp = None
    if q["kind"] == "cancel":
        await db.execute(text("UPDATE edi_867_usage SET status = 'cancel' WHERE id = :id"),
                         {"id": q["edi_867_id"]})
    else:
        # Another document already holds these dates live (a second replace for
        # the same original, or a new original sent after a cancel). The
        # database key (migration 084) would refuse it anyway; say why instead.
        if (await live_usage(db, q["esi_id"], q["service_start"], q["service_end"])
                or await _live_period_id(db, q["esi_id"], q["service_start"], q["service_end"])):
            raise RebillError(
                f"Cancel/rebill {q['id']}: these service dates already have live usage or a "
                f"live billing period; send this one to adjustments or dismiss it")
        await db.execute(text("UPDATE edi_867_usage SET status = 'unmatched' WHERE id = :id"),
                         {"id": q["edi_867_id"]})
        res = await build_period_from_usage(db, q["edi_867_id"],
                                            replaces_bp_id=bp["id"] if bp else None)
        new_bp = res.get("billing_period_id")
    return {"cancelled_billing_period_id": bp["id"] if bp else None,
            "draft_invoice_deleted": deleted, "new_billing_period_id": new_bp}


async def _rebill_810(db: AsyncSession, q: dict, by: str) -> dict:
    from controllers.billing_engine import _get_charge_mapping, recompute_billing_period
    r = await db.execute(text("""
        SELECT id, charge_code, tdsp_duns, original_document_id FROM edi_810_line_items
        WHERE esi_id = :e AND document_tracking_number <=> :t AND status = 'held'
    """), {"e": q["esi_id"], "t": q["document_tracking_number"]})
    doc = [dict(m) for m in r.mappings().fetchall()]
    if not doc:
        raise RebillError(f"Cancel/rebill {q['id']}: its charge lines were not found")
    targets = await _target_810_lines(db, q, doc[0])
    bp_id = q["target_billing_period_id"]
    if bp_id:
        bp = await _one(db, "SELECT status FROM billing_periods WHERE id = :id", {"id": bp_id})
        if not bp or bp["status"] == "cancelled":
            bp_id = await _live_period_id(db, q["esi_id"], q["service_start"], q["service_end"])
    deleted = await _clear_draft_invoice(db, bp_id)

    if targets:
        await db.execute(
            text("UPDATE edi_810_line_items SET status = 'cancelled', cancelled_by_id = :c "
                 "WHERE id IN :ids").bindparams(ledger._expanding("ids")),
            {"c": doc[0]["id"], "ids": [t[0] for t in targets]})
    if q["kind"] == "cancel":
        await db.execute(
            text("UPDATE edi_810_line_items SET status = 'cancel' WHERE id IN :ids")
            .bindparams(ledger._expanding("ids")), {"ids": [d["id"] for d in doc]})
    else:
        for d in doc:   # map the replacement lines as a normal upload would
            m = await _get_charge_mapping(db, d["charge_code"], d["tdsp_duns"])
            if not m or m[2] is None:
                st, mid, bp = "unmapped", (m[0] if m else None), None
            elif m[1] == "excluded":
                st, mid, bp = "excluded", m[0], bp_id
            else:
                st, mid, bp = "mapped", m[0], bp_id
            await db.execute(text("""
                UPDATE edi_810_line_items SET status = :st, mapping_id = :m, billing_period_id = :bp
                WHERE id = :id
            """), {"st": st, "m": mid, "bp": bp, "id": d["id"]})

    if bp_id:
        # Same as revert: charges rebuilt from the lines now in force.
        await db.execute(text("DELETE FROM billing_period_charges WHERE billing_period_id = :id"),
                         {"id": bp_id})
        await db.execute(text("UPDATE billing_periods SET status = 'draft' WHERE id = :id"),
                         {"id": bp_id})
        await recompute_billing_period(db, bp_id)
    return {"billing_period_id": bp_id, "draft_invoice_deleted": deleted,
            "lines_cancelled": len(targets)}


async def decide(db: AsyncSession, qid: int, action: str, by: str,
                 note: Optional[str] = None) -> dict:
    """One decision on one bucket item. Raises RebillError when it can't."""
    if action not in ACTIONS:
        raise RebillError(f"action must be one of {list(ACTIONS)}")
    q = await _open_item(db, qid)
    if action == "dismiss":
        if not (note or "").strip():
            raise RebillError("A note is required to dismiss")
        await _close(db, q, "dismissed", by, note)
        return {"id": qid, "status": "dismissed"}
    if action == "to_adjustment":
        await _close(db, q, "to_adjustment", by, note)
        return {"id": qid, "status": "to_adjustment"}
    if q["kind"] == "unknown":
        raise RebillError(f"Cancel/rebill {qid}: purpose '{q['purpose']}' is not recognised; "
                          "send it to adjustments or dismiss it")
    res = await (_rebill_867 if q["edi_type"] == "867" else _rebill_810)(db, q, by)
    await _close(db, q, "rebilled", by, note, res.get("new_billing_period_id"))
    return {"id": qid, "status": "rebilled", **res}


async def decide_many(db: AsyncSession, ids: list, action: str, by: str,
                      note: Optional[str] = None) -> dict:
    """Mass decision. One item failing does not stop the rest; each item is
    its own savepoint, so a failed one leaves nothing half done."""
    results = []
    for qid in ids:
        sp = await db.begin_nested()
        try:
            results.append({"success": True, **await decide(db, int(qid), action, by, note)})
            await sp.commit()
        except (RebillError, ledger.LedgerError) as e:
            await sp.rollback()
            results.append({"id": qid, "success": False, "reason": str(e)})
    ok = sum(1 for r in results if r["success"])
    return {"results": results, "succeeded": ok, "skipped": len(results) - ok}



AUTO_BY = "system (automatic)"
_FULL_SET = (("867", "replace"), ("867", "cancel"), ("810", "replace"), ("810", "cancel"))


async def auto_replace(db: AsyncSession, bp_ids) -> list:
    """Unbilled periods replace on their own (user, 2026-12-22): when a
    period has no bill at all and its full cancel/rebill set is in the
    bucket -- the cancel AND the rebill, for the 867 AND the 810, exactly one
    of each -- they are rebilled without a person. Anything less, anything
    extra or unrecognised, or a period with a bill (draft included) stays in
    the bucket. Each period is its own savepoint: if one fails, its items
    stay open and the reason is returned."""
    out = []
    for bp in sorted({b for b in bp_ids if b}):
        if await _one(db, "SELECT id FROM invoices WHERE billing_period_id = :bp", {"bp": bp}):
            continue
        r = await db.execute(text("""
            SELECT id, edi_type, kind FROM cancel_rebill_queue
            WHERE target_billing_period_id = :bp AND status = 'open'
        """), {"bp": bp})
        items = [dict(m) for m in r.mappings().fetchall()]
        keys = [(i["edi_type"], i["kind"]) for i in items]
        if sorted(keys) != sorted(_FULL_SET):
            continue
        order = sorted(items, key=lambda i: _FULL_SET.index((i["edi_type"], i["kind"])))
        sp = await db.begin_nested()
        try:
            for i in order:
                await decide(db, i["id"], "rebill", AUTO_BY,
                             "Automatic: cancel and rebill for 867 and 810 all arrived "
                             "before the period was billed")
            await sp.commit()
            out.append({"billing_period_id": bp, "replaced": True,
                        "queue_ids": [i["id"] for i in order]})
        except (RebillError, ledger.LedgerError) as e:
            await sp.rollback()
            out.append({"billing_period_id": bp, "replaced": False, "reason": str(e)})
    return out

async def list_queue(db: AsyncSession, status: Optional[str] = "open", limit: int = 500,
                     billed: Optional[bool] = None) -> list:
    """The bucket, newest first, with the bill it points at as it stands now.
    'billed' = that period has a posted / sent / paid bill (goes to
    adjustments); otherwise 'unbilled' (no bill, or a draft).
    adjustment_amount (810 only) = new charges - old charges; a cancel has
    no new charges, so it is -old. Empty for 867 items (kWh only) and when
    the original charges were not found."""
    cond, p = [], {"lim": limit}
    if status:
        cond.append("q.status = :st"); p["st"] = status
    if billed is True:
        cond.append("i.status IN ('posted', 'sent', 'paid')")
    elif billed is False:
        cond.append("(i.status IS NULL OR i.status NOT IN ('posted', 'sent', 'paid'))")
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    r = await db.execute(text(f"""
        SELECT q.*, bp.status AS period_status,
               i.id AS invoice_id, i.invoice_number, i.status AS invoice_status,
               i.total_amount AS invoice_total,
               CASE WHEN q.edi_type <> '810' OR q.old_charge_amount IS NULL THEN NULL
                    WHEN q.kind = 'cancel' THEN -q.old_charge_amount
                    WHEN q.kind = 'replace' THEN q.document_amount - q.old_charge_amount
                    END AS adjustment_amount,
               CASE WHEN i.status IN ('posted', 'sent', 'paid') THEN 'billed'
                    ELSE 'unbilled' END AS bucket
        FROM cancel_rebill_queue q
        LEFT JOIN billing_periods bp ON bp.id = q.target_billing_period_id
        LEFT JOIN invoices i ON i.billing_period_id = q.target_billing_period_id
        {where}
        ORDER BY q.created_at DESC, q.id DESC LIMIT :lim
    """), p)
    return [dict(m) for m in r.mappings().fetchall()]
