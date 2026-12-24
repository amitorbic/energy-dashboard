"""Enrollment core: the one place that creates or changes a customer's home,
customer ID and contracts. Used by routers/enrollment_engine.py (ERCOT batches
and internal batches) and by the existing-customer load.

"Home" = the enrollment_masterroll row that holds the customer ID. Contracts,
bills and payments sit under it. Rules (user, 2026-12-23):
  - an enrollment creates home + customer ID + default contract + new contract
    together, or nothing;
  - Renewal and B&E keep the home and customer ID and add a contract;
  - Assignment is a completely new customer on the same meter;
  - two active homes on one ESI ID, or two contracts on the same days, are
    never allowed.

Nothing here commits. The caller owns the transaction. An EnrollmentError is
always raised before that ESI ID's first write, so the caller can skip it and
go on with the next one.
"""
import calendar
import os
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import late_fee
from utils.renewal_rules import resolve_be_start_date, resolve_renewal_start_date

OPEN = ("pending", "submitted")
# Batch number of homes made for customers whose contracts came without one.
EXISTING_BATCH = "EXISTING"
TAX_FLAGS = ("city_tax_exempt", "county_tax_exempt", "state_tax_exempt", "mtacda_tax_exempt",
             "spdt_tax_exempt", "spdt2_tax_exempt", "grt_tax_exempt", "puc_tax_exempt")
# Always charged, whatever the confirmation says (user, 2026-12-24).
NEVER_EXEMPT = ("grt_tax_exempt", "puc_tax_exempt")


class EnrollmentError(Exception):
    """This ESI ID cannot be enrolled/changed; the message says why."""


# ── Small helpers ─────────────────────────────────────────────────────────────

def default_contract_rate() -> Decimal:
    """Default contract rate in $/kWh, set per company (DEFAULT_CONTRACT_RATE)."""
    return Decimal(str(os.getenv("DEFAULT_CONTRACT_RATE") or "0.1300"))


def default_contract_years() -> int:
    return int(os.getenv("DEFAULT_CONTRACT_YEARS") or 30)


def to_date(v) -> Optional[date]:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 + months, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def us_date(d: date) -> str:
    """contract_renewal.contract_end_date is text, MM/DD/YYYY."""
    return d.strftime("%m/%d/%Y")


def contract_kind(raw) -> str:
    """confirmation_log.type_of_contract -> New/Addition/Renewal/B&E/Assignment."""
    v = str(raw or "").strip().lower()
    kinds = {"": "New", "new": "New", "now": "New", "addition": "Addition",
             "renewal": "Renewal", "b&e": "B&E", "blend & extend": "B&E",
             "assignment": "Assignment"}
    if v not in kinds:
        raise EnrollmentError(f"Unknown contract type '{raw}'")
    return kinds[v]


