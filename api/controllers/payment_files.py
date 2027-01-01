"""Files loaded in the payments module: what a file holds before it is loaded, the
same file refused twice, and the old history of a REP that is being onboarded.

Old history is for viewing only. It never goes into account_ledger, so it changes
no balance and prints on no bill.
"""
import hashlib
from collections import Counter
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.account_ledger import LedgerError
from controllers.payments_waiting import _clean_id, _home, _rows, clean, read_amount, read_date

ZERO = Decimal("0.00")
CHUNK = 500
SHOWN_ROWS = 10


# ---------------------------------------------------------------------------
# The same file twice
# ---------------------------------------------------------------------------

def file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


async def loaded_before(db: AsyncSession, file_type: str, digest: str) -> Optional[str]:
    """Why this file is refused, or None."""
    r = (await db.execute(text(
        "SELECT filename, loaded_by, created_at FROM loaded_files WHERE file_type = :t AND file_hash = :h"),
        {"t": file_type, "h": digest})).mappings().first()
    return r and (f"This file was already loaded on {r['created_at']:%m/%d/%Y} by {r['loaded_by']} "
                  f"({r['filename']}). It can't be loaded again.")


async def mark_loaded(db: AsyncSession, file_type: str, digest: str, filename: str, actor: str) -> int:
    """Claims the file. Does not commit: the claim and the file's rows are saved together."""
    try:
        r = await db.execute(text(
            "INSERT INTO loaded_files (file_type, file_hash, filename, loaded_by) VALUES (:t, :h, :f, :by)"),
            {"t": file_type, "h": digest, "f": (filename or "file")[:255], "by": actor[:100]})
        return r.lastrowid
    except IntegrityError:
        await db.rollback()
        raise LedgerError(await loaded_before(db, file_type, digest) or "This file is being loaded right now.")


async def finish_file(db: AsyncSession, file_id: int, rows: int, total: Decimal) -> None:
    """A file from which nothing was loaded is not kept, so it can be tried again."""
    if rows:
        await db.execute(text("UPDATE loaded_files SET rows_loaded = :n, total_amount = :a WHERE id = :i"),
                         {"n": rows, "a": total, "i": file_id})
    else:
        await db.execute(text("DELETE FROM loaded_files WHERE id = :i"), {"i": file_id})


# ---------------------------------------------------------------------------
# What a file holds, before it is loaded
# ---------------------------------------------------------------------------

def _which(rows: list[int]) -> str:
    more = len(rows) - SHOWN_ROWS
    return ("row " if len(rows) == 1 else "rows ") + ", ".join(map(str, rows[:SHOWN_ROWS])) + (
        f" and {more:,} more" if more > 0 else "")


def _note(notes: list[str], rows: list[int], one: str, many: str) -> None:
    if rows:
        notes.append(f"{len(rows):,} {one if len(rows) == 1 else many}: {_which(rows)}.")


def payment_rows(rows: list[dict]) -> list[tuple[int, dict]]:
    """(row number in the file, row) without the empty lines. An amount that is
    there but can't be read is not an empty line."""
    out = []
    for i, row in enumerate(rows):
        amount = clean(row.get("amount"))
        if (amount and read_amount(amount) != 0) or any(clean(v) for k, v in row.items() if k != "amount"):
            out.append((i + 2, row))
    return out


def check_payments(rows: list[dict]) -> dict:
    kept = payment_rows(rows)
    amounts = [(n, read_amount(r.get("amount"))) for n, r in kept]
    notes: list[str] = []
    _note(notes, [n for n, a in amounts if a is None], "amount is missing or can't be read", "amounts are missing or can't be read")
    _note(notes, [n for n, r in kept if not read_date(r.get("payment_date"))],
          "date is missing or can't be read", "dates are missing or can't be read")
    _note(notes, [n for n, r in kept if not _clean_id(r.get("account_number")) and not _clean_id(r.get("esiid"))],
          "row has no customer ID and no ESI ID", "rows have no customer ID and no ESI ID")
    if notes:
        notes.append("These rows load too, and wait for a person to fix them.")
    return {"rows": len(kept), "total": float(sum((a for _, a in amounts if a is not None), ZERO)), "notes": notes,
            "names": []}


# ---------------------------------------------------------------------------
# Old history of a new REP
# ---------------------------------------------------------------------------

