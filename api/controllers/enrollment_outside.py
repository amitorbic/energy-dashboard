"""A REP that keeps its own enrollment and billing system.

Its file is read as it is: the code suggests which of its columns and status
words mean what, a manager approves that once, and every later file is read the
same way. The accounts go to their own table. Only the audit and the agent read
it; no batch, contract or bill is ever made from it. What the agent and the
audit find goes back as a sheet with the REP's own column names.
No AI is used here.
"""
import csv
import io
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

import openpyxl
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_agent_rules as rules
from controllers import enrollment_core as core
from controllers.enrollment_core import EnrollmentError, us_date

MAX_LISTED, MAX_WORDS, HEAD_LINES = 200, 60, 10

# our field -> (label, kind, names other systems use for it, best first)
FIELDS = {
    "customer_id": ("Customer ID", "id", "customerid custid accountnumber accountno acctno accountid customernumber customerno custno account"),
    "esi_id": ("ESI ID", "esi", "esiid esi esid esiidnumber premiseid premisenumber premise"),
    "their_status": ("Status", "status", "status accountstatus enrollmentstatus customerstatus acctstatus premisestatus state"),
    "company_name": ("Customer name", 255, "customername name companyname accountname custname customer company"),
    "customer_email": ("Customer email", 255, "customeremail email emailaddress emailid"),
    "cust_type": ("Customer type", 50, "customertype custtype accounttype customerclass class premisetype"),
    "address": ("Service address", 255, "serviceaddress premiseaddress address serviceaddress1 address1"),
    "contract_rate": ("Contract rate", "rate", "contractrate rate energyrate price energycharge contractprice"),
    "contract_start_date": ("Contract start", "date", "contractstartdate contractstart startdate effectivedate termstart"),
    "contract_end_date": ("Contract end", "date", "contractenddate contractend enddate expirationdate termend"),
    "confirmed_rate": ("Rate on the confirmation", "rate", "confirmationrate confirmedrate soldrate quotedrate dealrate"),
    "sent_date": ("Sent to ERCOT on", "date", "sentdate senttoercot submitteddate submitdate enrollmentsentdate datesent"),
    "ercot_start_date": ("Start date from ERCOT", "date", "ercotstartdate scheduledstartdate scheduleddate ercoteffectivedate acceptdate"),
    "reason_code": ("ERCOT reject code", 20, "rejectcode rejectioncode reasoncode rejectreasoncode"),
    "reason": ("ERCOT reject reason", 500, "rejectreason rejectionreason reason rejectdescription"),
    "service_start": ("Service started", "date", "servicestartdate servicestart flowstartdate flowdate activationdate moveindate"),
    "service_end": ("Service ends", "date", "serviceenddate serviceend flowenddate dropdate moveoutdate terminationdate"),
    "bill_start": ("First bill, from", "date", "firstbillstart firstbillfrom firstbillstartdate firstbillperiodstart firstbilldate"),
    "bill_end": ("First bill, to", "date", "firstbillend firstbillto firstbillenddate firstbillperiodend"),
    "billed_rate": ("First bill rate", "rate", "billedrate firstbillrate invoicerate"),
}
NEEDED = ("customer_id", "esi_id", "their_status")
_ALIASES = {f: d[2].split() for f, d in FIELDS.items()}

# what a status word of theirs can mean -> (label, words other systems use)
STATUSES = {
    "pending": ("Entered, not sent to ERCOT", "pending new entered created notsent pendingenrollment"),
    "submitted": ("Sent to ERCOT, no answer yet", "submitted sent senttoercot enrollmentsent awaitingresponse"),
    "accepted": ("Accepted by ERCOT, not started", "accepted scheduled enrollmentaccepted ercotaccepted"),
    "active": ("Active", "active live flowing"),
    "going_final": ("Leaving, waiting for the final bill", "goingfinal pendingfinal finalpending pendingdrop dropping leaving"),
    "closed": ("Closed", "closed inactive dropped finaled final terminated"),
    "cancelled": ("Cancelled", "cancelled canceled void voided withdrawn"),
    "rejected": ("Rejected by ERCOT", "rejected reject enrollmentrejected ercotrejected"),
    "skip": ("Leave these rows out", ""),
}
LIVE = ("pending", "submitted", "active", "going_final")
UNITS = ("DOLLARS", "CENTS")
_BLANK = {"", "n/a", "na", "none", "null", "-", "00/00/0000", "0000-00-00"}
_SAVED = [f for f in FIELDS] + ["status", "ercot_status"]


