"""Master and sub accounts, set up by a person from a filled MassRoll sheet.

The sheet's rows are matched to enrolled meters by Premise_ID. Cust_Type says
Master or Sub; a sub names its master in Master_Id (or billto_cust_id). The
check saves nothing. Saving marks the masters, and links each sub's enrollment
and its active and pending contracts to its master. A row that is blank or
StandAlone changes nothing, and due days are never changed.
"""
import io
from typing import Optional

import openpyxl
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_core as core
from controllers.enrollment_core import EnrollmentError

MAX_LISTED = 200
_TYPES = {"": None, "standalone": None, "master": "Master", "sub": "Sub"}
_NEEDED = ("premise_id", "cust_type")
_LIVE = "('active', 'pending')"


def _cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip() if v is not None else ""


def read_sheet(data: bytes) -> list[dict]:
    """The rows that have a Premise_ID. The header is on line 1 or 2."""
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise EnrollmentError("This file cannot be read. Upload the MassRoll as an .xlsx file")
    try:
        for ws in wb.worksheets:
            lines = ws.iter_rows(values_only=True)
            for line_no in (1, 2):
                heads = [_cell(h).lower() for h in next(lines, ())]
                if all(n in heads for n in _NEEDED):
                    break
            else:
                continue
            at = {n: heads.index(n) for n in (*_NEEDED, "master_id", "billto_cust_id") if n in heads}
            out = []
            for i, line in enumerate(lines, start=line_no + 1):
                def get(name):
                    return line[at[name]] if name in at and at[name] < len(line) else None
                if _cell(get("premise_id")):
                    out.append({"line": i, "esi_id": _cell(get("premise_id")),
                                # Excel keeps 15 digits of a number; an ESI ID has 17 or more
                                "digits_lost": not isinstance(get("premise_id"), str),
                                "type": _cell(get("cust_type")), "master_id": _cell(get("master_id")),
                                "bill_to": _cell(get("billto_cust_id"))})
            return out
    finally:
        wb.close()
    raise EnrollmentError("No Premise_ID and Cust_Type columns found on the first two lines of the sheet")


async def _rows(db: AsyncSession, sql: str, ids) -> list[dict]:
    ids, out = sorted(ids), []
    q = text(sql).bindparams(bindparam("ids", expanding=True))
    for i in range(0, len(ids), 1000):
        out += [dict(m) for m in (await db.execute(q, {"ids": ids[i:i + 1000]})).mappings().all()]
    return out


