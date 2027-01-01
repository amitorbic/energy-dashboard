"""Enrollment audit: confirmation, enrollment, ERCOT's answer, contract and
first bill side by side. Lists only what does not match.

Reads everything and changes nothing but its own table (enrollment_audit_marks,
migration 088). Each source is read once and compared here, so the number of
queries does not grow with the number of customers.
"""
import hashlib
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Optional

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_core as core
from controllers import enrollment_outside as outside
from controllers.enrollment_core import EnrollmentError, _decimal, _s, to_date, us_date

WAIT_DAYS = 3        # days before a missing step counts as missing
FIRST_BILL_DAYS = 35  # days of service without a bill (same as "Non Billed >35d")
MAX_ROWS = 500

# check -> (group, label)
CHECKS = {
    "not_enrolled":     ("Confirmation", "Confirmed but not enrolled"),
    "terms":            ("Confirmation", "Contract differs from the confirmation"),
    "home_contract":    ("Contract", "Enrollment and contract do not agree"),
    "contract_missing": ("Contract", "Contract missing"),
    "contract_overlap": ("Contract", "Two contracts on the same days"),
    "not_sent":         ("ERCOT", "Start date passed, not started"),
    "no_answer":        ("ERCOT", "No answer from ERCOT"),
    "answer_review":    ("ERCOT", "ERCOT answer needs review"),
    "start_differs":    ("ERCOT", "ERCOT start differs from the contract"),
    "no_first_bill":    ("First bill", "No bill yet"),
    "first_bill":       ("First bill", "First bill differs"),
}


# ── The audit's own marks ─────────────────────────────────────────────────────

# For the sheet reports: confirmations the audit is done with.
DONE_SIDS = "SELECT CAST(ref AS UNSIGNED) FROM enrollment_audit_marks WHERE kind = 'confirmation'"


async def mark(db: AsyncSession, kind: str, ref: str, user: str,
               fingerprint: Optional[str] = None, note: Optional[str] = None) -> None:
    v = {"k": kind, "r": ref, "f": fingerprint, "n": note, "by": (user or "unknown")[:200]}
    await db.execute(text("DELETE FROM enrollment_audit_marks WHERE kind = :k AND ref = :r"), v)
    await db.execute(text("INSERT INTO enrollment_audit_marks (kind, ref, fingerprint, note, done_by)"
                          " VALUES (:k, :r, :f, :n, :by)"), v)


def _fingerprint(row: dict) -> str:
    return hashlib.sha256(f"{row['expected']}|{row['found']}".encode()).hexdigest()


# ── Small helpers ─────────────────────────────────────────────────────────────

def _esis(raw) -> list[str]:
    return list(dict.fromkeys(e for e in re.split(r"[\s,;]+", raw or "") if e))


def _day(d) -> str:
    return us_date(d) if d else "blank"


def _num(d) -> str:
    return "blank" if d is None else f"{d.normalize():f}"


def _cents(d) -> str:
    """$/kWh shown in cents, as on the confirmation."""
    return "blank" if d is None else f"{_num(d * 100)}¢"


def _name(v) -> str:
    return re.sub(r"[^a-z0-9]", "", str(v or "").lower())


async def _rows(db: AsyncSession, sql: str, **p) -> list[dict]:
    return [dict(m) for m in (await db.execute(text(sql), p)).mappings().all()]


async def _by_ids(db: AsyncSession, sql: str, ids) -> list[dict]:
    """`sql` has IN :ids; asked in parts so a long list stays a small query."""
    ids, out = sorted(ids), []
    q = text(sql).bindparams(bindparam("ids", expanding=True))
    for i in range(0, len(ids), 1000):
        out += [dict(m) for m in (await db.execute(q, {"ids": ids[i:i + 1000]})).mappings().all()]
    return out


# ── The comparison ────────────────────────────────────────────────────────────