def _norm(v) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())


def _word(v) -> str:
    return " ".join(str(v or "").lower().split())


def _cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = " ".join(str(v).split()) if v is not None else ""
    return "" if s.lower() in _BLANK else s


async def _rows(db: AsyncSession, sql: str, **p) -> list[dict]:
    return [dict(m) for m in (await db.execute(text(sql), p)).mappings().all()]


async def _by_esi(db: AsyncSession, sql: str, ids) -> list[dict]:
    ids, out = sorted(set(ids)), []
    q = text(sql).bindparams(bindparam("ids", expanding=True))
    for i in range(0, len(ids), 1000):
        out += [dict(m) for m in (await db.execute(q, {"ids": ids[i:i + 1000]})).mappings().all()]
    return out


# ── Reading the file ──────────────────────────────────────────────────────────

def _sheets(name: str, data: bytes) -> list[list[tuple]]:
    if (name or "").lower().endswith((".csv", ".txt")):
        try:
            words = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            words = data.decode("cp1252", errors="replace")
        first = next((x for x in words.splitlines() if x.strip()), "")
        try:
            return [[tuple(r) for r in csv.reader(io.StringIO(words, newline=""),
                                                  delimiter=max(",;\t|", key=first.count))]]
        except csv.Error:
            raise EnrollmentError("This file cannot be read as a CSV file")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise EnrollmentError("This file cannot be read. Upload it as .xlsx or .csv")
    try:
        return [list(ws.iter_rows(values_only=True)) for ws in wb.worksheets]
    finally:
        wb.close()


def read_file(name: str, data: bytes, approved: Optional[dict] = None) -> tuple[list[str], list[tuple], int]:
    """(headings, lines under them, line number of the headings). The heading line is the one, near the top
    of a sheet, with the most names we know."""
    known = {a for x in _ALIASES.values() for a in x} | {_norm(h) for h in (approved or {}).get("columns", {}).values()}
    best = (0, None, 0)
    for lines in _sheets(name, data):
        for i, line in enumerate(lines[:HEAD_LINES]):
            n = len({_norm(c) for c in line} & known)
            if n > best[0]:
                best = (n, lines, i)
    n, lines, i = best
    if not lines:
        raise EnrollmentError("No column names were found on the first lines of the file")
    return [_cell(h) for h in lines[i]], lines[i + 1:], i + 1


def suggest(heads: list[str]) -> dict:
    """our field -> their heading, by name only. A person approves it."""
    by, out = {}, {}
    for h in heads:
        by.setdefault(_norm(h), h)
    for f, names in _ALIASES.items():
        hit = next((by[a] for a in names if a in by and by[a] not in out.values()), None)
        if hit:
            out[f] = hit
    return out


def suggest_status(word: str) -> Optional[str]:
    return next((k for k, (_, names) in STATUSES.items() if _norm(word) in names.split()), None)


# ── The approved translation ──────────────────────────────────────────────────

async def current(db: AsyncSession) -> Optional[dict]:
    r = await _rows(db, "SELECT * FROM enrollment_outside_maps ORDER BY id DESC LIMIT 1")
    if not r:
        return None
    m = r[0]
    return {"id": m["id"], "columns": json.loads(m["columns_json"]), "statuses": json.loads(m["statuses_json"]),
            "rate_unit": m["rate_unit"], "approved_by": m["approved_by"], "approved_at": m["approved_at"]}


def clean_map(m: dict) -> dict:
    """The translation as it may be used. EnrollmentError says what is wrong with it."""
    cols = {f: _cell(h) for f, h in (m.get("columns") or {}).items() if f in FIELDS and _cell(h)}
    for f in NEEDED:
        if f not in cols:
            raise EnrollmentError(f"Choose the column for {FIELDS[f][0]}")
    twice = [h for h, n in Counter(_norm(h) for h in cols.values()).items() if n > 1]
    if twice:
        raise EnrollmentError("The same column is chosen for two things")
    words = {_word(w): s for w, s in (m.get("statuses") or {}).items() if _word(w) and s}
    if any(s not in STATUSES for s in words.values()) or any(len(w) > 100 for w in words):
        raise EnrollmentError("A status word has a meaning we do not know")
    unit = m.get("rate_unit") if m.get("rate_unit") in UNITS else None
    if not unit:
        if any(FIELDS[f][1] == "rate" for f in cols):
            raise EnrollmentError("Say whether the rates are in dollars or cents per kWh")
        unit = "DOLLARS"
    return {"columns": cols, "statuses": words, "rate_unit": unit}


