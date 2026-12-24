"""Before-billing exceptions for Billing Review's Ready to generate list.

The old system's list, as the user gave it (2026-12-24). Each check is worked
out for many periods at once: one query per kind of data, not one per period.
These are filters only. None of them stops Generate except no_contract
(routers/billing_engine.py _CANT_GENERATE); "next service already billed" is a
flag for now (user: "flag for now, block we will decide later").
"""
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.billing_engine import _parse_date
from utils.zone_mapping import weather_to_load

USAGE_VARIATION = "usage_variation_over_20pct"
RATED_USAGE_DIFFERS = "usage_and_rated_usage_differ"
NOT_RATED = "not_rated"
MISSING_810_RATES = "missing_idr_usage_rates"
DUPLICATE_TRANSACTIONS = "duplicate_transactions"
ZERO_USAGE = "zero_usage"
NEXT_ALREADY_BILLED = "next_service_already_billed"
NO_CONTRACT = "no_contract_available"
CONTRACT_STARTS_LATE = "contract_starts_after_service_start"
CONTRACT_ENDS_EARLY = "contract_ends_before_service_end"
NEW_CONTRACT = "new_contract_starts"
DEFAULT_CONTRACT = "default_contract_used"
INACTIVE = "inactive_account"
NOT_YET_ACTIVE = "customer_not_yet_active"
FINAL_NOT_GOING_FINAL = "final_867_home_not_going_final"
GOING_FINAL_REGULAR = "going_final_with_regular_867"
MISSING_PROFILE_ZONE = "missing_load_profile_or_zone"
GOING_FINAL_NO_END = "going_final_home_has_no_end_date"
MISSING_MCPE = "missing_mcpe_rates"
PARTIAL_MCPE = "missing_partial_mcpe_rates"
START_NOT_ALIGNED = "service_start_not_customer_start"
END_NOT_ALIGNED = "service_end_not_customer_end"

# Kept open until the user explains them or the data exists (2026-12-24).
# They show on the screen as filters with nothing in them yet.
OPEN = (
    "previous_service_usage_will_be_billed",
    "previous_autopay_not_drafted",        # filled once the payments module is done
    "usage_not_processed",                 # 867 in but its usage can't be read; reprocess/restage
    "service_cycle_id_mismatch",
    "missing_settlement_charges",          # from the 810
    "master_sub_setup_mismatch",
    "master_sub_not_same_date",            # user to confirm "date"
    "interval_usage_not_loaded",           # TDSP / SMT interval data, to be built
    "previous_t0_charges_will_be_billed",
)

_ACTIVE = ("active", "going_final")


def load_zone(load_profile) -> Optional[str]:
    """Congestion (load) zone of a load profile, e.g. BUSLOLF_NCENT_IDR_WS_NOTOU -> LZ_NORTH:
    the second part is the weather zone, mapped to its load zone (user, 2026-12-24).
    None if blank or the weather zone isn't known."""
    parts = (load_profile or "").strip().upper().split("_")
    lz = weather_to_load(parts[1]) if len(parts) > 1 else None
    return f"LZ_{lz}" if lz else None
_NOT_YET = ("pending", "submitted")


def _d(v) -> Optional[date]:
    if v is None or isinstance(v, date):
        return v
    return _parse_date(str(v))


def _blank(v) -> bool:
    return v is None or str(v).strip() == ""


def _zero(v) -> bool:
    return v is None or Decimal(str(v)) == 0


async def _fetch(db, sql, **params):
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, list):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return (await db.execute(stmt, params)).mappings().fetchall()