class _Audit:
    def __init__(self, today: date):
        self.today, self.found = today, []

    def add(self, check: str, ref, what: str, expected: str, found: str, *,
            esi_id=None, home=None, contract=None, sid=None):
        home, contract = home or {}, contract or {}
        self.found.append({
            "check": check, "ref": f"{check}:{ref}", "what": what,
            "expected": expected, "found": found,
            "esi_id": esi_id or home.get("esi_id") or contract.get("premise_id"),
            "customer_id": home.get("customer_id") or contract.get("cust_id"),
            "company_name": home.get("company_name") or contract.get("company_name"),
            "confirmation_sid": sid or home.get("confirmation_sid"),
            "contract_serial": contract.get("serial"),
        })

    # The confirmation's tax choice vs the contract. "None" on a Renewal or B&E
    # keeps what the customer had, so it is not compared.
    def taxes(self, conf: dict, c: dict, home: dict):
        try:
            choice = core.tax_choice(conf["tax_exempt"])
        except EnrollmentError:
            return
        now = {f for f in core.TAX_FLAGS if _set(c[f])}
        want = None
        if choice == "residential" and now != set(core.TAX_FLAGS) - set(core.NEVER_EXEMPT):
            want = "Residential: all except GRT and PUC"
        elif choice == "certificate":
            # What is exempt varies by certificate, so it is listed until a person marks it reviewed.
            want = "Certificate: check the exemptions against it"
        elif choice == "none" and now and _kind(conf) not in ("Renewal", "B&E"):
            want = "Not exempt"
        if want:
            got = ", ".join(f.removesuffix("_tax_exempt").upper() for f in core.TAX_FLAGS if f in now)
            self.add("terms", f"tax:{c['serial']}", "Tax exemption", want,
                     f"{got} exempt" if got else "none set on the contract", home=home, contract=c, sid=conf["sid"])

    # Confirmation vs contract. What the engine changes on purpose is left
    # out: the start of a Renewal or a meter-read start, an end date cut by a
    # later contract or a move-out, and company defaults for blank fields.
    def terms(self, conf: dict, c: dict, home: dict, enrolled: bool, own: Optional[dict], ended: bool):
        def differs(field, label, want, got, show=str):
            if want != got:
                self.add("terms", f"{field}:{c['serial']}", label, show(want), show(got),
                         home=home, contract=c, sid=conf["sid"])

        rate = _decimal(conf["contract_rate"])
        differs("rate", "Rate", rate / 100 if rate is not None else None, _decimal(c["contract_rate"]), _cents)
        differs("meter_fee", "Meter fee", _decimal(conf["meter_fees"]) or 0, _decimal(c["other_charge"]) or 0,
                lambda v: f"${v:.2f}")
        differs("bundled", "Bundled", bool(conf["bundled"]), bool(c["bundled"]), lambda v: "Yes" if v else "No")
        differs("lmp", "Price type", "LMP" if conf["lmp"] else "Fixed",
                "LMP" if (c["contract_type"] or "").upper() == "LMP" else "Fixed")
        differs("broker", "Broker", (_s(conf["broker_code"]) or "none").upper(),
                (_s(c["broker_code"]) or "none").upper())
        want, got = _decimal(conf["commission"]) or 0, _decimal(c["comm_rate"]) or 0
        differs("commission", "Commission", want, got, lambda v: _num(v) if v else "none")
        if _name(conf["customer_name"]) != _name(c["company_name"]):
            self.add("terms", f"name:{c['serial']}", "Customer name", conf["customer_name"] or "blank",
                     c["company_name"] or "blank", home=home, contract=c, sid=conf["sid"])
        if conf["due_days"] is not None:
            differs("due_days", "Due days", int(conf["due_days"]), c["due_days"],
                    lambda v: "blank" if v is None else str(v))
        if conf["late_fee_pct"] is not None:
            differs("late_fee", "Late fee %", _decimal(conf["late_fee_pct"]), _decimal(c["late_fee_pct"]), _num)
        if str(conf["billing_choice"] or "").lower() == "consolidated":
            differs("master", "Billed under account", _s(conf["linked_cust_id"]) or "blank",
                    _s(c["master_customer_id"]) or "blank")
        self.taxes(conf, c, home)
        if enrolled:
            want, got = _decimal(conf["mill"]) or 0, home.get("mills") or 0
            differs("mill", "Mills", want, got, lambda v: _num(v) if v else "none")
            if conf["paper_bill"] and home.get("bill_mode") == "email":
                differs("paper", "Bill delivery", "Paper bill", "Email only")

        kind = _kind(conf)
        start = to_date(conf["start_date"])
        meter_read = conf["meter_read"]
        if own:
            meter_read = own["start_type"] == "meter_read"
            start = own["start_date"] if own["start_type"] == "date" else None
        if start and not meter_read and kind != "Renewal":
            differs("start", "Contract start", start, c["_start"], _day)
        months = _decimal(conf["term"])
        if months and months == int(months) and 0 < months <= 240 and c["_start"] and not ended:
            end = core.add_months(c["_start"], int(months))
            if end != c["_end"]:
                self.add("terms", f"end:{c['serial']}", "Contract end", f"{_day(end)} ({int(months)} months)",
                         _day(c["_end"]), home=home, contract=c, sid=conf["sid"])

    # Enrollment vs the contracts billing reads.
    def home(self, h: dict, contracts: list[dict], first: Optional[dict]):
        mine = [c for c in contracts if c["cust_id"] == h["customer_id"]]
        real = [c for c in mine if not c["_default"]]
        if not real:
            self.add("contract_missing", f"real:{h['id']}", "Customer's contract", "a contract", "none", home=h)
        if len(real) == len(mine):
            self.add("contract_missing", f"default:{h['id']}", "Default contract", "a default contract", "none", home=h)
        want = "pending" if h["status"] in core.OPEN else "active"
        for c in mine:
            if c["status"] != want:
                self.add("home_contract", f"status:{c['serial']}", "Status", f"{h['status']} enrollment",
                         f"{c['status']} contract", home=h, contract=c)
        if first:
            for field, label, a, b, show in (
                    ("rate", "Rate", h["contract_rate"], _decimal(first["contract_rate"]), _cents),
                    ("start", "Contract start", h["contract_start_date"], first["_start"], _day)):
                if a != b:
                    self.add("home_contract", f"{field}:{first['serial']}", label, f"{show(a)} on the enrollment",
                             f"{show(b)} on the contract", home=h, contract=first)
        live = sorted((c for c in real if c["status"] == "active" and c["_start"] and c["_end"]),
                      key=lambda c: (c["_start"], c["serial"]))
        for a, b in zip(live, live[1:]):
            if b["_start"] < a["_end"]:
                self.add("contract_overlap", f"{a['serial']}:{b['serial']}", "Contracts on the same days",
                         core._span(a), core._span(b), home=h, contract=b)

    # Enrollment vs ERCOT.
    def ercot(self, h: dict, first: Optional[dict], sent: Optional[date]):
        late = self.today - timedelta(days=WAIT_DAYS)
        start = first["_start"] if first else h["contract_start_date"]
        if h["status"] in core.OPEN:
            due = h["ercot_start_date"] or start
            if h["status"] == "submitted" and not h["ercot_status"]:
                if sent and sent < late:
                    self.add("no_answer", h["id"], "ERCOT's answer", f"sent {_day(sent)}", "no answer recorded", home=h)
            elif due and due < late:
                state = "accepted by ERCOT, not started" if h["ercot_status"] == "accepted" else f"still {h['status']}"
                self.add("not_sent", h["id"], "Service start", _day(due), state, home=h)
        day = h["service_start"] or h["ercot_start_date"]
        if day and start and day != start:
            self.add("start_differs", h["id"], "Service start", f"{_day(start)} on the contract",
                     f"{_day(day)} {'actual' if h['service_start'] else 'from ERCOT'}", home=h, contract=first)

    # Contract vs first bill. `bill` = the customer's first posted one.
    def first_bill(self, h: dict, contracts: list[dict], bill: Optional[dict]):
        existing = h["batch_no"] == core.EXISTING_BATCH
        began = h["service_start"] or h["contract_start_date"]
        if existing and h["created_at"]:       # billed elsewhere before it was loaded
            began = max(filter(None, (began, to_date(h["created_at"]))))
        if not bill:
            if h["status"] == "active" and began and (self.today - began).days > FIRST_BILL_DAYS:
                self.add("no_first_bill", h["id"], "First bill", f"service since {_day(began)}",
                         "no posted bill", home=h)
            return
        if existing:
            return
        if began and bill["service_start"] != began:
            self.add("first_bill", f"start:{h['id']}", "First day billed", _day(began),
                     _day(bill["service_start"]), home=h)
        cover = [c for c in contracts if c["cust_id"] == h["customer_id"] and c["_start"] and c["_end"]
                 and c["_start"] < bill["service_end"] and c["_end"] > bill["service_start"]]
        real = [c for c in cover if not c["_default"]] or cover
        if len(real) != 1:        # more than one rate in the period: no single rate to compare
            return
        c = real[0]
        if c["_start"] > bill["service_start"] or c["_end"] < bill["service_end"]:
            return
        for field, label, a, b, show in (
                ("rate", "Billed rate", _decimal(c["contract_rate"]), bill["contract_rate"], _cents),
                ("meter_fee", "Billed meter fee", _decimal(c["other_charge"]) or 0, bill["meter_fee"] or 0,
                 lambda v: f"${v:.2f}")):
            if a != b:
                self.add("first_bill", f"{field}:{h['id']}", label, f"{show(a)} on the contract",
                         f"{show(b)} on the bill", home=h, contract=c)