async def approve(db: AsyncSession, m: dict, user: dict) -> dict:
    rules._need_manager(user)
    m = clean_map(m)
    if not m["statuses"]:
        raise EnrollmentError("Say what the status words mean")
    await db.execute(text("INSERT INTO enrollment_outside_maps (columns_json, statuses_json, rate_unit, approved_by)"
                          " VALUES (:c, :s, :u, :w)"),
                     {"c": json.dumps(m["columns"]), "s": json.dumps(m["statuses"]), "u": m["rate_unit"],
                      "w": core.actor(user)[1][:200]})
    return {"map": await current(db)}


# ── The rows, checked ─────────────────────────────────────────────────────────

def _date(v) -> Optional[date]:
    d = core.to_date(v)
    if d:
        return d
    s = re.split(r"[ T]", _cell(v))[0]
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%Y%m%d", "%m-%d-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


class _Bad(Exception):
    pass


def _value(field: str, v, unit: str):
    label, kind, _ = FIELDS[field]
    s = _cell(v)
    if kind in ("id", "esi", "status"):
        if not s:
            raise _Bad(f"{label} is blank")
        # Excel keeps 15 digits of a number, so a longer one is no longer the real one.
        if not isinstance(v, str) and len(s) > 15 or re.fullmatch(r"\d(\.\d+)?E\+\d+", s, re.I):
            raise _Bad(f"{label} was saved as a number and lost its last digits. Save that column as text")
        if kind == "esi" and not re.fullmatch(r"\d{17}|\d{22}", s):
            raise _Bad("The ESI ID does not have 17 or 22 digits")
        if len(s) > (100 if kind == "status" else 50):
            raise _Bad(f"{label} is too long")
        return s
    if not s:
        return None
    if kind == "date":
        d = _date(v)
        if not d or not 1990 <= d.year <= 2100:
            raise _Bad(f"{label} is not a date")
        return d
    if kind == "rate":
        n = core._decimal(s)
        if n is None or n < 0:
            raise _Bad(f"{label} is not a rate")
        n = (n / 100 if unit == "CENTS" else n).quantize(Decimal("0.000001"))
        if n >= 5:
            raise _Bad(f"{label} is over $5 per kWh. Check whether the rates are in dollars or cents")
        return n
    if field == "cust_type" and re.match(r"(com|bus|ind|small|large)", s, re.I):
        return "Business"
    return s[:kind]


def parse(heads: list[str], lines: list[tuple], line_no: int, m: dict) -> dict:
    """The rows in our words, those with a problem apart."""
    norm = [_norm(h) for h in heads]
    at = {}
    for f, h in m["columns"].items():
        n = norm.count(_norm(h))
        if n != 1:
            raise EnrollmentError(f"The column '{h}' is {'not in' if not n else 'more than once in'} this file")
        at[f] = norm.index(_norm(h))
    ok, problems, skipped, unknown = [], [], 0, Counter()
    for i, line in enumerate(lines, start=line_no + 1):
        if not any(_cell(c) for c in line):
            continue
        get = lambda f: line[at[f]] if at[f] < len(line) else None  # noqa: E731,B023
        try:
            word = _value("their_status", get("their_status"), "")
            status = m["statuses"].get(_word(word))
            if not status:
                unknown[word] += 1
                raise _Bad(f"The status word '{word}' has no meaning chosen")
            if status == "skip":
                skipped += 1
                continue
            r = {f: _value(f, get(f), m["rate_unit"]) if f in at else None for f in FIELDS}
        except _Bad as e:
            problems.append({"line": i, "esi_id": _cell(get("esi_id"))[:50], "reason": str(e)})
            continue
        accepted = status == "accepted" or status in LIVE[:2] and r["ercot_start_date"]
        r |= {"status": "submitted" if status == "accepted" else status,
              "ercot_status": "accepted" if accepted else None, "line": i}
        ok.append(r)
    seen = Counter(_key(r) for r in ok)
    for r in ok:
        if seen[_key(r)] > 1:
            problems.append({"line": r["line"], "esi_id": r["esi_id"],
                             "reason": "This customer and ESI ID are in the file more than once"})
    problems.sort(key=lambda p: p["line"])
    return {"rows": [r for r in ok if seen[_key(r)] == 1], "problems": problems, "skipped": skipped,
            "unknown": unknown}