# iSigma's column names. A person can match any other layout on the screen.
HISTORY_COLUMNS = {
    "cust id": "account_number", "customer id": "account_number", "cust name": "customer_name",
    "customer name": "customer_name", "esi id": "esiid", "esiid": "esiid",
    "adj date": "entry_date", "posted on": "posted_on", "adj amount": "entry_amount",
    "reference": "entry_name", "adj comments": "comments", "adjustment approval": "made_by",
    "received by": "old_entered_by", "modified by": "old_modified_by", "modified date": "old_modified_date",
    "payid": "old_id", "plan group": "plan_group", "utility name": "utility_name", "market": "market",
    "operating company name": "operating_company", "trans type": "trans_type", "charge code": "charge_code",
    "charge desc": "charge_desc", "tax code": "tax_code", "tax desc": "tax_desc", "adj qty": "quantity",
}
_MADE_BY = {"1000": "manual", "manual": "manual", "0": "system", "system": "system"}
_LENGTHS = {"old_customer_id": 50, "customer_name": 255, "esi_id": 50, "entry_name": 255, "entered_by": 100,
            "modified_by": 100, "old_id": 100, "plan_group": 100, "utility_name": 100, "market": 50,
            "operating_company": 255, "made_by": 50, "raw_amount": 100, "raw_date": 100,
            "trans_type": 50, "charge_code": 50, "charge_desc": 255, "tax_code": 50, "tax_desc": 255, "quantity": 50}


def history_mapping(columns: list) -> dict:
    out, used = {}, set()
    for c in columns:
        f = HISTORY_COLUMNS.get(" ".join(str(c).lower().replace(".", " ").replace("_", " ").split()), "skip")
        out[c] = "skip" if f in used else f
        used.add(f)
    return out


def _sha(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p if p is not None else "").strip().lower() for p in parts).encode()).hexdigest()


def read_history(rows: list[dict]) -> tuple[list[dict], list[int]]:
    """(entries, numbers of the rows left out). A line with no customer ID and no
    date is a total or a heading, not an entry; blank lines are not counted."""
    entries, left_out, seen = [], [], Counter()
    for i, r in enumerate(rows):
        cust, raw_date, raw_amount = _clean_id(r.get("account_number")), clean(r.get("entry_date")), clean(r.get("entry_amount"))
        if not cust and not raw_date:
            if any(clean(v) for v in r.values()):
                left_out.append(i + 2)
            continue
        amount, on = read_amount(raw_amount), read_date(raw_date)
        made = _clean_id(r.get("made_by"))
        e = {
            "file_row": i + 2, "old_customer_id": cust, "customer_name": clean(r.get("customer_name")),
            "esi_id": _clean_id(r.get("esiid")), "entry_name": clean(r.get("entry_name")),
            "entry_date": on, "posted_date": read_date(r.get("posted_on")), "amount": amount,
            "raw_amount": raw_amount if amount is None else None, "raw_date": None if on else raw_date,
            "comments": clean(r.get("comments")), "made_by": _MADE_BY.get((made or "").lower(), made),
            "entered_by": (clean(r.get("old_entered_by")) or "").strip(" ,") or None,
            "modified_by": clean(r.get("old_modified_by")), "modified_date": read_date(r.get("old_modified_date")),
            "old_id": _clean_id(r.get("old_id")), "plan_group": clean(r.get("plan_group")),
            "utility_name": clean(r.get("utility_name")), "market": clean(r.get("market")),
            "operating_company": clean(r.get("operating_company")),
            **{k: _clean_id(r.get(k)) for k in ("trans_type", "charge_code", "tax_code", "quantity")},
            **{k: clean(r.get(k)) for k in ("charge_desc", "tax_desc")},
        }
        e["content_key"] = _sha(cust, on or raw_date, raw_amount if amount is None else amount, e["entry_name"])
        if e["old_id"]:
            e["row_key"] = _sha("id", e["old_id"])
        else:
            # Without an ID, two equal rows in one file are two entries; the same
            # rows in the next file are the same two.
            k = _sha(e["content_key"], e["esi_id"], e["posted_date"], e["comments"])
            seen[k] += 1
            e["row_key"] = _sha("row", k, seen[k])
        for f, n in _LENGTHS.items():
            e[f] = e[f][:n] if e[f] else None
        entries.append(e)
    return entries, left_out