async def exceptions_for(db: AsyncSession, periods: list[dict]) -> dict[int, list[str]]:
    """periods: dicts with id, esi_id, service_start, service_end, usage_kwh,
    has_810, purpose (of the 867), first_bill, final_bill. Returns the extra
    exceptions of each period, by period id."""
    if not periods:
        return {}
    ids = [p["id"] for p in periods]
    esis = sorted({p["esi_id"] for p in periods})

    homes: dict = {}
    for h in await _fetch(db, """SELECT esi_id, status, load_profile, service_start, service_end
                                 FROM enrollment_masterroll WHERE esi_id IN :esis""", esis=esis):
        homes.setdefault(h["esi_id"], []).append(h)

    contracts: dict = {}
    for c in await _fetch(db, """SELECT premise_id, account_type, contract_type, load_profile, contract_start_date, contract_end_date
                                 FROM contract_renewal
                                 WHERE premise_id IN :esis AND status = 'active'""", esis=esis):
        contracts.setdefault(c["premise_id"], []).append(c)

    lines: dict = {}
    for li in await _fetch(db, """SELECT billing_period_id, charge_unit, charge_quantity, charge_rate
                                  FROM edi_810_line_items
                                  WHERE billing_period_id IN :ids AND status <> 'cancelled'""", ids=ids):
        lines.setdefault(li["billing_period_id"], []).append(li)

    # Every period of these ESI IDs, for the previous period's usage and later bills.
    history: dict = {}
    for h in await _fetch(db, """SELECT id, esi_id, service_start, service_end, usage_kwh, status
                                 FROM billing_periods
                                 WHERE esi_id IN :esis AND status <> 'cancelled'""", esis=esis):
        history.setdefault(h["esi_id"], []).append(h)

    # A resent 867 for a period already in force is dropped at upload (ingest_867,
    # "skipped_duplicate"), so only the 810 can come in twice here.
    dup_810 = {(r["esi_id"], r["service_start"], r["service_end"]) for r in await _fetch(db, """
        SELECT esi_id, service_start, service_end FROM edi_810_line_items
        WHERE esi_id IN :esis AND status <> 'cancelled'
        GROUP BY esi_id, service_start, service_end
        HAVING COUNT(DISTINCT document_tracking_number) > 1""", esis=esis)}

    out: dict = {}
    mcpe_needed: list = []
    for p in periods:
        exc: list[str] = []
        esi, start, end = p["esi_id"], _d(p["service_start"]), _d(p["service_end"])
        usage = p["usage_kwh"]

        # Usage: previous period (the latest one ending on or before this one starts).
        prev = [h for h in history.get(esi, []) if h["id"] != p["id"] and _d(h["service_end"]) <= start]
        if prev and usage is not None:
            pu = max(prev, key=lambda h: (_d(h["service_end"]), h["id"]))["usage_kwh"]
            if pu is not None and (Decimal(str(pu)) == 0 and Decimal(str(usage)) != 0
                                   or pu and abs(Decimal(str(usage)) - Decimal(str(pu))) > Decimal("0.2") * abs(Decimal(str(pu)))):
                exc.append(USAGE_VARIATION)
        if usage is not None and Decimal(str(usage)) == 0:
            exc.append(ZERO_USAGE)

        # 810 (rated usage = the 810's kWh lines; rates in its charge lines).
        ls = lines.get(p["id"], [])
        if p["has_810"] and ls:
            kh = [l for l in ls if (l["charge_unit"] or "").upper() == "KH" and not _zero(l["charge_quantity"])]
            if not kh and all(_zero(l["charge_rate"]) for l in ls):
                exc.append(NOT_RATED)
            else:
                if usage is not None and any(Decimal(str(l["charge_quantity"])) != Decimal(str(usage)) for l in kh):
                    exc.append(RATED_USAGE_DIFFERS)
                if any(not _zero(l["charge_quantity"]) and _zero(l["charge_rate"]) for l in ls):
                    exc.append(MISSING_810_RATES)
        key = (esi, p["service_start"], p["service_end"])
        if key in dup_810:
            exc.append(DUPLICATE_TRANSACTIONS)

        if any(h["status"] == "invoiced" and _d(h["service_start"]) > start for h in history.get(esi, [])):
            exc.append(NEXT_ALREADY_BILLED)

        # Contracts (active ones on the ESI ID; the default one only fills gaps).
        cs = contracts.get(esi, [])
        if not cs:
            exc.append(NO_CONTRACT)
        else:
            regular = [(_d(c["contract_start_date"]), _d(c["contract_end_date"])) for c in cs
                       if (c["account_type"] or "").lower() != "default"]
            regular = [(a, b) for a, b in regular if a and a < end and (b is None or b > start)]
            has_default = any((c["account_type"] or "").lower() == "default" for c in cs)
            if regular:
                if min(a for a, _ in regular) > start:
                    exc.append(CONTRACT_STARTS_LATE)
                ends = [b for _, b in regular]
                if None not in ends and max(ends) < end:
                    exc.append(CONTRACT_ENDS_EARLY)
                if any(start < a <= end for a, _ in regular):
                    exc.append(NEW_CONTRACT)
            if has_default and _uncovered(regular, start, end):
                exc.append(DEFAULT_CONTRACT)
            # LMP (MCPE) contract on any day of the period: its zone's prices are checked below.
            lmp = [c for c in cs if (c["contract_type"] or "").upper() == "LMP"
                   and _d(c["contract_start_date"]) and _d(c["contract_start_date"]) < end
                   and (_d(c["contract_end_date"]) is None or _d(c["contract_end_date"]) > start)]
            if lmp:
                profile = next((h["load_profile"] for h in homes.get(esi, []) if h["status"] in _ACTIVE
                                and not _blank(h["load_profile"])), None) or lmp[0]["load_profile"]
                mcpe_needed.append((p["id"], load_zone(profile), start, end))

        # Enrollment home.
        hs = homes.get(esi, [])
        live = [h for h in hs if h["status"] in _ACTIVE]
        if not live:
            exc.append(NOT_YET_ACTIVE if any(h["status"] in _NOT_YET for h in hs) else INACTIVE)
        going = any(h["status"] == "going_final" for h in hs)
        if p["purpose"] == "ORIGINAL_FINAL" and not going:
            exc.append(FINAL_NOT_GOING_FINAL)
        if going and p["purpose"] == "ORIGINAL":
            exc.append(GOING_FINAL_REGULAR)
        # Going-final home next to an active one, with no service end saved:
        # taken as still running when picking the home, so flagged (user, 2026-12-24).
        if (sorted(h["status"] for h in live) == ["active", "going_final"]
                and any(h["status"] == "going_final" and h["service_end"] is None for h in live)):
            exc.append(GOING_FINAL_NO_END)
        # Load profile blank, or its zone (second part) isn't a known weather zone.
        if any(load_zone(h["load_profile"]) is None for h in live):
            exc.append(MISSING_PROFILE_ZONE)
        # Checked on the first bill and the final bill only (user, 2026-12-24).
        if p["first_bill"] and any(_d(h["service_start"]) and _d(h["service_start"]) != start for h in live):
            exc.append(START_NOT_ALIGNED)
        if p["final_bill"] and any(_d(h["service_end"]) and _d(h["service_end"]) != end for h in live):
            exc.append(END_NOT_ALIGNED)

        out[p["id"]] = exc

    if mcpe_needed:
        priced = await _priced_days(db, mcpe_needed)
        for bp_id, zone, start, end in mcpe_needed:
            days = {date.fromordinal(o) for o in range(start.toordinal(), end.toordinal() + 1)}
            have = days & priced.get(zone, set())
            if not have:
                out[bp_id].append(MISSING_MCPE)
            elif have != days:
                out[bp_id].append(PARTIAL_MCPE)
    return out


