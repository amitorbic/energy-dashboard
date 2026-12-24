"""Give a home and customer ID to customers whose contracts came without one
(existing customers, or a new company's customers loaded into the system).

plan() reads and checks, saving nothing; load() saves what the trial run
showed, and refuses if the data changed since. Works on whole tables at once:
a company can have tens of thousands of meters.
"""
from collections import Counter, defaultdict
from datetime import date

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import enrollment_core as core
from controllers.enrollment_core import EnrollmentError

MAX_LISTED = 500


def _blocker(contracts: list[dict]) -> str:
    """Why this ESI ID cannot be loaded, or ''."""
    try:
        core.existing_customer_id(contracts)
    except EnrollmentError as e:
        return str(e)
    real = sorted((c for c in contracts if not c["_default"]), key=lambda c: c["_start"] or date.min)
    if not real:
        return "Only a default contract, no real contract"
    if any(not c["_start"] for c in contracts):
        return "A contract has no start date"
    if any((a["_end"] or date.max) > b["_start"] for a, b in zip(real, real[1:])):
        return "Two active contracts cover the same days"
    return ""


async def _counties(db: AsyncSession, esi_ids: list[str]) -> dict:
    """County per ESI ID, looked up in blocks (the list has 13 million rows)."""
    out = {}
    q = text("SELECT esi_id, county FROM esi_id_master WHERE esi_id IN :ids").bindparams(
        bindparam("ids", expanding=True))
    for i in range(0, len(esi_ids), 1000):
        out.update((await db.execute(q, {"ids": esi_ids[i:i + 1000]})).all())
    return out


async def plan(db: AsyncSession, today: date | None = None) -> dict:
    today = today or date.today()
    r = await db.execute(text("SELECT * FROM contract_renewal WHERE status = 'active' ORDER BY serial"))
    by_esi = defaultdict(list)
    no_esi = 0
    for m in r.mappings():
        c = core.read_contract(m)
        esi = (c["premise_id"] or "").strip()
        if esi:
            by_esi[esi].append(c)
        else:
            no_esi += 1
    r = await db.execute(text("SELECT esi_id, customer_id FROM enrollment_masterroll"
                              " WHERE status IN ('pending', 'submitted', 'active', 'going_final')"))
    homes = r.all()
    have, home_ids = {h[0] for h in homes}, {h[1] for h in homes}

    todo, blocked, warn = [], [], Counter()
    used = Counter(cid for cs in by_esi.values()
                   for cid in {(c["cust_id"] or "").strip() for c in cs} if cid)
    counties = await _counties(db, [e for e, cs in by_esi.items()
                                    if e not in have and any(not c["premise_county"] for c in cs)])
    for esi, cs in by_esi.items():
        if esi in have:
            continue
        reason = _blocker(cs)
        cid = None if reason else core.existing_customer_id(cs)
        if cid and (used[cid] > 1 or cid in home_ids):
            reason = "The same customer ID is on more than one ESI ID"
        if reason:
            blocked.append({"esi_id": esi, "reason": reason})
            continue
        cur = core.pick_current(cs)
        real = [c for c in cs if not c["_default"]]
        for c in cs:
            c["premise_county"] = c["premise_county"] or counties.get(esi)
        ended = all(c["_end"] and c["_end"] <= today for c in real)
        warn["ended"] += ended
        warn["no_rate"] += not core._decimal(cur["contract_rate"])
        warn["no_end_date"] += any(not c["_end"] for c in real)
        warn["no_county"] += not cur["premise_county"]
        warn["sub_without_master"] += ((cur["cust_type"] or "").lower() == "sub"
                                       and not (cur["master_customer_id"] or cur["bill_to_id"]))
        warn["unknown_bill_mode"] += core.bill_mode(cur.get("bill_mode")) not in core.BILL_MODES
        todo.append({"esi_id": esi, "cust_id": cid, "cur": cur,
                     "needs_default": not any(c["_default"] for c in cs)})
    return {"todo": todo, "blocked": blocked, "warnings": dict(warn), "no_esi": no_esi,
            "already": sum(e in have for e in by_esi), "meters": len(by_esi)}


def report(p: dict) -> dict:
    todo = p["todo"]
    return {
        "meters": p["meters"], "already_enrolled": p["already"], "contracts_without_esi": p["no_esi"],
        "to_create": len(todo),
        "new_customer_ids": sum(not t["cust_id"] for t in todo),
        "kept_customer_ids": sum(bool(t["cust_id"]) for t in todo),
        "default_contracts": sum(t["needs_default"] for t in todo),
        "default_rate": str(core.default_contract_rate()), "default_years": core.default_contract_years(),
        "warnings": p["warnings"], "blocked": len(p["blocked"]),
        "blocked_reasons": dict(Counter(b["reason"] for b in p["blocked"])),
        "blocked_list": p["blocked"][:MAX_LISTED],
    }


async def _insert_many(db: AsyncSession, table: str, rows: list[dict]):
    if not rows:
        return
    cols = list(rows[0])
    q = text(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})")
    for i in range(0, len(rows), 500):
        await db.execute(q, rows[i:i + 500])


async def load(db: AsyncSession, expected: int, user: dict) -> dict:
    # Taking the customer ID counter first makes a second load wait for this one.
    await core.next_customer_ids(db, 0)
    p = await plan(db)
    todo = p["todo"]
    if len(todo) != expected:
        raise EnrollmentError(f"The data changed since the check: {expected} customers then, {len(todo)} now. "
                              "Check again before loading")
    if not todo:
        raise EnrollmentError("There is nobody to load")
    new_ids = iter(await core.next_customer_ids(db, sum(not t["cust_id"] for t in todo)))
    last = (await db.execute(text("SELECT COALESCE(MAX(id), 0) FROM enrollment_masterroll"))).scalar()
    homes, defaults = [], []
    for t in todo:
        cid, cur = t["cust_id"] or next(new_ids), t["cur"]
        homes.append(core.existing_home_row(t["esi_id"], cur, cid))
        if t["needs_default"]:
            defaults.append(core.default_row(t["esi_id"], cid, "active", core.EXISTING_BATCH,
                                             cur["_start"], core.party_of(cur), cur))
    await _insert_many(db, "enrollment_masterroll", homes)
    only_new = "m.id > :last AND m.batch_no = :b"
    args = {"last": last, "b": core.EXISTING_BATCH}
    await db.execute(text(f"""
        UPDATE contract_renewal c JOIN enrollment_masterroll m ON m.esi_id = c.premise_id
        SET c.cust_id = COALESCE(NULLIF(c.cust_id, ''), m.customer_id),
            c.premise_county = COALESCE(NULLIF(c.premise_county, ''), m.premise_county)
        WHERE {only_new} AND c.status = 'active'
          AND (c.cust_id IS NULL OR c.cust_id = '' OR c.premise_county IS NULL OR c.premise_county = '')
    """), args)
    await _insert_many(db, "contract_renewal", defaults)
    uid, name = core.actor(user)
    await db.execute(text(f"""
        INSERT INTO enrollment_history (masterroll_id, esi_id, customer_id, batch_no, event, to_status,
                                        note, done_by_id, done_by)
        SELECT m.id, m.esi_id, m.customer_id, m.batch_no, 'home_loaded', 'active',
               'Existing customer loaded', :uid, :name
        FROM enrollment_masterroll m WHERE {only_new}
    """), {**args, "uid": uid[:50], "name": name[:200]})
    return {"created": len(homes), "default_contracts": len(defaults), "blocked": len(p["blocked"])}