def _decimal(v) -> Optional[Decimal]:
    try:
        d = Decimal(str(v).replace("$", "").replace(",", "").strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _s(v):
    v = str(v).strip() if v is not None else ""
    return v or None


def actor(user: dict) -> tuple[str, str]:
    return (str(user.get("user_id") or user.get("sub") or ""),
            str(user.get("username") or user.get("email") or "unknown"))


# contract_renewal.bill_mode as older systems wrote it -> the home's bill mode.
_BILL_MODES = {"": "email", "email": "email", "print": "print", "paper": "print",
               "printemail": "printemail", "print & email": "printemail"}
BILL_MODES = ("email", "print", "printemail")


def bill_mode(raw) -> str:
    """How the customer gets the bill. A value we do not know is kept as it
    is, so billing stops on it and shows it instead of guessing."""
    v = str(raw or "").strip()
    return _BILL_MODES.get(v.lower(), v[:20])


async def _insert(db: AsyncSession, table: str, values: dict) -> int:
    cols = list(values)
    r = await db.execute(text(
        f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
    ), values)
    return r.lastrowid


async def log(db: AsyncSession, user: dict, event: str, home: dict,
              from_status=None, to_status=None, contract_serial=None, note=None,
              confirmation_sid=None, batch_no=None):
    uid, name = actor(user)
    await _insert(db, "enrollment_history", {
        "masterroll_id": home.get("id"), "contract_serial": contract_serial,
        "esi_id": home["esi_id"], "customer_id": home.get("customer_id"),
        "confirmation_sid": confirmation_sid or home.get("confirmation_sid"),
        "batch_no": batch_no or home.get("batch_no"), "event": event,
        "from_status": from_status, "to_status": to_status,
        "note": (note or "")[:1000] or None, "done_by_id": uid[:50], "done_by": name[:200],
    })


# ── Customer IDs ──────────────────────────────────────────────────────────────

async def next_customer_ids(db: AsyncSession, n: int = 1, today: Optional[date] = None) -> list[str]:
    """n new customer IDs: yymmdd + a number of at least 4 digits. The counter
    row stays locked until the caller commits, so IDs are never given twice."""
    day = (today or date.today()).strftime("%y%m%d")
    await db.execute(text("""
        INSERT INTO customer_id_counter (day, last_no) VALUES (:d, 0)
        ON DUPLICATE KEY UPDATE last_no = last_no
    """), {"d": day})
    r = await db.execute(text(
        "SELECT last_no FROM customer_id_counter WHERE day = :d FOR UPDATE"), {"d": day})
    last = int(r.scalar())
    if last == 0:
        # First use today: start above any ID already given another way.
        for table, col in (("enrollment_masterroll", "customer_id"), ("contract_renewal", "cust_id")):
            r = await db.execute(text(f"SELECT {col} FROM {table} WHERE {col} LIKE :p"), {"p": day + "%"})
            for (cid,) in r.all():
                tail = str(cid)[6:]
                if tail.isdigit() and len(tail) <= 6:
                    last = max(last, int(tail))
    await db.execute(text("UPDATE customer_id_counter SET last_no = :n WHERE day = :d"),
                     {"n": last + n, "d": day})
    return [f"{day}{last + i:04d}" for i in range(1, n + 1)]


# ── Reading what is on a meter ────────────────────────────────────────────────

async def homes_on(db: AsyncSession, esi_id: str, lock: bool = True) -> list[dict]:
    r = await db.execute(text(
        "SELECT * FROM enrollment_masterroll WHERE esi_id = :e"
        " AND status IN ('pending', 'submitted', 'active', 'going_final') ORDER BY id"
        + (" FOR UPDATE" if lock else "")), {"e": esi_id})
    return [dict(m) for m in r.mappings().all()]


def leaving(homes: list[dict]):
    """No new enrollment or contract while a customer is going final on the
    meter (docs/ENROLLMENT_RULES.md, "going_final Status"). An Assignment can
    be entered; activate() makes it wait."""
    for h in homes:
        if h["status"] == "going_final":
            on = f" on {us_date(h['service_end'])}" if h.get("service_end") else ""
            raise EnrollmentError(f"Customer {h['customer_id']} is going final on this ESI ID{on}; "
                                  "wait until their final bill is out and the account is closed")


async def contracts_on(db: AsyncSession, esi_id: str) -> list[dict]:
    r = await db.execute(text(
        "SELECT * FROM contract_renewal WHERE premise_id = :e"
        " AND status IN ('active', 'pending', 'going_final') ORDER BY serial"), {"e": esi_id})
    out = []
    for m in r.mappings().all():
        out.append(read_contract(m))
    return out


def read_contract(m) -> dict:
    c = dict(m)
    c["_start"], c["_end"] = to_date(c["contract_start_date"]), to_date(c["contract_end_date"])
    c["_default"] = (c.get("account_type") or "").lower() == "default"
    return c


def _span(c: dict) -> str:
    return f"{us_date(c['_start']) if c['_start'] else '?'} to {us_date(c['_end']) if c['_end'] else 'no end date'}"


async def meter_facts(db: AsyncSession, esi_id: str) -> dict:
    """Service address and county of the meter, from the ERCOT ESI ID list."""
    r = await db.execute(text(
        "SELECT address, address_overflow, city, state, zipcode, county, duns"
        " FROM esi_id_master WHERE esi_id = :e"), {"e": esi_id})
    m = r.mappings().first()
    return dict(m) if m else {}


# ── Terms of the confirmation ─────────────────────────────────────────────────

async def master_due_days(db: AsyncSession, master_id: str) -> Optional[int]:
    r = await db.execute(text("""
        SELECT due_days FROM contract_renewal
        WHERE cust_id = :m AND cust_type = 'Master' AND status = 'active'
        ORDER BY contract_start_date DESC, serial DESC LIMIT 1
    """), {"m": master_id})
    v = r.scalar()
    return int(v) if v is not None else None


def tax_choice(raw) -> Optional[str]:
    """The confirmation's tax choice: none, residential or certificate.
    None if it is blank (older confirmations have no answer)."""
    v = str(raw or "").strip().lower()
    if v in ("", "none", "no", "n", "0"):
        return "none" if v else None
    if v in ("residential", "certificate"):
        return v
    raise EnrollmentError(f"Unknown tax exemption '{str(raw)[:60]}' on the confirmation")


async def local_taxes(db: AsyncSession, city, county) -> Optional[set]:
    """The tax flags of the taxes charged at this city and county, from the
    state's rates. None if the place is not in the rates or is ambiguous."""
    if not _s(city) or not _s(county):
        return None
    r = await db.execute(text("""
        SELECT effective_from, city_tax_rate, county_tax_rate, state_tax_rate,
               COALESCE(transit_tax_rate, 0) + COALESCE(transit2_tax_rate, 0), spdt_tax_rate, spdt2_tax_rate
        FROM tax_jurisdiction_rates
        WHERE UPPER(TRIM(city_name)) = UPPER(TRIM(:city)) AND UPPER(TRIM(county_name)) = UPPER(TRIM(:county))
          AND effective_from <= CURDATE() AND (effective_to IS NULL OR effective_to > CURDATE())
        ORDER BY effective_from DESC
    """), {"city": city, "county": county})
    rows = r.all()
    places = {tuple(bool(v and Decimal(str(v)) > 0) for v in m[1:]) for m in rows if m[0] == rows[0][0]}
    if len(places) != 1:
        return None
    return {f for f, on in zip(TAX_FLAGS, places.pop()) if on}


async def tax_flags(db: AsyncSession, raw, city, county) -> tuple[Optional[dict], list]:
    """({flag: 100 or 0}, notes) for a confirmation: 100 = fully exempt,
    0 = not exempt. No flags when the confirmation has no answer.
      residential: everything except GRT and PUC
      certificate: the taxes charged where the meter is, except GRT and PUC"""
    choice = tax_choice(raw)
    if choice is None:
        return None, []
    exempt, notes = set(), []
    if choice == "residential":
        exempt = set(TAX_FLAGS) - set(NEVER_EXEMPT)
    elif choice == "certificate":
        here = await local_taxes(db, city, county)
        if here is None:
            notes.append("Certificate tax exempt, but the taxes at this city and county are not known: "
                         "no exemption is set, a person must set it on the contract")
        else:
            exempt = here - set(NEVER_EXEMPT)
            notes.append("Certificate tax exempt: exemptions set from the meter's location, "
                         "check them against the certificate")
    return {f: 100 if f in exempt else 0 for f in TAX_FLAGS}, notes


def home_tax(flags: dict) -> dict:
    """Contract tax flags under the home's column names, as 100 or 0."""
    return {("mta_cda_tax_exempt" if f == "mtacda_tax_exempt" else f):
            100 if (_decimal(flags.get(f)) or 0) > 0 else 0 for f in TAX_FLAGS}


async def terms(db: AsyncSession, rec: dict, start: Optional[date]) -> dict:
    """The contract terms on a confirmation, checked. Raises EnrollmentError
    instead of saving a contract that billing could not use."""
    if not start:
        raise EnrollmentError("Start date is missing or not a date")
    months = _decimal(rec.get("term"))
    if months is None or months != int(months) or not 1 <= months <= 240:
        raise EnrollmentError("Term (months) is missing or not a whole number")
    cents = _decimal(rec.get("contract_rate"))
    if cents is None or cents <= 0:
        raise EnrollmentError("Contract rate is missing or not a number")
    due, pct = rec.get("due_days"), rec.get("late_fee_pct")
    notes = []
    tax_choice(rec.get("tax_exempt"))   # an unknown answer stops the enrollment
    master = None
    if str(rec.get("billing_choice") or "").lower() == "consolidated":
        master = _s(rec.get("linked_cust_id"))
        if not master:
            raise EnrollmentError("Consolidated billing needs the account it is billed under")
        r = await db.execute(text(
            "SELECT MAX(COALESCE(cust_type, '') = 'Master') FROM contract_renewal"
            " WHERE cust_id = :m AND status = 'active'"), {"m": master})
        is_master = r.scalar()
        if is_master is None:
            raise EnrollmentError(f"Consolidated billing: account {master} has no active contract")
        if not is_master:
            notes.append(f"Account {master} is not marked Master yet, so a combined bill cannot be made")
        # A sub meter follows its master's due date unless it has its own.
        due = due if due is not None else await master_due_days(db, master)
    meter_fee = _decimal(rec.get("meter_fees")) or Decimal("0")
    return {
        "start": start, "end": add_months(start, int(months)), "months": int(months),
        "rate": (cents / 100).quantize(Decimal("0.000001")),
        "meter_fee": meter_fee.quantize(Decimal("0.01")),
        "bundled": int(bool(rec.get("bundled"))),
        "contract_type": "LMP" if rec.get("lmp") else "Fix",
        "due_days": int(due) if due is not None else late_fee.default_due_days(),
        "late_fee_pct": Decimal(str(pct)) if pct is not None else late_fee.default_late_fee_pct(),
        "master": master, "cust_type": "Sub" if master else "StandAlone",
        "notes": notes,
    }


# ── Writing contracts ─────────────────────────────────────────────────────────

def _party(rec: dict, meter: dict) -> dict:
    """Who and where, for a contract_renewal row, from a confirmation."""
    return {
        "company_name": rec.get("customer_name") or "",
        "cust_first_name": _s(rec.get("cust_first_name")), "cust_last_name": _s(rec.get("cust_last_name")),
        "cust_email": _s(rec.get("customer_email")),
        "billing_address": _s(rec.get("billing_address")), "billing_city": _s(rec.get("billing_city")),
        "billing_state": _s(rec.get("billing_state")), "billing_zip": _s(rec.get("billing_zip")),
        "premise_address": meter.get("address"), "premise_address2": meter.get("address_overflow"),
        "premise_city": meter.get("city"), "premise_state": meter.get("state"),
        "premise_zip": meter.get("zipcode"), "premise_county": meter.get("county"),
        "broker_code": _s(rec.get("broker_code")), "broker_name": _s(rec.get("broker_name")),
        "plan_group": rec.get("plan_group") or "C1",
    }


async def add_contract(db: AsyncSession, esi_id: str, cust_id: str, status: str, batch_no,
                       party: dict, t: dict, rec: dict) -> int:
    return await _insert(db, "contract_renewal", {
        "premise_id": esi_id, "cust_id": cust_id, "status": status, "batch_no": str(batch_no),
        "account_type": "standalone", "contract_type": t["contract_type"],
        "contract_rate": str(t["rate"]), "bundled": t["bundled"],
        "contract_start_date": t["start"], "contract_end_date": us_date(t["end"]),
        "plan_id": _s(rec.get("plan_id")), "comm_rate": _s(rec.get("commission")),
        "other_charge": str(t["meter_fee"]),
        "cust_type": t["cust_type"], "master_customer_id": t["master"], "bill_to_id": t["master"],
        "due_days": t["due_days"], "late_fee_pct": t["late_fee_pct"], **t["tax"], **party,
    })


def default_row(esi_id: str, cust_id: str, status: str, batch_no, start: date, party: dict, like: dict) -> dict:
    """The fallback contract: bills only days no other contract covers. Always
    saved with the same billing terms as the contract beside it (`like`), so
    due date, late fee and master account do not change on those days."""
    return {
        "premise_id": esi_id, "cust_id": cust_id, "status": status, "batch_no": str(batch_no),
        "account_type": "default", "contract_type": "Default",
        "contract_rate": str(default_contract_rate()), "other_charge": "0", "bundled": 0,
        "contract_start_date": start,
        "contract_end_date": us_date(add_months(start, 12 * default_contract_years())),
        **{k: like.get(k) for k in ("cust_type", "master_customer_id", "bill_to_id",
                                    "due_days", "late_fee_pct")},
        **{k: like.get(k) or 0 for k in TAX_FLAGS}, **party,
    }


async def add_default_contract(db: AsyncSession, *args) -> int:
    return await _insert(db, "contract_renewal", default_row(*args))


_PARTY_COLS = ("company_name", "cust_first_name", "cust_last_name", "cust_email",
               "billing_address", "billing_city", "billing_state", "billing_zip",
               "premise_address", "premise_address2", "premise_city", "premise_state",
               "premise_zip", "premise_county", "broker_code", "broker_name", "plan_group")


# ── A home for a customer who already has contracts ───────────────────────────

def pick_current(contracts: list[dict]) -> dict:
    """The contract that describes the customer today: a real one before a
    default one, one that has started before a future one, then the latest start."""
    today = date.today()
    return max(contracts, key=lambda c: (not c["_default"], not c["_start"] or c["_start"] <= today,
                                         c["_start"] or date.min, c["serial"]))


def existing_customer_id(contracts: list[dict]) -> Optional[str]:
    """The customer ID already on these contracts, None if there is none."""
    ids = {_s(c["cust_id"]) for c in contracts} - {None}
    if len(ids) > 1:
        raise EnrollmentError("The contracts on this ESI ID have different customer IDs")
    return ids.pop() if ids else None


def existing_home_row(esi_id: str, cur: dict, cust_id: str) -> dict:
    """The active home of a customer who already has contracts; `cur` is the
    contract that describes them today."""
    return {
        "batch_no": EXISTING_BATCH, "esi_id": esi_id, "customer_id": cust_id, "status": "active",
        "contract_type": "Existing",
        "contract_rate": _decimal(cur.get("contract_rate")),
        "contract_start_date": cur["_start"], "contract_end_date": cur["_end"],
        "plan_id1": _s(cur.get("plan_id")), "plan_group": (_s(cur.get("plan_group")) or "")[:20] or None,
        "company_name": cur.get("company_name"), "cust_first_name": cur.get("cust_first_name"),
        "cust_last_name": cur.get("cust_last_name"), "customer_email": cur.get("cust_email"),
        "customer_phone": cur.get("cust_phone1"),
        "billing_address": cur.get("billing_address"), "billing_city": cur.get("billing_city"),
        "billing_state": cur.get("billing_state"), "billing_zip": cur.get("billing_zip"),
        "broker_code": cur.get("broker_code"), "broker_name": cur.get("broker_name"),
        "meter_fee": _decimal(cur.get("other_charge")),
        "due_days": cur.get("due_days"), "late_fee_pct": cur.get("late_fee_pct"),
        "premise_county": cur.get("premise_county"), "bundled": cur.get("bundled") or 0,
        "master_customer_id": _s(cur.get("master_customer_id")), "cust_type": _s(cur.get("cust_type")),
        "bill_mode": bill_mode(cur.get("bill_mode")), **home_tax(cur),
    }


def party_of(contract: dict) -> dict:
    return {k: contract.get(k) for k in _PARTY_COLS}


async def home_from_contracts(db: AsyncSession, esi_id: str, contracts: list[dict], cust_id: str,
                              user: dict, event: str) -> dict:
    """Create the active home for a customer whose contracts were loaded
    without one, put the customer ID on those contracts, and add the default
    contract if it is missing. The caller has checked there is no home yet."""
    cur = pick_current(contracts)
    home = existing_home_row(esi_id, cur, cust_id)
    home["id"] = await _insert(db, "enrollment_masterroll", home)
    await db.execute(text(
        "UPDATE contract_renewal SET cust_id = :c WHERE premise_id = :e"
        " AND status IN ('active', 'pending', 'going_final') AND (cust_id IS NULL OR cust_id = '')"
    ), {"c": cust_id, "e": esi_id})
    if not any(c["_default"] for c in contracts) and cur["_start"]:
        await add_default_contract(db, esi_id, cust_id, "active", EXISTING_BATCH, cur["_start"],
                                   party_of(cur), cur)
    await log(db, user, event, home, None, "active",
              note="Home created for a customer who already had contracts")
    return home


async def _active_home(db: AsyncSession, esi_id: str, homes: list[dict], contracts: list[dict],
                       user: dict) -> Optional[dict]:
    """The meter's active home, created now if its contracts never had one."""
    for h in homes:
        if h["status"] == "active":
            return h
    live = [c for c in contracts if c["status"] == "active"]
    if not live:
        return None
    cust_id = existing_customer_id(live) or (await next_customer_ids(db))[0]
    return await home_from_contracts(db, esi_id, live, cust_id, user, "home_created")


# ── Enroll ────────────────────────────────────────────────────────────────────

async def enroll_new(db: AsyncSession, rec: dict, kind: str, start: Optional[date], batch_no,
                     user: dict, ercot: dict) -> dict:
    """New, Addition or Assignment: a new home, customer ID, default contract
    and contract, all 'pending' until Mark Active. `ercot` = enrol_type,
    priority_code, tdsp_duns, tdsp_name (empty for an internal Assignment)."""
    esi_id = rec["esiid"]
    homes, contracts = await homes_on(db, esi_id), await contracts_on(db, esi_id)
    if any(h["status"] in OPEN for h in homes):
        raise EnrollmentError("Another enrollment for this ESI ID is already pending")
    if kind != "Assignment":
        leaving(homes)
        if contracts:
            old = pick_current(contracts)["broker_code"] or "unknown"
            new = rec.get("broker_code") or "unknown"
            if old == new:
                raise EnrollmentError("Active contract exists (same broker on record)")
            raise EnrollmentError(
                f"Active contract exists under a different broker (on record: {old}, submitted: {new})"
                " -- possible broker conflict, escalate before proceeding")
        if homes:
            raise EnrollmentError(f"This ESI ID already has a customer ({homes[0]['status']})")
    elif any(c["status"] == "pending" for c in contracts):
        raise EnrollmentError("This ESI ID already has a pending contract")
    t = await terms(db, rec, start)
    meter = await meter_facts(db, esi_id)
    party = _party(rec, meter)
    if not meter:
        t["notes"].append("ESI ID is not in the ERCOT ESI ID list: service address and county are blank")
    flags, tax_notes = await tax_flags(db, rec.get("tax_exempt"), party["premise_city"], party["premise_county"])
    t["tax"] = flags or dict.fromkeys(TAX_FLAGS, 0)
    t["notes"] += tax_notes

    cust_id = (await next_customer_ids(db))[0]
    home = {
        "batch_no": str(batch_no), "esi_id": esi_id, "customer_id": cust_id, "status": "pending",
        **ercot, "contract_type": kind, "contract_rate": t["rate"], "contract_term": str(t["months"]),
        "contract_start_date": t["start"], "contract_end_date": t["end"],
        "plan_id1": _s(rec.get("plan_id")), "plan_group": party["plan_group"],
        "company_name": party["company_name"], "cust_first_name": party["cust_first_name"],
        "cust_last_name": party["cust_last_name"], "customer_email": party["cust_email"],
        "billing_address": party["billing_address"], "billing_city": party["billing_city"],
        "billing_state": party["billing_state"], "billing_zip": party["billing_zip"],
        "broker_code": party["broker_code"], "broker_name": party["broker_name"],
        "agent_commission_rate": _decimal(rec.get("commission")), "mills": _decimal(rec.get("mill")),
        "meter_fee": t["meter_fee"], "lmp": int(rec.get("lmp") or 0),
        "confirmation_sid": rec.get("sid"), "bill_to_id": t["master"],
        "bundled": t["bundled"], "due_days": t["due_days"], "late_fee_pct": t["late_fee_pct"],
        "premise_county": party["premise_county"], "master_customer_id": t["master"],
        "cust_type": t["cust_type"], "bill_mode": "print" if rec.get("paper_bill") else "email",
        **home_tax(t["tax"]),
    }
    home["id"] = await _insert(db, "enrollment_masterroll", home)
    # Default first: when both start on the same day, billing reads the terms
    # of the later row, which must be the real contract.
    await add_default_contract(db, esi_id, cust_id, "pending", batch_no, t["start"], party, {
        "cust_type": t["cust_type"], "master_customer_id": t["master"], "bill_to_id": t["master"],
        "due_days": t["due_days"], "late_fee_pct": t["late_fee_pct"], **t["tax"]})
    serial = await add_contract(db, esi_id, cust_id, "pending", batch_no, party, t, rec)
    await log(db, user, "enrolled", home, None, "pending", serial, f"{kind}; {us_date(t['start'])} to {us_date(t['end'])}")
    return {"home": home, "contract_serial": serial, "notes": t["notes"], "terms": t}


async def enroll_existing(db: AsyncSession, rec: dict, kind: str, submitted: Optional[date], batch_no,
                          user: dict, today: Optional[date] = None) -> dict:
    """Renewal or B&E: a new contract under the customer the meter already has."""
    esi_id = rec["esiid"]
    homes, contracts = await homes_on(db, esi_id), await contracts_on(db, esi_id)
    if any(h["status"] in OPEN for h in homes) or any(c["status"] == "pending" for c in contracts):
        raise EnrollmentError("Another enrollment for this ESI ID is already pending")
    if not any(h["status"] == "active" for h in homes):
        leaving(homes)
    live = [c for c in contracts if c["status"] == "active"]
    # After an Assignment the previous customer's ended contracts are still on
    # the meter until their final bill: terms never come from those.
    gone = {h["customer_id"] for h in homes if h["status"] == "going_final"}
    live = [c for c in live if c["cust_id"] not in gone]
    if not live:
        raise EnrollmentError(f"No active contract on this ESI ID, so there is nothing to {'renew' if kind == 'Renewal' else 'blend and extend'}")
    real = [c for c in live if not c["_default"]]
    ends = [c["_end"] for c in real if c["_end"]]
    end = max(ends) if ends else None
    if kind == "Renewal":
        start, reason = resolve_renewal_start_date(today or date.today(), end, submitted)
    else:
        start, reason = resolve_be_start_date(submitted, end, "standalone" if real else "default")
    if reason:
        raise EnrollmentError(f"Start date: {reason}")
    t = await terms(db, rec, start)

    # B&E replaces the rest of the contract it blends; anything else on the
    # new contract's days is an overlap, which billing never allows.
    cut = None
    for c in real:
        if c["_start"] and c["_start"] >= t["end"] or c["_end"] and c["_end"] <= t["start"]:
            continue
        if kind == "B&E" and cut is None and c["_start"] and c["_start"] < t["start"]:
            cut = c
            continue
        raise EnrollmentError(f"The new contract ({us_date(t['start'])} to {us_date(t['end'])}) would cover the "
                              f"same days as contract {c['serial']} ({_span(c)})")
    # Checked before the first write: _active_home may need these IDs.
    if not any(h["status"] == "active" for h in homes):
        existing_customer_id(live)

    home = await _active_home(db, esi_id, homes, contracts, user)
    await db.execute(text(
        "UPDATE contract_renewal SET cust_id = :c WHERE premise_id = :e AND status = 'active'"
        " AND (cust_id IS NULL OR cust_id = '')"), {"c": home["customer_id"], "e": esi_id})
    if cut:
        await db.execute(text("UPDATE contract_renewal SET contract_end_date = :d WHERE serial = :s"),
                         {"d": us_date(t["start"]), "s": cut["serial"]})
        await log(db, user, "contract_ended", home, "active", "active", cut["serial"],
                  f"End date {us_date(cut['_end']) if cut['_end'] else 'blank'} changed to {us_date(t['start'])} (B&E)",
                  rec.get("sid"), str(batch_no))

    party = _party(rec, {})
    base = pick_current(live)
    # The meter and the customer do not change on a renewal: keep the service
    # address, tax exemptions, account type and master account on record.
    for k in ("premise_address", "premise_address2", "premise_city", "premise_state", "premise_zip", "premise_county"):
        party[k] = base.get(k)
    if not party["premise_county"]:
        party["premise_county"] = (await meter_facts(db, esi_id)).get("county")
    if not t["master"]:
        t["cust_type"] = _s(base.get("cust_type")) or "StandAlone"
        t["master"] = _s(base.get("master_customer_id")) or _s(base.get("bill_to_id"))
        if t["master"] and t["cust_type"].lower() == "sub" and rec.get("due_days") is None:
            due = await master_due_days(db, t["master"])
            t["due_days"] = due if due is not None else t["due_days"]
    # An exemption on the new confirmation is set; "none" or no answer keeps
    # what is on record, with a note if the two do not agree.
    flags, tax_notes = await tax_flags(db, rec.get("tax_exempt"), party["premise_city"], party["premise_county"])
    on_record = {k: base.get(k) or 0 for k in TAX_FLAGS}
    if flags and any(flags.values()):
        t["tax"] = flags
    else:
        t["tax"] = on_record
        if flags and any((_decimal(v) or 0) > 0 for v in on_record.values()):
            tax_notes.append("The confirmation says not tax exempt, but the customer has exemptions on record: "
                             "they are kept, check them")
    t["notes"] += tax_notes
    # A meter whose default contract was never created gets it now (default
    # before contract, see enroll_new).
    r = await db.execute(text(
        "SELECT 1 FROM contract_renewal WHERE premise_id = :e AND cust_id = :c"
        " AND account_type = 'default' AND status = 'active' LIMIT 1"),
        {"e": esi_id, "c": home["customer_id"]})
    if not r.first():
        await add_default_contract(db, esi_id, home["customer_id"], "active", batch_no, t["start"], party, {
            **t["tax"], "cust_type": t["cust_type"],
            "master_customer_id": t["master"], "bill_to_id": t["master"],
            "due_days": t["due_days"], "late_fee_pct": t["late_fee_pct"]})
    serial = await add_contract(db, esi_id, home["customer_id"], "active", batch_no, party, t, rec)
    await log(db, user, "contract_added", home, "active", "active", serial,
              f"{kind}; {us_date(t['start'])} to {us_date(t['end'])}", rec.get("sid"), str(batch_no))
    return {"home": home, "contract_serial": serial, "notes": t["notes"], "terms": t}


# ── Status changes ────────────────────────────────────────────────────────────

async def _home_by_customer(db: AsyncSession, customer_id: str) -> dict:
    r = await db.execute(text(
        "SELECT * FROM enrollment_masterroll WHERE customer_id = :c ORDER BY id DESC LIMIT 1 FOR UPDATE"),
        {"c": customer_id})
    m = r.mappings().first()
    if not m:
        raise LookupError("Customer not found")
    return dict(m)


async def _set_home(db: AsyncSession, user: dict, home: dict, status: str, event: str, note=None):
    await db.execute(text("UPDATE enrollment_masterroll SET status = :s WHERE id = :id"),
                     {"s": status, "id": home["id"]})
    await log(db, user, event, home, home["status"], status, note=note)


async def activate(db: AsyncSession, customer_id: str, user: dict,
                   service_start: Optional[date] = None) -> dict:
    """Service has started: home and contracts become active together. For an
    Assignment the previous customer becomes 'going_final' and their contracts
    end on the day the new one starts. `service_start` is the day ERCOT gave;
    without it, the first day of the contract."""
    home = await _home_by_customer(db, customer_id)
    if home["status"] not in OPEN:
        raise EnrollmentError(f"Customer is already {home['status']}, cannot activate again")
    esi_id = home["esi_id"]
    homes, contracts = await homes_on(db, esi_id), await contracts_on(db, esi_id)
    mine = [c for c in contracts if c["cust_id"] == customer_id and c["status"] == "pending"]
    if not any(not c["_default"] for c in mine):
        raise EnrollmentError("This enrollment has no pending contract. Cancel it and enroll again")
    start = min(c["_start"] for c in mine)
    others = [c for c in contracts if c["cust_id"] != customer_id]
    old = next((h for h in homes if h["status"] == "active"), None)
    if old or others:
        if home.get("contract_type") != "Assignment":
            raise EnrollmentError("This ESI ID already has an active customer")
        if any(h["status"] == "going_final" for h in homes):
            raise EnrollmentError("An earlier customer on this ESI ID is still going final")
        live = [c for c in others if c["status"] == "active"]
        if not old and live:
            existing_customer_id(live)
            old = await _active_home(db, esi_id, homes, live, user)
            others = [c for c in await contracts_on(db, esi_id) if c["cust_id"] != customer_id]
        if old:
            await db.execute(text("UPDATE enrollment_masterroll SET service_end = :d WHERE id = :id"),
                             {"d": start, "id": old["id"]})
            await _set_home(db, user, old, "going_final", "going_final",
                            f"Meter assigned to customer {customer_id} from {us_date(start)}")
        for c in others:
            if c["_end"] and c["_end"] <= start:
                continue
            never_started = bool(c["_start"] and c["_start"] >= start)
            await db.execute(text(
                "UPDATE contract_renewal SET contract_end_date = :d, status = :st WHERE serial = :s"),
                {"d": us_date(start) if not never_started else c["contract_end_date"],
                 "st": "cancelled" if never_started else c["status"], "s": c["serial"]})
            await log(db, user, "contract_cancelled" if never_started else "contract_ended",
                      old or home, c["status"], "cancelled" if never_started else c["status"], c["serial"],
                      f"Was {_span(c)}; meter assigned from {us_date(start)}")
    await db.execute(text(
        "UPDATE contract_renewal SET status = 'active' WHERE premise_id = :e AND cust_id = :c AND status = 'pending'"),
        {"e": esi_id, "c": customer_id})
    began = service_start or start
    await db.execute(text("UPDATE enrollment_masterroll SET service_start = :d WHERE id = :id"),
                     {"d": began, "id": home["id"]})
    note = f"Service started {us_date(began)}"
    if began != start:
        note += f"; the contract starts {us_date(start)}"
    await _set_home(db, user, home, "active", "activated", note)
    return {"customer_id": customer_id, "esi_id": esi_id, "going_final": old["customer_id"] if old else None,
            "note": note}


async def cancel(db: AsyncSession, customer_id: str, user: dict, note: str = "",
                 status: str = "cancelled") -> dict:
    """Cancel an enrollment that is not active yet, with its contracts.
    `status` 'rejected' = ERCOT turned it down."""
    home = await _home_by_customer(db, customer_id)
    if home["status"] not in OPEN:
        raise EnrollmentError(f"Customer is {home['status']}; only a pending enrollment can be cancelled")
    await db.execute(text(
        "UPDATE contract_renewal SET status = 'cancelled'"
        " WHERE premise_id = :e AND cust_id = :c AND status = 'pending'"),
        {"e": home["esi_id"], "c": customer_id})
    await _set_home(db, user, home, status, status, note)
    return {"customer_id": customer_id, "esi_id": home["esi_id"]}


async def submit_batch(db: AsyncSession, batch_no: str, user: dict) -> int:
    r = await db.execute(text(
        "SELECT * FROM enrollment_masterroll WHERE batch_no = :b AND status = 'pending' FOR UPDATE"),
        {"b": batch_no})
    rows = [dict(m) for m in r.mappings().all()]
    for home in rows:
        await _set_home(db, user, home, "submitted", "submitted")
    return len(rows)


async def already_enrolled(db: AsyncSession, sid: int) -> set[str]:
    """ESI IDs this confirmation already enrolled, not counting cancelled ones."""
    r = await db.execute(text("""
        SELECT DISTINCT h.esi_id
        FROM enrollment_history h
        JOIN contract_renewal c ON c.serial = h.contract_serial
        WHERE h.confirmation_sid = :s AND h.event IN ('enrolled', 'contract_added')
          AND c.status <> 'cancelled'
    """), {"s": sid})
    return {x[0] for x in r.all()}