def _set(v) -> bool:
    """A tax flag on contract_renewal: some columns are text."""
    return str(v or "").strip().lower() not in ("", "0", "n", "no", "none")


def _kind(conf: dict) -> str:
    try:
        return core.contract_kind(conf["type_of_contract"])
    except EnrollmentError:
        return ""


_CONF = ("sid, esiid, customer_name, broker_code, start_date, term, contract_rate, commission, mill,"
         " type_of_contract, tax_exempt, meter_fees, lmp, meter_read, paper_bill, linked_cust_id,"
         " billing_choice, bundled, due_days, late_fee_pct")


async def find(db: AsyncSession, today: Optional[date] = None) -> dict:
    """Every mismatch today, reviewed or not."""
    today = today or date.today()
    a = _Audit(today)

    homes = await _rows(db, """
        SELECT id, batch_no, esi_id, customer_id, status, company_name, contract_rate, contract_start_date,
               mills, confirmation_sid, bill_mode, service_start, service_end, ercot_status, ercot_start_date,
               created_at
        FROM enrollment_masterroll WHERE status IN ('pending', 'submitted', 'active', 'going_final') ORDER BY id""")
    contracts = defaultdict(list)
    by_serial = {}
    for m in await _rows(db, f"""
            SELECT serial, cust_id, status, account_type, company_name, premise_id, broker_code, comm_rate,
                   contract_rate, contract_start_date, contract_end_date, other_charge, contract_type, bundled,
                   due_days, late_fee_pct, master_customer_id, {', '.join(core.TAX_FLAGS)}
            FROM contract_renewal WHERE status IN ('active', 'pending') ORDER BY serial"""):
        c = core.read_contract(m)
        contracts[c["premise_id"]].append(c)
        by_serial[c["serial"]] = c
    by_customer = {h["customer_id"]: h for h in homes}

    # Which confirmation made which contract, and which contracts were cut later.
    links, ended, sent = [], set(), {}
    for x in await _rows(db, """
            SELECT masterroll_id, contract_serial, esi_id, confirmation_sid, event, done_at FROM enrollment_history
            WHERE event IN ('enrolled', 'contract_added', 'contract_ended', 'contract_restored', 'submitted')
            ORDER BY id"""):
        if x["event"] == "submitted":
            sent[x["masterroll_id"]] = to_date(x["done_at"])
        elif x["event"] == "contract_ended":
            ended.add(x["contract_serial"])
        elif x["event"] == "contract_restored":
            ended.discard(x["contract_serial"])
        elif x["contract_serial"] in by_serial:
            links.append(x)
    first = {x["masterroll_id"]: by_serial[x["contract_serial"]] for x in links if x["event"] == "enrolled"}

    own = {(o["confirmation_sid"], o["esi_id"]): o for o in await _rows(
        db, "SELECT confirmation_sid, esi_id, start_type, start_date FROM enrollment_start_dates")}
    confs = {c["sid"]: c for c in await _by_ids(
        db, f"SELECT {_CONF} FROM confirmation_log WHERE sid IN :ids",
        {x["confirmation_sid"] for x in links if x["confirmation_sid"]})}
    for x in links:
        conf, c = confs.get(x["confirmation_sid"]), by_serial[x["contract_serial"]]
        if conf:
            a.terms(conf, c, by_customer.get(c["cust_id"]) or {}, x["event"] == "enrolled",
                    own.get((conf["sid"], x["esi_id"])), c["serial"] in ended)

    # Confirmations the engine has not finished (enroll_check = 0) whose start has passed.
    # Not limited to live contracts: an enrollment since closed was still made.
    made = {(x["confirmation_sid"], x["esi_id"]) for x in await _rows(db, """
        SELECT h.confirmation_sid, h.esi_id FROM enrollment_history h
        JOIN contract_renewal c ON c.serial = h.contract_serial
        WHERE h.event IN ('enrolled', 'contract_added') AND h.confirmation_sid IS NOT NULL
          AND c.status <> 'cancelled'""")}
    for conf in await _rows(db, f"SELECT {_CONF} FROM confirmation_log"
                                f" WHERE enroll_check = 0 AND sid NOT IN ({DONE_SIDS}) ORDER BY sid"):
        for esi in _esis(conf["esiid"]) or [""]:
            if (conf["sid"], esi) in made:
                continue
            o = own.get((conf["sid"], esi))
            start = o["start_date"] if o and o["start_type"] == "date" else to_date(conf["start_date"])
            if start and start >= today - timedelta(days=WAIT_DAYS):
                continue
            there = {c["cust_id"] for c in contracts.get(esi, []) if c["status"] == "active"}
            a.add("not_enrolled", f"{conf['sid']}:{esi}", _kind(conf) or "Unknown type",
                  f"start {_day(start)}" if start else "start date missing",
                  "no ESI ID on the confirmation" if not esi else
                  "not enrolled; another contract is active" if there else "not enrolled; no active contract",
                  esi_id=esi, sid=conf["sid"], contract={"company_name": conf["customer_name"]})

    # The first posted bill of each customer. A replaced bill is not counted.
    firsts = await _rows(db, """
        SELECT i.esi_id, i.account_number, MIN(p.service_start) AS service_start
        FROM invoices i JOIN billing_periods p ON p.id = i.billing_period_id
        WHERE i.status IN ('posted', 'sent', 'paid') AND p.status <> 'cancelled'
        GROUP BY i.esi_id, i.account_number""")
    keys = {(b["esi_id"], b["account_number"]): b["service_start"] for b in firsts}
    wanted = {(h["esi_id"], h["customer_id"]) for h in homes if h["batch_no"] != core.EXISTING_BATCH} & set(keys)
    bills = {k: {} for k in keys}
    for b in await _by_ids(db, """
            SELECT i.esi_id, i.account_number, p.service_start, p.service_end, p.contract_rate, p.meter_fee
            FROM invoices i JOIN billing_periods p ON p.id = i.billing_period_id
            WHERE i.status IN ('posted', 'sent', 'paid') AND p.status <> 'cancelled' AND i.esi_id IN :ids""",
                           {k[0] for k in wanted}):
        k = (b["esi_id"], b["account_number"])
        if keys.get(k) == b["service_start"]:
            bills[k] = b

    for h in homes:
        cs = contracts.get(h["esi_id"], [])
        a.home(h, cs, first.get(h["id"]))
        a.ercot(h, first.get(h["id"]), sent.get(h["id"]))
        k = (h["esi_id"], h["customer_id"])
        # An existing customer's bill is only looked for, not compared.
        a.first_bill(h, cs, bills.get(k) or ({"esi_id": k[0]} if k in bills else None))

    # Contracts under a customer ID that has no enrollment on this ESI ID.
    on_esi = defaultdict(set)
    for h in homes:
        on_esi[h["esi_id"]].add(h["customer_id"])
    no_home = 0
    for esi, cs in contracts.items():
        if esi not in on_esi:
            no_home += 1
            continue
        for c in cs:
            if c["cust_id"] not in on_esi[esi]:
                a.add("home_contract", f"customer:{c['serial']}", "Customer ID",
                      f"{' or '.join(sorted(x or 'blank' for x in on_esi[esi]))} on the enrollment",
                      f"{c['cust_id'] or 'blank'} on the contract", contract=c)

    for r in await _rows(db, "SELECT id, tran_type, esi_id, customer_id, result_note, received_at"
                             " FROM ercot_responses WHERE status = 'needs_review' ORDER BY id"):
        a.add("answer_review", r["id"], r["tran_type"].replace("_", " ").capitalize(),
              f"received {_day(to_date(r['received_at']))}", r["result_note"] or "not applied",
              esi_id=r["esi_id"], contract={"cust_id": r["customer_id"]})
    await outside.audit(db, a)
    return {"rows": a.found, "no_home": no_home}