async def _priced_days(db, needed: list) -> dict:
    """Days that have both a real-time (RTM) and a day-ahead (DAM) price, by load zone."""
    zones = sorted({z for _, z, _, _ in needed if z})
    if not zones:
        return {}
    lo = min(s for _, z, s, _ in needed if z)
    hi = max(e for _, z, _, e in needed if z)
    by: dict = {}
    for t in ("ercot_rtm_settlement_prices", "ercot_dam_settlement_prices"):
        got: dict = {}
        for r in await _fetch(db, f"""SELECT DISTINCT settlement_point, operating_date FROM {t}
                                      WHERE settlement_point IN :zones
                                        AND operating_date BETWEEN :lo AND :hi""",
                              zones=zones, lo=lo, hi=hi):
            got.setdefault(r["settlement_point"], set()).add(_d(r["operating_date"]))
        by[t] = got
    return {z: by["ercot_rtm_settlement_prices"].get(z, set()) & by["ercot_dam_settlement_prices"].get(z, set())
            for z in zones}


def _uncovered(spans: list, start: date, end: date) -> bool:
    """True if any day of [start, end) has no regular contract."""
    cur = start
    for a, b in sorted(spans):
        if a > cur:
            return True
        cur = max(cur, b or end)
        if cur >= end:
            return False
    return cur < end