def _key(r: dict) -> tuple:
    return r["customer_id"].upper(), r["esi_id"]


async def _plan(db: AsyncSession, name: str, data: bytes, m: dict) -> dict:
    heads, lines, line_no = read_file(name, data, m)
    p = parse(heads, lines, line_no, m)
    ids = [r["esi_id"] for r in p["rows"]]
    ours = {x["esi_id"] for x in await _by_esi(
        db, "SELECT DISTINCT esi_id FROM enrollment_masterroll WHERE esi_id IN :ids"
            " AND status IN ('pending', 'submitted', 'active', 'going_final')", ids)}
    p["problems"] += [{"line": r["line"], "esi_id": r["esi_id"], "reason": "This ESI ID has an enrollment in our own system"}
                      for r in p["rows"] if r["esi_id"] in ours]
    p["rows"] = [r for r in p["rows"] if r["esi_id"] not in ours]
    have = {_key(x): x for x in await _rows(db, "SELECT * FROM enrollment_outside_accounts")}
    p["new"] = [r for r in p["rows"] if _key(r) not in have]
    p["changed"] = [r for r in p["rows"] if _key(r) in have and any(r[f] != have[_key(r)][f] for f in _SAVED)]
    p["missing"] = len(set(have) - {_key(r) for r in p["rows"]})
    return p


def _report(p: dict) -> dict:
    return {"rows": len(p["rows"]), "new": len(p["new"]), "changed": len(p["changed"]),
            "same": len(p["rows"]) - len(p["new"]) - len(p["changed"]), "left_out": p["skipped"],
            "not_in_file": p["missing"], "problems": len(p["problems"]), "problem_list": p["problems"][:MAX_LISTED]}


async def check(db: AsyncSession, name: str, data: bytes, m: Optional[dict]) -> dict:
    """What the file says and what loading would do. Saves nothing. Without `m`: the approved translation,
    or suggestions from the names when there is none."""
    saved = await current(db)
    heads, lines, line_no = read_file(name, data, saved)
    m = m or saved or {"columns": suggest(heads), "statuses": {}, "rate_unit": None}
    cols = {f: h for f, h in (m.get("columns") or {}).items() if f in FIELDS and _cell(h)}
    words, statuses = Counter(), {}
    h = _norm(cols.get("their_status"))
    if h and h in [_norm(x) for x in heads]:
        n = [_norm(x) for x in heads].index(h)
        words = Counter(_cell(x[n]) for x in lines if n < len(x) and _cell(x[n]))
        chosen = {_word(w): s for w, s in (m.get("statuses") or {}).items()}
        for w in words:
            statuses[_word(w)] = chosen.get(_word(w)) if _word(w) in chosen else suggest_status(w)
        if len(statuses) > MAX_WORDS:
            words, statuses = Counter(), {}
    out = {"headings": [x for x in dict.fromkeys(heads) if x], "report": None, "problem": None,
           "map": {"columns": cols, "statuses": statuses, "rate_unit": m.get("rate_unit")},
           "words": [{"word": w, "count": sum(n for x, n in words.items() if _word(x) == w)} for w in statuses]}
    if h and not statuses:
        out["problem"] = f"The status column has no words, or more than {MAX_WORDS}. Choose another column"
    try:
        full = clean_map(out["map"])
        out["report"] = _report(await _plan(db, name, data, full))
    except EnrollmentError as e:
        out["problem"] = out["problem"] or str(e)
        full = None
    out["approved"] = bool(full and saved and full["columns"] == saved["columns"] and full["rate_unit"] == saved["rate_unit"]
                           and full["statuses"].items() <= saved["statuses"].items())
    return out


async def load(db: AsyncSession, name: str, data: bytes, expected: Optional[int], user: dict) -> dict:
    """Saves the file's accounts, read with the approved translation. Accounts that are not in it stay."""
    m = await current(db)
    if not m:
        raise EnrollmentError("A manager has to approve the columns and status words first")
    p = await _plan(db, name, data, m)
    n = len(p["new"]) + len(p["changed"])
    if n != expected:
        raise EnrollmentError(f"The data changed since the check: {expected} accounts then, {n} now. "
                              "Check again before loading")
    if not p["rows"]:
        raise EnrollmentError("There is nothing to load")
    cols = [*_SAVED, "loaded_by", "loaded_at"]
    who, now = core.actor(user)[1][:200], datetime.now().replace(microsecond=0)
    q = text(f"INSERT INTO enrollment_outside_accounts ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
             f" ON DUPLICATE KEY UPDATE {', '.join(f'{c} = VALUES({c})' for c in cols)}")
    rows = [{**{f: r[f] for f in _SAVED}, "loaded_by": who, "loaded_at": now} for r in p["rows"]]
    for i in range(0, len(rows), 500):
        await db.execute(q, rows[i:i + 500])
    return {k: v for k, v in _report(p).items() if k in ("new", "changed", "same", "problems")}