async def mismatches(db: AsyncSession, check: Optional[str] = None, search: Optional[str] = None,
                     reviewed: bool = False) -> dict:
    res = await find(db)
    marks = {m["ref"]: m for m in await _rows(
        db, "SELECT ref, fingerprint, note, done_by, done_at FROM enrollment_audit_marks WHERE kind = 'mismatch'")}
    counts, n_outside, rows, n_reviewed, total = defaultdict(int), defaultdict(int), [], 0, 0
    q = (search or "").strip().lower()
    for r in res["rows"]:
        r["fingerprint"] = _fingerprint(r)
        m = marks.get(r["ref"])
        done = bool(m) and m["fingerprint"] == r["fingerprint"]
        n_reviewed += done
        if done != reviewed:
            continue
        if q and not any(q in str(r[k] or "").lower() for k in
                         ("esi_id", "customer_id", "company_name", "confirmation_sid")):
            continue
        counts[r["check"]] += 1
        n_outside[r["check"]] += bool(r.get("outside"))
        if check and r["check"] != check:
            continue
        total += 1
        if len(rows) < MAX_ROWS:
            r["reviewed"] = {k: m[k] for k in ("note", "done_by", "done_at")} if done else None
            rows.append(r)
    return {
        "checks": [{"check": k, "group": g, "label": label, "count": counts[k], "outside": n_outside[k]}
                   for k, (g, label) in CHECKS.items()],
        "rows": rows, "total": total, "all": len(res["rows"]) - n_reviewed, "reviewed": n_reviewed,
        "contracts_without_enrollment": res["no_home"],
    }