async def plan(db: AsyncSession, data: bytes) -> dict:
    """What the sheet would change, and the rows a person has to fix."""
    sheet = read_sheet(data)
    problems, wanted, seen, untouched = [], {}, {}, 0

    def bad(row, reason):
        problems.append({"line": row["line"], "esi_id": row["esi_id"], "reason": reason})

    for r in sheet:
        kind = r["type"].replace(" ", "").replace("-", "").lower()
        if kind not in _TYPES:
            bad(r, f"Unknown Cust_Type '{r['type'][:30]}'")
            continue
        if _TYPES[kind] is None:
            if r["master_id"]:
                bad(r, "Has a Master_Id, but Cust_Type is not Sub")
            else:
                untouched += 1
            continue
        if r["digits_lost"]:
            bad(r, "Premise_ID is saved as a number, so its last digits are lost. Save the column as text")
            continue
        r["kind"], r["master"] = _TYPES[kind], None
        if r["kind"] == "Sub":
            if r["master_id"] and r["bill_to"] and r["master_id"] != r["bill_to"]:
                bad(r, "Master_Id and billto_cust_id are different")
                continue
            r["master"] = r["master_id"] or r["bill_to"]
            if not r["master"]:
                bad(r, "Marked Sub, but no master account is given")
                continue
        other = seen.setdefault(r["esi_id"], r)
        if other is not r:
            if (other["kind"], other["master"]) != (r["kind"], r["master"]):
                bad(r, f"Line {other['line']} says something else for this ESI ID")
                wanted.pop(r["esi_id"], None)
            continue
        wanted[r["esi_id"]] = r

    homes = {h["esi_id"]: h for h in await _rows(db, """
        SELECT id, esi_id, customer_id, status, batch_no, confirmation_sid, cust_type, master_customer_id
        FROM enrollment_masterroll
        WHERE status IN ('pending', 'submitted', 'active') AND esi_id IN :ids
        ORDER BY status = 'active', id""", wanted)} if wanted else {}
    # One meter can have two (an Assignment waiting to start): the active one is meant.
    rows = []
    for esi, r in wanted.items():
        if esi in homes:
            rows.append({**r, "home": homes[esi]})
        else:
            bad(r, "This ESI ID is not enrolled")

    # Accounts that will be masters: on record, or marked so in this sheet.
    in_sheet = {r["home"]["customer_id"]: r["kind"] for r in rows}
    names = {r["master"] for r in rows if r["master"]}
    on_record = {}
    for c in await _rows(db, f"""
            SELECT cust_id, MAX(COALESCE(cust_type, '') = 'Master') AS is_master, MAX(due_days) AS due_days
            FROM contract_renewal WHERE status IN {_LIVE} AND cust_id IN :ids GROUP BY cust_id""", names):
        on_record[c["cust_id"]] = c
    has_subs = {c["m"] for c in await _rows(db, f"""
            SELECT DISTINCT master_customer_id AS m FROM contract_renewal
            WHERE status IN {_LIVE} AND master_customer_id IN :ids""",
            {r["home"]["customer_id"] for r in rows if r["kind"] == "Sub"})}
    dues = {}
    for c in await _rows(db, f"SELECT premise_id, cust_id, due_days, cust_type, master_customer_id, bill_to_id"
                             f" FROM contract_renewal WHERE status IN {_LIVE} AND premise_id IN :ids",
                         {r["esi_id"] for r in rows}):
        dues.setdefault((c["premise_id"], c["cust_id"]), []).append(c)

    changes, same, due_differs = [], 0, 0
    for r in rows:
        h, mine = r["home"], dues.get((r["esi_id"], r["home"]["customer_id"]), [])
        if not mine:
            bad(r, "No active or pending contract under this customer ID")
            continue
        if r["kind"] == "Sub":
            m = r["master"]
            known = on_record.get(m)
            if m == h["customer_id"]:
                bad(r, "The account cannot be its own master")
                continue
            if in_sheet.get(m) == "Sub":
                bad(r, f"Account {m} is itself a sub in this sheet")
                continue
            if not known:
                bad(r, f"Master account {m} has no active or pending contract here")
                continue
            if in_sheet.get(m) != "Master" and not known["is_master"]:
                bad(r, f"Account {m} is not marked Master, here or in the sheet")
                continue
            if h["customer_id"] in has_subs:
                bad(r, "Other accounts are billed under this one, so it cannot become a sub")
                continue
            if known["due_days"] is not None and any(c["due_days"] != known["due_days"] for c in mine):
                due_differs += 1
        want = (r["kind"], r["master"])
        now = {(c["cust_type"], c["master_customer_id"] or None) for c in [*mine, h]}
        if now == {want} and all((c["bill_to_id"] or None) == r["master"] for c in mine):
            same += 1
            continue
        changes.append(r)
    # A master whose own row failed takes its subs with it.
    ok = {r["home"]["customer_id"] for r in changes}
    for r in [r for r in changes if r["kind"] == "Sub"]:
        if not on_record[r["master"]]["is_master"] and r["master"] not in ok:
            changes.remove(r)
            bad(r, f"The row of master account {r['master']} has a problem")
    moved = sum(1 for r in changes if r["home"]["master_customer_id"]
                and r["home"]["master_customer_id"] != r["master"])
    return {"rows": len(sheet), "untouched": untouched, "same": same, "changes": changes, "moved": moved,
            "due_differs": due_differs, "problems": sorted(problems, key=lambda p: p["line"])}


def report(p: dict) -> dict:
    return {"rows": p["rows"], "untouched": p["untouched"], "already_set": p["same"],
            "masters": sum(r["kind"] == "Master" for r in p["changes"]),
            "subs": sum(r["kind"] == "Sub" for r in p["changes"]), "to_change": len(p["changes"]),
            "moved": p["moved"], "due_days_differ": p["due_differs"],
            "problems": len(p["problems"]), "problem_list": p["problems"][:MAX_LISTED]}


async def save(db: AsyncSession, data: bytes, expected: Optional[int], user: dict) -> dict:
    p = await plan(db, data)
    if len(p["changes"]) != expected:
        raise EnrollmentError(f"The data changed since the check: {expected} accounts then, {len(p['changes'])} now. "
                              "Check again before saving")
    if not p["changes"]:
        raise EnrollmentError("There is nothing to change")
    for r in p["changes"]:
        h = r["home"]
        v = {"t": r["kind"], "m": r["master"], "e": r["esi_id"], "c": h["customer_id"], "id": h["id"]}
        await db.execute(text(
            "UPDATE enrollment_masterroll SET cust_type = :t, master_customer_id = :m, bill_to_id = :m"
            " WHERE id = :id"), v)
        await db.execute(text(
            "UPDATE contract_renewal SET cust_type = :t, master_customer_id = :m, bill_to_id = :m"
            f" WHERE premise_id = :e AND cust_id = :c AND status IN {_LIVE}"), v)
        note = f"Billed under master account {r['master']}" if r["master"] else "Marked as a master account"
        if h["master_customer_id"] and h["master_customer_id"] != r["master"]:
            note += f" (was under {h['master_customer_id']})"
        await core.log(db, user, "master_set", h, h["status"], h["status"], note=note)
    return {k: v for k, v in report(p).items() if k in ("masters", "subs", "problems")}