# ── For the audit ─────────────────────────────────────────────────────────────

async def audit(db: AsyncSession, a) -> None:
    """The enrollment audit's own checks on these accounts, as far as the file has the columns.
    `a` is the running audit. Each account is judged as of the day its file was loaded."""
    m = await current(db)
    if not m:
        return
    has, today, before = set(m["columns"]), a.today, len(a.found)
    active = defaultdict(list)
    for h in await _rows(db, "SELECT * FROM enrollment_outside_accounts WHERE status IN"
                             " ('pending', 'submitted', 'active', 'going_final') ORDER BY id"):
        a.today = min(today, h["loaded_at"].date())
        ref = f"x{h['id']}"
        start, end, rate = h["contract_start_date"], h["contract_end_date"], h["contract_rate"]
        blank = [FIELDS[f][0].lower() for f in ("contract_start_date", "contract_end_date", "contract_rate")
                 if f in has and h[f] is None]
        if blank:
            a.add("contract_missing", ref, "Contract", "a full contract", f"no {', '.join(blank)}", home=h)
        if h["confirmed_rate"] is not None and rate is not None and h["confirmed_rate"] != rate:
            a.add("terms", f"rate:{ref}", "Rate", f"${h['confirmed_rate'].normalize():f} per kWh",
                  f"${rate.normalize():f} per kWh", home=h)
        a.ercot({**h, "id": ref, "ercot_status": h["ercot_status"] or (None if h["sent_date"] else "not given")},
                None, h["sent_date"])
        if "bill_start" in has:
            both = rate is not None and h["billed_rate"] is not None
            c = {"cust_id": h["customer_id"], "_start": start, "_end": end, "_default": False, "other_charge": None,
                 "contract_rate": rate if both else None}
            bill = {"service_start": h["bill_start"], "service_end": h["bill_end"] or h["bill_start"] + timedelta(days=1),
                    "contract_rate": h["billed_rate"] if both else None, "meter_fee": None} if h["bill_start"] else None
            a.first_bill({**h, "id": ref, "batch_no": None, "created_at": None}, [c], bill)
        if h["status"] == "active":
            active[h["esi_id"]].append(h)
    for esi, hs in active.items():
        for x, y in zip(hs, hs[1:]):
            a.add("contract_overlap", f"x{x['id']}:{y['id']}", "Active customers on one ESI ID", "one",
                  f"{x['customer_id']} and {y['customer_id']}", home=y)
    a.today = today
    for r in a.found[before:]:
        r["outside"] = True


# ── For the agent ─────────────────────────────────────────────────────────────

async def accounts(db: AsyncSession, *, esi_id: Optional[str] = None, customer_id: Optional[str] = None) -> list[dict]:
    """The accounts of one ESI ID or customer, newest last, with the names enrollment_masterroll uses."""
    rows = await _rows(db, "SELECT * FROM enrollment_outside_accounts WHERE esi_id = :e OR customer_id = :c ORDER BY"
                           " COALESCE(service_start, contract_start_date), id", e=esi_id, c=customer_id)
    return [{**r, "confirmation_sid": None, "broker_code": None, "batch_no": None} for r in rows]


async def named(db: AsyncSession, question: str) -> tuple[list[str], bool]:
    """(ESI IDs of their customer IDs in the question, something in it looks like one). Their IDs can have letters."""
    words = {w.strip("-_.") for w in re.findall(r"[A-Za-z0-9][\w\-.]{3,49}", question)}
    words = [w for w in words if any(c.isdigit() for c in w)]
    if not words or not await _rows(db, "SELECT 1 AS n FROM enrollment_outside_accounts LIMIT 1"):
        return [], False
    hit = await _by_esi(db, "SELECT DISTINCT esi_id FROM enrollment_outside_accounts WHERE customer_id IN :ids"
                            " OR esi_id IN :ids", words)
    return [h["esi_id"] for h in hit], any(sum(c.isdigit() for c in w) >= 5 for w in words)