async def open_rows(db: AsyncSession) -> list[dict]:
    """Every difference nobody accepted yet."""
    marks = {m["ref"]: m["fingerprint"] for m in await _rows(
        db, "SELECT ref, fingerprint FROM enrollment_audit_marks WHERE kind = 'mismatch'")}
    return [r for r in (await find(db))["rows"] if marks.get(r["ref"]) != _fingerprint(r)]


async def review(db: AsyncSession, ref: str, fingerprint: str, note: str, user: dict) -> None:
    """A person accepts one difference as it is, with the reason."""
    if not _s(note):
        raise EnrollmentError("Say why this difference is fine")
    row = next((r for r in (await find(db))["rows"] if r["ref"] == ref), None)
    if not row:
        raise LookupError("This difference is no longer there")
    if _fingerprint(row) != fingerprint:
        raise EnrollmentError("The values changed since this list was opened. Refresh and look again")
    await mark(db, "mismatch", ref, core.actor(user)[1], fingerprint, note.strip()[:500])


async def undo_review(db: AsyncSession, ref: str) -> None:
    r = await db.execute(text("DELETE FROM enrollment_audit_marks WHERE kind = 'mismatch' AND ref = :r"), {"r": ref})
    if not r.rowcount:
        raise LookupError("This difference was not marked reviewed")