async def _sort_history(db: AsyncSession, entries: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """(new, loaded before, same old ID but different details)."""
    have: dict[str, str] = {}
    keys = [e["row_key"] for e in entries]
    for i in range(0, len(keys), CHUNK):
        for r in await _rows(db, "SELECT row_key, content_key FROM account_history WHERE row_key IN :k", {"k": keys[i:i + CHUNK]}):
            have[r["row_key"]] = r["content_key"]
    new, before, differ = [], [], []
    for e in entries:
        old = have.get(e["row_key"])
        if old is None:
            have[e["row_key"]] = e["content_key"]
            new.append(e)
        else:
            (before if old == e["content_key"] else differ).append(e)
    return new, before, differ


async def _ours(db: AsyncSession, ids) -> set[str]:
    """Which of these customer IDs have a home here."""
    ids, out = sorted({i for i in ids if i}), set()
    for i in range(0, len(ids), CHUNK):
        out |= {r["customer_id"].lower() for r in await _rows(
            db, "SELECT DISTINCT customer_id FROM enrollment_masterroll WHERE customer_id IN :c", {"c": ids[i:i + CHUNK]})}
    return out


async def _chosen(db: AsyncSession) -> dict[str, dict]:
    """Old customers a person already matched: the choice holds for later files too."""
    return {r["old_customer_id"].lower(): r for r in await _rows(db, """
        SELECT DISTINCT old_customer_id, assigned_customer_id, assigned_by, assigned_at FROM account_history
        WHERE assigned_customer_id IS NOT NULL AND old_customer_id IS NOT NULL""", {})}


async def check_history(db: AsyncSession, rows: list[dict]) -> dict:
    entries, left_out = read_history(rows)
    new, before, differ = await _sort_history(db, entries)
    ours = await _ours(db, (e["old_customer_id"] for e in new)) | set(await _chosen(db))
    away = [e for e in new if (e["old_customer_id"] or "").lower() not in ours]
    names: dict[str, list] = {}
    for e in new:
        n = names.setdefault(e["entry_name"] or "No name given", [0, ZERO])
        n[0] += 1
        n[1] += e["amount"] or ZERO
    notes: list[str] = []
    if before:
        notes.append(f"{len(before):,} {'row was' if len(before) == 1 else 'rows were'} loaded before and will be skipped.")
    _note(notes, [e["file_row"] for e in differ], "row has an old ID already used, with other details, and will not load",
          "rows have an old ID already used, with other details, and will not load")
    _note(notes, left_out, "row has no customer ID and no date (a total or heading) and is left out",
          "rows have no customer ID and no date (totals or headings) and are left out")
    _note(notes, [e["file_row"] for e in new if e["amount"] is None], "amount is missing or can't be read",
          "amounts are missing or can't be read")
    _note(notes, [e["file_row"] for e in new if e["entry_date"] is None], "date is missing or can't be read",
          "dates are missing or can't be read")
    if away:
        people = len({e["old_customer_id"] or e["file_row"] for e in away})
        notes.append(f"{len(away):,} {'row is' if len(away) == 1 else 'rows are'} for {people:,} "
                     f"{'customer' if people == 1 else 'customers'} we don't have. They load, and wait for a person.")
    return {"rows": len(new), "total": float(sum((e["amount"] or ZERO for e in new), ZERO)), "notes": notes,
            "names": [{"name": k, "rows": n, "total": float(t)}
                      for k, (n, t) in sorted(names.items(), key=lambda x: -x[1][0])]}


async def load_history(db: AsyncSession, rows: list[dict], file_id: int) -> dict:
    """Saves the new entries. Does not commit."""
    entries, left_out = read_history(rows)
    new, before, differ = await _sort_history(db, entries)
    chosen = await _chosen(db)
    for e in new:
        c = chosen.get((e["old_customer_id"] or "").lower(), {})
        e.update({k: c.get(k) for k in ("assigned_customer_id", "assigned_by", "assigned_at")})
    if new:
        cols = list(new[0])
        q = text(f"INSERT INTO account_history (file_id, {', '.join(cols)}) VALUES (:file_id, {', '.join(':' + c for c in cols)})")
        try:
            for i in range(0, len(new), CHUNK):
                await db.execute(q, [{**e, "file_id": file_id} for e in new[i:i + CHUNK]])
        except IntegrityError:
            await db.rollback()
            raise LedgerError("Some of these rows were loaded by someone else just now. Check the file again.")
    total = sum((e["amount"] or ZERO for e in new), ZERO)
    await finish_file(db, file_id, len(new), total)
    return {
        "file_type": "HISTORY_SHEET", "status": "COMPLETED_WITH_ERRORS" if differ else "COMPLETED",
        "processed": len(new), "total": float(total), "skipped": len(before), "left_out": len(left_out),
        "errors": [{"row": e["file_row"], "esiid": e["esi_id"] or "",
                    "error": f"Old ID {e['old_id']} is already used by an entry with other details"} for e in differ],
    }


async def customer_history(db: AsyncSession, customer_id: str, limit: int = 200, offset: int = 0) -> dict:
    """The old entries that belong to one customer here, newest first."""
    p = {"c": _clean_id(customer_id) or ""}
    where = "FROM account_history h WHERE COALESCE(h.assigned_customer_id, h.old_customer_id) = :c"
    s = (await db.execute(text(f"SELECT COUNT(*) n, COALESCE(SUM(amount), 0) total, SUM(amount IS NULL) unread {where}"),
                          p)).mappings().one()
    homes = await _rows(db, "SELECT customer_id, esi_id, status, service_start, service_end, company_name, cust_first_name,"
                            " cust_last_name FROM enrollment_masterroll WHERE customer_id = :c ORDER BY id DESC LIMIT 1", {}, **p)
    rows = await _rows(db, f"""
        SELECT h.id, h.old_customer_id, h.assigned_customer_id, h.assigned_by, h.customer_name, h.esi_id, h.entry_name,
               h.entry_date, h.posted_date, h.amount, h.raw_amount, h.raw_date, h.comments, h.made_by, h.entered_by,
               h.modified_by, h.modified_date, h.old_id, h.trans_type, h.charge_code, h.charge_desc, h.tax_code,
               h.tax_desc, h.quantity {where}
        ORDER BY h.entry_date IS NULL, h.entry_date DESC, h.id DESC LIMIT :limit OFFSET :offset""",
                       {}, **p, limit=limit, offset=offset)
    return {"customer": _home(homes[0]) if homes else None, "total_rows": s["n"], "total_amount": float(s["total"]),
            "unread_amounts": int(s["unread"] or 0), "results": rows}


async def history_waiting(db: AsyncSession) -> list[dict]:
    """Old customers with no home here, for a person to match. Rows that came
    without a customer ID can be anyone's, so each stands alone."""
    groups = await _rows(db, """
        SELECT old_customer_id, MIN(id) id, COUNT(*) n, COALESCE(SUM(amount), 0) total, MIN(customer_name) customer_name,
               COUNT(DISTINCT customer_name) names, MIN(entry_date) first_date, MAX(entry_date) last_date
        FROM account_history WHERE assigned_customer_id IS NULL
        GROUP BY old_customer_id, CASE WHEN old_customer_id IS NULL THEN id END ORDER BY n DESC, id""", {})
    ours = await _ours(db, (g["old_customer_id"] for g in groups))
    return [{**g, "total": float(g["total"])} for g in groups if (g["old_customer_id"] or "").lower() not in ours]


async def assign_history(db: AsyncSession, actor: str, *, customer_id: str, old_customer_id: Optional[str] = None,
                         row_id: Optional[int] = None) -> int:
    """A person says whose old entries these are; choosing again replaces it. Returns how many rows."""
    cid, old = _clean_id(customer_id), _clean_id(old_customer_id)
    if not cid or cid.lower() not in await _ours(db, [cid]):
        raise LedgerError(f"Customer ID {cid or ''} not found")
    if old and await _ours(db, [old]):
        raise LedgerError(f"Customer ID {old} is a customer here, so its history already belongs to it")
    if not old and row_id is None:
        raise LedgerError("Say which old customer or which row")
    where = "old_customer_id = :old" if old else "id = :i AND old_customer_id IS NULL"
    r = await db.execute(text(
        f"UPDATE account_history SET assigned_customer_id = :c, assigned_by = :by, assigned_at = :at WHERE {where}"),
        {"c": cid, "by": actor[:100], "at": datetime.now(), **({"old": old} if old else {"i": row_id})})
    if not r.rowcount:
        raise LedgerError("No old history found for that customer")
    await db.commit()
    return r.rowcount


async def loaded_history_files(db: AsyncSession) -> list[dict]:
    rows = await _rows(db, "SELECT id, filename, rows_loaded, total_amount, loaded_by, created_at FROM loaded_files"
                           " WHERE file_type = 'HISTORY_SHEET' ORDER BY id DESC LIMIT 100", {})
    return [{**r, "total_amount": float(r["total_amount"])} for r in rows]