async def story(db: AsyncSession, esi_id: str, words: dict) -> list[str]:
    """`words`: what our statuses are called for staff."""
    out = []
    say = lambda label, d: f", {label} {us_date(d)}" if d else ""  # noqa: E731
    for r in await accounts(db, esi_id=esi_id):
        s = "accepted by ERCOT, not started" if r["ercot_status"] and r["status"] in LIVE[:2] else words[r["status"]]
        out.append(f"Customer {r['customer_id']} ({r['company_name'] or 'no name'}): {s}"
                   f" (their system says '{r['their_status']}')" + say("sent", r["sent_date"])
                   + say("ERCOT start", r["ercot_start_date"]) + say("service since", r["service_start"])
                   + say("service ends", r["service_end"]))
        if r["contract_start_date"] or r["contract_end_date"]:
            a, b = r["contract_start_date"], r["contract_end_date"]
            out.append(f"Contract: {us_date(a) if a else 'no start'} to {us_date(b) if b else 'no end'}")
        if r["status"] == "rejected" and (r["reason_code"] or r["reason"]):
            out.append("ERCOT rejected it: " + " ".join(x for x in (r["reason_code"], r["reason"]) if x))
        out.append(f"From their file loaded on {us_date(r['loaded_at'])}")
    return out


async def rejects(db: AsyncSession) -> list[dict]:
    known = await rules.reject_meanings(db)
    rows = await _rows(db, "SELECT customer_id, esi_id, company_name, reason_code, reason FROM"
                           " enrollment_outside_accounts WHERE status = 'rejected' ORDER BY id DESC")
    return [{**r, "meaning": known.get((r["reason_code"] or "").upper(), {}).get("text")} for r in rows]


# ── The page, and the sheet that goes back ────────────────────────────────────

async def page(db: AsyncSession, user: dict) -> dict:
    n = await _rows(db, "SELECT status, COUNT(*) AS n, MAX(loaded_at) AS t FROM enrollment_outside_accounts GROUP BY status")
    bad = await rejects(db)
    return {"map": await current(db), "is_manager": rules.is_manager(user),
            "fields": [{"key": f, "label": d[0], "needed": f in NEEDED, "rate": d[1] == "rate"} for f, d in FIELDS.items()],
            "statuses": [{"key": k, "label": v[0]} for k, v in STATUSES.items()],
            "counts": [{"status": STATUSES[x["status"]][0] if x["status"] != "submitted" else "Sent to ERCOT",
                        "count": x["n"]} for x in n],
            "last_loaded": max((x["t"] for x in n), default=None),
            "rejects": bad[:MAX_LISTED], "rejects_total": len(bad)}


async def sheet(db: AsyncSession, found: list[dict], requests: list[dict]) -> bytes:
    """What needs doing in their system, under their own column names. `found`: open differences of the audit;
    `requests`: what callers asked for and still waits."""
    m = await current(db)
    if not m:
        raise EnrollmentError("No file of an outside system has been loaded yet")
    rows = {(r["customer_id"], r["esi_id"]): r for r in await _rows(
        db, "SELECT customer_id, esi_id, their_status, company_name FROM enrollment_outside_accounts")}
    by_customer = {k[0]: r for k, r in rows.items()}
    cols = [f for f in ("customer_id", "esi_id", "their_status", "company_name") if f in m["columns"]]
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "To do"

    def put(values):
        ws.append([None] * len(values))
        for c, v in zip(ws[ws.max_row], values):
            c.value = v
            if isinstance(v, str):
                c.data_type, c.number_format = "s", "@"         # never a formula, never a rounded number

    put([*(m["columns"][f] for f in cols), "What to do", "Should be", "Found"])
    for r in await rejects(db):
        a = rows[(r["customer_id"], r["esi_id"])]
        why = " ".join(x for x in (r["reason_code"], r["reason"]) if x)
        put([*(a[f] for f in cols), "Correct and send again", r["meaning"] or "", f"Rejected by ERCOT: {why or 'no reason given'}"])
    for x in found:
        a = rows.get((x["customer_id"], x["esi_id"]))
        if x.get("outside") and a:
            put([*(a[f] for f in cols), f"Check: {x['what']}", x["expected"], x["found"]])
    for q in requests:
        a = by_customer.get(q["customer_id"])
        if a:
            put([*(a[f] for f in cols), f"Caller asked: {q['label']}", "", q["details"]])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
