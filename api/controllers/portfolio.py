from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional
import sqlalchemy as sa
from utils.unsynced_contracts import get_unsynced_summary
from utils.company_shape import LEVEL_MAX_AGE
from utils.delivery_hours import hour_in_block as _hour_in_block, load_full_holidays, signed
from utils.zone_mapping import (
    weather_to_load,
    get_zone_mapping_from_db,
    get_load_zones,
    ALL_LOCATIONS,
)


def extract_zone(load_profile: str) -> str:
    """Extract zone from load profile string e.g. BUSLOLF_COAST_IDR → COAST"""
    if not load_profile:
        return "UNKNOWN"
    parts = load_profile.split("_")
    return parts[1] if len(parts) > 1 else "UNKNOWN"


async def get_portfolio_summary(db: AsyncSession):
    # status 'future' (type Future, start date after today) is not yet a customer: it is left
    # out of total_customers, first/last expiry and zones_count and reported separately as
    # future_customers. The contract-type counts (fixed ... unknown_contracts) feed the
    # Contract Mix card and deliberately keep counting every row by type.
    result = await db.execute(text("""
    SELECT
        SUM(CASE WHEN CONVERT(status        USING utf8mb4) <> 'future' THEN 1 ELSE 0 END) as total_customers,
        SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'active'  THEN 1 ELSE 0 END) as active,
        SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'expired' THEN 1 ELSE 0 END) as expired,
        SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'future'  THEN 1 ELSE 0 END) as future,
        SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'future'  THEN 1 ELSE 0 END) as future_customers,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Fix'     THEN 1 ELSE 0 END) as fixed,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Future'  THEN 1 ELSE 0 END) as future_contracts,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'LMP'     THEN 1 ELSE 0 END) as lmp,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MTM'     THEN 1 ELSE 0 END) as mtm,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MCP'     THEN 1 ELSE 0 END) as mcp,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MCP2'    THEN 1 ELSE 0 END) as mcp2,
        SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Unknown' THEN 1 ELSE 0 END) as unknown_contracts,
        MIN(CASE WHEN CONVERT(status USING utf8mb4) <> 'future' AND contract_end_date >= CURDATE()
                 THEN contract_end_date END)                                               as earliest_end,
        MAX(CASE WHEN CONVERT(status USING utf8mb4) <> 'future' THEN contract_end_date END) as latest_end,
        COUNT(DISTINCT CASE WHEN CONVERT(status USING utf8mb4) <> 'future' THEN zone END)  as zones_count
    FROM portfolio_view
    """))
    row = result.mappings().fetchone()
    summary = dict(row) if row else {}
    summary["unsynced_contracts"] = await get_unsynced_summary(db)
    return summary


async def get_portfolio_by_zone(db: AsyncSession):
    # Same rule as get_portfolio_summary: status 'future' is not counted in customers, usage
    # or the expiry dates; it is reported as future_customers. The zone row is kept so a zone
    # that so far only has future contracts still shows its future_customers.
    result = await db.execute(text("""
        SELECT
            zone,
            SUM(CASE WHEN CONVERT(status        USING utf8mb4) <> 'future' THEN 1 ELSE 0 END) as customers,
            SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'active'  THEN 1 ELSE 0 END) as active,
            SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'expired' THEN 1 ELSE 0 END) as expired,
            SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'future'  THEN 1 ELSE 0 END) as future,
            SUM(CASE WHEN CONVERT(status        USING utf8mb4) = 'future'  THEN 1 ELSE 0 END) as future_customers,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Fix'     THEN 1 ELSE 0 END) as fixed,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Future'  THEN 1 ELSE 0 END) as future_contracts,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'LMP'     THEN 1 ELSE 0 END) as lmp,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MTM'     THEN 1 ELSE 0 END) as mtm,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MCP'     THEN 1 ELSE 0 END) as mcp,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'MCP2'    THEN 1 ELSE 0 END) as mcp2,
            SUM(CASE WHEN CONVERT(contract_type USING utf8mb4) = 'Unknown' THEN 1 ELSE 0 END) as unknown_contracts,
            SUM(CASE WHEN CONVERT(status USING utf8mb4) <> 'future'
                     THEN CAST(REPLACE(REPLACE(COALESCE(usage_kwh,'0'),'$',''),',','')
                               AS DECIMAL(12,4)) ELSE 0 END)                  as total_usage_kwh,
            MIN(CASE WHEN CONVERT(status USING utf8mb4) <> 'future' THEN contract_end_date END) as earliest_end,
            MAX(CASE WHEN CONVERT(status USING utf8mb4) <> 'future' THEN contract_end_date END) as latest_end
        FROM portfolio_view
        WHERE CONVERT(zone USING utf8mb4) != 'UNKNOWN'
        GROUP BY zone
        ORDER BY customers DESC
    """))
    return [dict(row) for row in result.mappings()]


async def get_portfolio_customers(
    db: AsyncSession,
    zone: str = None,
    contract_type: str = None,
    status: str = "active",
    search: str = None,
    page: int = 1,
    limit: int = 50,
):
    conditions = []
    params = {}

    if status:
        conditions.append("status = :status")
        params["status"] = status

    if zone:
        conditions.append("zone = :zone")
        params["zone"] = zone

    if contract_type:
        conditions.append("contract_type = :contract_type")
        params["contract_type"] = contract_type

    if search:
        conditions.append("""
            (company_name LIKE :search
            OR CAST(premise_id AS CHAR) LIKE :search
            OR cust_id LIKE :search)
        """)
        params["search"] = f"%{search}%"

    where = "WHERE " + " AND ".join(conditions) if conditions else ""

    # Total count
    count_result = await db.execute(
        text(f"SELECT COUNT(*) as total FROM portfolio_view {where}"), params
    )
    total = count_result.scalar()

    # Paginated data
    offset = (page - 1) * limit
    params["limit"] = limit
    params["offset"] = offset

    result = await db.execute(
        text(f"""
        SELECT
            cust_id,
            company_name,
            CAST(premise_id AS CHAR)  as premise_id,
            zone,
            load_profile,
            contract_type,
            contract_rate,
            contract_end_date,
            usage_kwh,
            broker_code,
            status
        FROM portfolio_view
        {where}
        ORDER BY contract_end_date ASC
        LIMIT :limit OFFSET :offset
    """),
        params,
    )

    return {
        "total": total,
        "page": page,
        "limit": limit,
        "pages": (total + limit - 1) // limit,
        "data": [dict(row) for row in result.mappings()],
    }


async def get_open_position(
    db: AsyncSession,
    zone: str = None,
    granularity: str = "monthly",
):
    """
    Open position = estimated MW load through each contract end date
    Groups by month showing how much load expires each period
    """
    zone_filter = "AND zone = :zone" if zone else ""
    params = {}
    if zone:
        params["zone"] = zone

    if granularity == "monthly":
        result = await db.execute(
            text(f"""
            SELECT
                DATE_FORMAT(contract_end_date, '%Y-%m') as period,
                zone,
                COUNT(*)                                as customers_expiring,
                SUM(CAST(REPLACE(REPLACE(usage_kwh, '$', ''), ',', '')
                    AS DECIMAL(12,4))) / 1000           as estimated_mw,
                contract_type
            FROM portfolio_view
            WHERE CONVERT(status USING utf8mb4) = 'active'
            AND contract_end_date >= CURDATE()
            {zone_filter}
            GROUP BY DATE_FORMAT(contract_end_date, '%Y-%m'), zone, contract_type
            ORDER BY period, zone
        """),
            params,
        )

    elif granularity == "yearly":
        result = await db.execute(
            text(f"""
            SELECT
                YEAR(contract_end_date)                 as period,
                zone,
                COUNT(*)                                as customers_expiring,
                SUM(CAST(REPLACE(REPLACE(usage_kwh, '$', ''), ',', '')
                    AS DECIMAL(12,4))) / 1000           as estimated_mw,
                contract_type
            FROM portfolio_view
            WHERE CONVERT(status USING utf8mb4) = 'active'
            AND contract_end_date >= CURDATE()
            {zone_filter}
            GROUP BY YEAR(contract_end_date), zone, contract_type
            ORDER BY period, zone
        """),
            params,
        )

    else:  # weekly
        result = await db.execute(
            text(f"""
            SELECT
                DATE_FORMAT(contract_end_date, '%Y-%u') as period,
                zone,
                COUNT(*)                                as customers_expiring,
                SUM(CAST(REPLACE(REPLACE(usage_kwh, '$', ''), ',', '')
                    AS DECIMAL(12,4))) / 1000           as estimated_mw,
                contract_type
            FROM portfolio_view
            WHERE CONVERT(status USING utf8mb4) = 'active'
            AND contract_end_date >= CURDATE()
            {zone_filter}
            GROUP BY DATE_FORMAT(contract_end_date, '%Y-%u'), zone, contract_type
            ORDER BY period, zone
        """),
            params,
        )

    rows = [dict(row) for row in result.mappings()]

    # Also return cumulative active position (load that stays on books)
    cumulative = await db.execute(
        text(f"""
        SELECT
            zone,
            COUNT(*)                                    as total_active,
            SUM(CAST(REPLACE(REPLACE(usage_kwh, '$', ''), ',', '')
                AS DECIMAL(12,4))) / 1000               as total_mw,
            MIN(contract_end_date)                      as first_expiry,
            MAX(contract_end_date)                      as last_expiry
        FROM portfolio_view
        WHERE CONVERT(status USING utf8mb4) = 'active'
        AND contract_end_date >= CURDATE()
        {zone_filter}
        GROUP BY zone
        ORDER BY total_mw DESC
    """),
        params,
    )

    return {
        "expiry_schedule": rows,
        "current_position": [dict(r) for r in cumulative.mappings()],
        "as_of": date.today().isoformat(),
        "granularity": granularity,
    }


async def get_portfolio_forecast(
    db: AsyncSession,
    zone: str = None,
    method: str = "composite",
    horizon: str = "monthly",
):
    """
    Pull forecast patterns for active portfolio zones
    Returns expected load by zone/month based on historical patterns
    """
    zone_filter = "AND CONVERT(zone USING utf8mb4) = :zone" if zone else ""
    params = {}
    if zone:
        params["zone"] = zone

    # Get active zones in portfolio
    zones_result = await db.execute(
        text(f"""
        SELECT DISTINCT zone
        FROM portfolio_view
        WHERE CONVERT(status USING utf8mb4) = 'active'
        {zone_filter}
    """),
        params,
    )
    active_zones = [row[0] for row in zones_result]

    if not active_zones:
        return {"forecast": [], "method": method}

    # portfolio_view.zone is a coarse grouping (see its CASE expression):
    #   NCENT, NORTH, EAST  -> NORTH
    #   SCENT, SOUTH        -> SOUTH
    #   FWEST, WEST         -> WEST
    #   COAST               -> COAST
    # ercot_load_patterns.zone stores the finer weather zones on the left,
    # so each portfolio zone must expand to every weather zone that rolls
    # into it, or e.g. NORTH silently drops its EAST + NCENT customers.
    LOAD_ZONE_WEATHER_ZONES = {
        "COAST": ["COAST"],
        "NORTH": ["NCENT", "NORTH", "EAST"],
        "SOUTH": ["SCENT", "SOUTH"],
        "WEST": ["FWEST", "WEST"],
    }
    weather_to_portfolio_zone = {
        wz: lz for lz, wzs in LOAD_ZONE_WEATHER_ZONES.items() for wz in wzs
    }
    weather_zones = sorted({
        wz
        for lz in active_zones
        for wz in LOAD_ZONE_WEATHER_ZONES.get(lz, [lz])
    })

    zone_list = "','".join(weather_zones)
    pattern_result = await db.execute(text(f"""
        SELECT
            zone,
            month_num,
            day_type,
            hour_ending,
            avg_mw,
            p10_mw,
            p50_mw,
            p90_mw,
            temp_coeff,
            base_temp_f,
            yoy_growth_pct,
            sample_days
        FROM ercot_load_patterns
        WHERE zone IN ('{zone_list}')
        AND day_type IN ('Mon','Tue','Wed','Thu','Fri')
        ORDER BY zone, month_num, hour_ending
    """))

    patterns = [dict(row) for row in pattern_result.mappings()]

    # Step 1: average each weather zone's own weekday pattern rows down to
    # one (weather_zone, month, hour) figure (each row is already an avg
    # for one weekday e.g. "Mon" — average Mon..Fri together here).
    wz_hour_acc: dict[tuple, dict] = {}
    for p in patterns:
        k = (p["zone"], p["month_num"], p["hour_ending"])
        acc = wz_hour_acc.setdefault(k, {"avg_sum": 0.0, "p90_sum": 0.0, "n": 0})
        acc["avg_sum"] += float(p["avg_mw"] or 0)
        acc["p90_sum"] += float(p["p90_mw"] or 0)
        acc["n"] += 1

    # Step 2: MW is additive, so combine the weather zones that roll into
    # each portfolio zone by SUMMING their per-hour figures (not averaging —
    # NORTH's true load is EAST + NCENT + NORTH combined, not their average).
    lz_hour: dict[tuple, dict] = {}
    for (wz, month, hour), acc in wz_hour_acc.items():
        portfolio_zone = weather_to_portfolio_zone.get(wz, wz)
        k = (portfolio_zone, month, hour)
        combined = lz_hour.setdefault(k, {"avg": 0.0, "p90": 0.0})
        combined["avg"] += acc["avg_sum"] / acc["n"]
        combined["p90"] += acc["p90_sum"] / acc["n"]

    # Step 3: average across peak hours (HE07-22) and offpeak hours
    # separately to get one figure per portfolio zone per month.
    monthly_summary = {}
    for (portfolio_zone, month, hour), vals in lz_hour.items():
        key = f"{portfolio_zone}_{month}"
        if key not in monthly_summary:
            monthly_summary[key] = {
                "zone": portfolio_zone,
                "month": month,
                "peak_avg_mw": 0.0,
                "offpeak_avg": 0.0,
                "p90_mw": 0.0,
                "count": 0,
                "offpeak_count": 0,
            }
        if 7 <= hour <= 22:
            monthly_summary[key]["peak_avg_mw"] += vals["avg"]
            monthly_summary[key]["p90_mw"] += vals["p90"]
            monthly_summary[key]["count"] += 1
        else:
            monthly_summary[key]["offpeak_avg"] += vals["avg"]
            monthly_summary[key]["offpeak_count"] += 1

    for key, v in monthly_summary.items():
        if v["count"] > 0:
            v["peak_avg_mw"] = round(v["peak_avg_mw"] / v["count"], 2)
            v["p90_mw"] = round(v["p90_mw"] / v["count"], 2)
        if v["offpeak_count"] > 0:
            v["offpeak_avg"] = round(v["offpeak_avg"] / v["offpeak_count"], 2)
        del v["offpeak_count"]

    return {
        "method": method,
        "horizon": horizon,
        "active_zones": active_zones,
        "monthly_forecast": list(monthly_summary.values()),
        "pattern_count": len(patterns),
    }


# ── Which settlement run to show ──────────────────────────────────────────────

LATEST_RUN = "LATEST"


def _run_stage(run: str) -> int:
    """ERCOT settles a day as initial, then final, then true-up."""
    return 1 if "INITIAL" in run else 2 if "FINAL" in run else 3


def pick_runs(available, wanted: str) -> dict:
    """
    {day: run to show}. available: (day, run, loaded_at) of every run that has data.
    The run asked for where the day has it, otherwise the day's latest run, so a
    day with data is never blank. Same stage: the one loaded last.
    """
    by_day: dict = {}
    for day, run, loaded_at in available:
        by_day.setdefault(_as_date(day), {})[run] = loaded_at
    return {
        day: wanted if wanted in runs
        else max(runs, key=lambda run: (_run_stage(run), str(runs[run] or "")))
        for day, runs in by_day.items()
    }


def run_notes(picked: dict, wanted: str, days: int) -> list[str]:
    """Says which runs the actual load came from, and what has none."""
    if not picked:
        return ["No actual load is loaded for these dates. The load zeros below are not real values."]
    count: dict[str, int] = {}
    for run in picked.values():
        count[run] = count.get(run, 0) + 1
    used = ", ".join(
        run if len(count) == 1 else f"{run} ({n} day{'s' if n > 1 else ''})" for run, n in sorted(count.items())
    )
    notes = [f"Actual load from settlement run: {used}."]
    if wanted != LATEST_RUN and any(run != wanted for run in picked.values()):
        notes.append(f"{wanted} has no data for some or all of these days, so their latest run is shown.")
    if len(picked) < days:
        notes.append(f"No actual load is loaded for {days - len(picked)} of {days} days; they count as zero.")
    return notes


async def load_runs(db, table: str, start, end, wanted: str) -> dict:
    result = await db.execute(
        text(f"""
        SELECT oper_date, settlement_run, MAX(loaded_at)
        FROM   {table}
        WHERE  oper_date BETWEEN :a AND :b
        GROUP  BY oper_date, settlement_run
    """),
        {"a": str(start), "b": str(end)},
    )
    return pick_runs(result.fetchall(), wanted)


async def get_position_data(criteria: dict, db: AsyncSession):
    from datetime import date, timedelta

    from_date = criteria.get("from_date", date.today().isoformat())
    through_date = criteria.get("through_date", from_date)
    from_he = int(criteria.get("from_he", 1))
    through_he = int(criteria.get("through_he", 24))
    zones = criteria.get("zones", get_load_zones())
    load_type = criteria.get("load_type", "Forecast")
    granularity = criteria.get("granularity", "hourly")
    settlement_run = criteria.get("settlement_run", LATEST_RUN)
    use_actuals = load_type in ["Actual (With Losses)", "Actual (Unadjusted)"]

    start = date.fromisoformat(from_date)
    end = date.fromisoformat(through_date)

    # ── Source table ──────────────────────────────────────────────────────────
    load_table = (
        "portfolio_load_unadjusted"
        if load_type == "Actual (Unadjusted)"
        else "portfolio_load_with_losses"
    )

    # ── Build hour labels ─────────────────────────────────────────────────────
    hours = []
    d = start
    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24

        if granularity == "fifteen_min":
            for he in range(he_start, he_end + 1):
                for q in range(1, 5):
                    hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)} Q{q}")
        elif granularity == "hourly":
            for he in range(he_start, he_end + 1):
                hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)}")
        elif granularity == "daily":
            hours.append(d.strftime("%m/%d"))
        elif granularity == "monthly":
            label = d.strftime("%b %Y")
            if label not in hours:
                hours.append(label)

        d += timedelta(days=1)

    n = len(hours)
    zone_load = {z: [0.0] * n for z in zones}

    # ── Load from portfolio tables ────────────────────────────────────────────
    notes: list[str] = []
    if use_actuals:
        day_runs = await load_runs(db, load_table, start, end, settlement_run)
        notes = run_notes(day_runs, settlement_run, (end - start).days + 1)
        d = start
        hour_offset = 0

        while d <= end:
            he_start = from_he if d == start else 1
            he_end = through_he if d == end else 24
            int_start = (he_start - 1) * 4 + 1
            int_end = he_end * 4

            result = await db.execute(
                text(f"""
                SELECT interval_ending, settlement_zone, mwh
                FROM   {load_table}
                WHERE  oper_date       = :oper_date
                  AND  settlement_run  = :settlement_run
                  AND  interval_ending BETWEEN :int_start AND :int_end
                ORDER  BY settlement_zone, interval_ending
            """),
                {
                    "oper_date": str(d),
                    "settlement_run": day_runs.get(d),
                    "int_start": int_start,
                    "int_end": int_end,
                },
            )

            for row in result.fetchall():
                interval_ending = int(row[0])
                zone = row[1]
                val = float(row[2])

                if zone not in zones:
                    continue

                he = (interval_ending - 1) // 4 + 1  # 1-24
                q = (interval_ending - 1) % 4  # 0-3

                if granularity == "fifteen_min":
                    pos = hour_offset + (he - he_start) * 4 + q
                    if pos < n:
                        zone_load[zone][pos] += val

                elif granularity == "hourly":
                    pos = hour_offset + (he - he_start)
                    if pos < n:
                        zone_load[zone][pos] += val

                elif granularity == "daily":
                    pos = hour_offset
                    if pos < n:
                        zone_load[zone][pos] += val

                elif granularity == "monthly":
                    label = d.strftime("%b %Y")
                    if label in hours:
                        pos = hours.index(label)
                        zone_load[zone][pos] += val

            if granularity == "fifteen_min":
                hour_offset += (he_end - he_start + 1) * 4
            elif granularity == "hourly":
                hour_offset += he_end - he_start + 1
            elif granularity == "daily":
                hour_offset += 1

            d += timedelta(days=1)

    # ── Hedged supply and rows ────────────────────────────────────────────────
    loc_supply = await _hedge_supply(
        db, start, end, from_he, through_he, granularity, hours
    )
    load_label = (
        "Load (Unadjusted)"
        if load_type == "Actual (Unadjusted)"
        else "Load (With Losses)"
    )
    rows = _position_rows(zones, zone_load, loc_supply, load_label, granularity)

    return {"rows": rows, "hours": hours, "criteria": criteria, "notes": notes}


# ── Zone extraction helpers ───────────────────────────────────────────────────


_LOAD_QUERY = """
SELECT
    interval_ending,
    settlement_zone,
    mwh,
    settlement_run,
    loaded_at
FROM {table}
WHERE oper_date      = :oper_date
  AND settlement_run = :settlement_run
  {zone_filter}
ORDER BY settlement_zone, interval_ending
"""


async def get_load_with_losses(
    db,
    oper_date: str,
    settlement_run: str = "RTM_INITIAL",
    zone: Optional[str] = None,
) -> dict:
    """
    Returns hourly load-with-losses for all 4 zones (or a single zone).

    Response shape:
    {
      "oper_date": "2026-04-01",
      "settlement_run": "RTM_INITIAL",
      "zones": {
        "HOUSTON": [mwh_he01, ..., mwh_he24],
        "NORTH":   [...],
        "SOUTH":   [...],
        "WEST":    [...],
      },
      "daily_totals": { "HOUSTON": 123.4, ... },
      "has_data": True
    }
    """
    day_runs = await load_runs(
        db, "portfolio_load_with_losses", oper_date, oper_date, settlement_run
    )
    settlement_run = next(iter(day_runs.values()), settlement_run)
    zone_filter = "AND settlement_zone = :zone" if zone else ""
    sql = _LOAD_QUERY.format(
        table="portfolio_load_with_losses", zone_filter=zone_filter
    )
    params = {"oper_date": oper_date, "settlement_run": settlement_run}
    if zone:
        params["zone"] = zone

    result = await db.execute(sa.text(sql), params)
    rows = result.mappings().all()

    return _shape_load_response(oper_date, settlement_run, rows)


async def get_load_unadjusted(
    db,
    oper_date: str,
    settlement_run: str = "RTM_INITIAL",
    zone: Optional[str] = None,
) -> dict:
    """
    Same shape as get_load_with_losses but from portfolio_load_unadjusted.
    """
    day_runs = await load_runs(
        db, "portfolio_load_unadjusted", oper_date, oper_date, settlement_run
    )
    settlement_run = next(iter(day_runs.values()), settlement_run)
    zone_filter = "AND settlement_zone = :zone" if zone else ""
    sql = _LOAD_QUERY.format(table="portfolio_load_unadjusted", zone_filter=zone_filter)
    params = {"oper_date": oper_date, "settlement_run": settlement_run}
    if zone:
        params["zone"] = zone

    result = await db.execute(sa.text(sql), params)
    rows = result.mappings().all()

    return _shape_load_response(oper_date, settlement_run, rows)


async def get_load_combined(
    db,
    oper_date: str,
    settlement_run: str = "RTM_INITIAL",
) -> dict:
    """
    Returns BOTH load types in one call — used by position screen summary card.

    Response shape:
    {
      "oper_date": "...",
      "settlement_run": "...",
      "with_losses":   { zones: {...}, daily_totals: {...}, has_data: bool },
      "unadjusted":    { zones: {...}, daily_totals: {...}, has_data: bool },
    }
    """
    wl = await get_load_with_losses(db, oper_date, settlement_run)
    ua = await get_load_unadjusted(db, oper_date, settlement_run)
    return {
        "oper_date": oper_date,
        "settlement_run": settlement_run,
        "with_losses": wl,
        "unadjusted": ua,
    }


async def get_available_dates(db) -> list[dict]:
    """
    Returns distinct (oper_date, settlement_run) pairs that have been processed.
    Used by the date-picker on the position screen.
    """
    sql = """
    SELECT DISTINCT oper_date, settlement_run, MAX(loaded_at) AS loaded_at
    FROM   portfolio_load_with_losses
    GROUP  BY oper_date, settlement_run
    ORDER  BY oper_date DESC, settlement_run
    LIMIT  365
    """
    result = await db.execute(sa.text(sql))
    rows = result.mappings().all()
    return [
        {
            "oper_date": str(r["oper_date"]),
            "settlement_run": r["settlement_run"],
            "loaded_at": str(r["loaded_at"]),
        }
        for r in rows
    ]


# ── Internal helper ───────────────────────────────────────────────────────────


def _shape_load_response(oper_date: str, settlement_run: str, rows) -> dict:
    """Pivot flat DB rows (96 x 15-min intervals) into zone → 24-element hourly array."""
    # Initialise with zeros — position screen shows 0 when no data, not null
    zones: dict[str, list[float]] = {z: [0.0] * 24 for z in get_load_zones()}

    for row in rows:
        z = row["settlement_zone"]
        ie = int(row["interval_ending"])
        if z in zones and 1 <= ie <= 96:
            he_idx = (ie - 1) // 4
            zones[z][he_idx] += float(row["mwh"])

    daily_totals = {z: round(sum(v), 4) for z, v in zones.items()}
    has_data = any(t > 0 for t in daily_totals.values())

    return {
        "oper_date": str(oper_date),
        "settlement_run": settlement_run,
        "zones": zones,
        "daily_totals": daily_totals,
        "has_data": has_data,
    }


def _as_date(v):
    if v is None:
        return None
    return v.date() if isinstance(v, datetime) else v


# ── Position grid: hedge supply and rows ──────────────────────────────────────
# Units: hourly and 15-min columns are MW; daily and monthly columns are MWh.
# Row totals are always MWh. Callers accumulate load in MWh per column.


def _supply_by_location(
    hedges, full_holidays, start, end, from_he, through_he, granularity, hours, dam=()
) -> dict[str, list[float]]:
    """
    Supply per location, one value per grid column, in the column's unit.
    A hedge counts only on days inside its delivery dates and on hours inside
    its own block; a DAM purchase on its own day and hour. Sales take away.
    """
    dam_mw: dict[tuple, dict[str, float]] = {}
    for r in dam:
        by_loc = dam_mw.setdefault((_as_date(r["oper_date"]), r["hour_ending"]), {})
        by_loc[r["location"]] = by_loc.get(r["location"], 0.0) + signed(r["volume_mw"], r["buy_sell"])
    supply = {loc: [0.0] * len(hours) for loc in ALL_LOCATIONS}
    column = {label: i for i, label in enumerate(hours)}
    pos = 0
    d = start
    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24
        live = [
            h
            for h in hedges
            if h.get("location") in supply
            and _as_date(h["delivery_start"]) <= d <= _as_date(h["delivery_end"])
        ]
        for he in range(he_start, he_end + 1):
            mw = {loc: v for loc, v in dam_mw.get((d, he), {}).items() if loc in supply}
            for h in live:
                if _hour_in_block(d, he, h["block_type"], full_holidays):
                    loc = h["location"]
                    mw[loc] = mw.get(loc, 0.0) + signed(h["volume_mw"], h.get("buy_sell"))
            if granularity == "fifteen_min":
                for loc, v in mw.items():
                    supply[loc][pos : pos + 4] = [v] * 4
                pos += 4
            elif granularity == "hourly":
                for loc, v in mw.items():
                    supply[loc][pos] = v
                pos += 1
            else:
                # daily / monthly: MW held for one hour = MWh, summed per column
                label = d.strftime("%m/%d" if granularity == "daily" else "%b %Y")
                for loc, v in mw.items():
                    supply[loc][column[label]] += v
        d += timedelta(days=1)
    return supply


async def _hedge_supply(
    db, start, end, from_he, through_he, granularity, hours
) -> dict[str, list[float]]:
    hedge_result = await db.execute(
        text("""
        SELECT location, block_type, volume_mw, delivery_start, delivery_end, buy_sell
        FROM   hedge_book
        WHERE  delivery_start <= :end_date
          AND  delivery_end   >= :start_date
    """),
        {"start_date": str(start), "end_date": str(end)},
    )
    hedges = [dict(r) for r in hedge_result.mappings()]
    dam_result = await db.execute(
        text("""
        SELECT oper_date, hour_ending, location, volume_mw, buy_sell
        FROM   dam_purchases
        WHERE  oper_date BETWEEN :start_date AND :end_date
    """),
        {"start_date": str(start), "end_date": str(end)},
    )
    return _supply_by_location(
        hedges, await load_full_holidays(db), start, end, from_he, through_he, granularity, hours,
        [dict(r) for r in dam_result.mappings()],
    )


def _position_rows(zones, zone_load, loc_supply, load_label, granularity) -> list[dict]:
    """Build the position grid rows. zone_load is MWh per column."""
    if granularity == "fifteen_min":
        # MWh in a quarter hour -> MW
        zone_load = {z: [v * 4 for v in zone_load[z]] for z in zones}
    mwh_per_unit = 0.25 if granularity == "fifteen_min" else 1.0
    n = len(zone_load[zones[0]]) if zones else 0

    zone_supply = {
        z: [loc_supply[f"HB_{z}"][i] + loc_supply[f"LZ_{z}"][i] for i in range(n)]
        for z in zones
    }
    total_supply = [sum(zone_supply[z][i] for z in zones) for i in range(n)]
    total_load = [sum(zone_load[z][i] for z in zones) for i in range(n)]
    net = [total_supply[i] - total_load[i] for i in range(n)]

    def row(name, values, row_type):
        return {
            "name": name,
            "total": round(sum(values) * mwh_per_unit, 3),
            "hours": [round(v, 3) for v in values],
            "type": row_type,
        }

    return [
        row("Net Position", net, "net"),
        row(load_label, total_load, "header"),
        *[row(z, zone_load[z], "zone") for z in zones],
        row("Net Supply", total_supply, "supply"),
        *[row(f"HB_{z} Net Supply", loc_supply[f"HB_{z}"], "supply") for z in zones],
        *[row(f"LZ_{z} Net Supply", loc_supply[f"LZ_{z}"], "supply") for z in zones],
        row("Net by Zone", net, "net"),
        *[
            row(
                f"{z} Net",
                [zone_supply[z][i] - zone_load[z][i] for i in range(n)],
                "net_zone",
            )
            for z in zones
        ],
    ]


def _zone_annual_mwh_by_day(contracts, zones, start, end) -> dict:
    """
    contracts: (load_zone, annual_kwh, start_date or None, end_date) per meter.
    Returns {day: {load_zone: annual MWh of the meters live that day}} for start..end.
    A meter is live from its start date (no start date: from the first day of the window)
    through its end date, both inclusive. One sweep over start/end+1 events, so the cost
    is O(meters + days) however long the window is.
    """
    deltas: dict = {}
    for zone, kwh, s_date, e_date in contracts:
        if zone not in zones or e_date is None:
            continue
        lo = max(s_date, start) if s_date else start
        hi = min(e_date, end)
        if lo > hi:
            continue
        mwh = kwh / 1000.0
        deltas.setdefault(lo, {})[zone] = deltas.setdefault(lo, {}).get(zone, 0.0) + mwh
        nxt = hi + timedelta(days=1)
        if nxt <= end:
            deltas.setdefault(nxt, {})[zone] = deltas.setdefault(nxt, {}).get(zone, 0.0) - mwh
    out: dict = {}
    running: dict[str, float] = {}
    d = start
    while d <= end:
        for zone, dv in deltas.get(d, {}).items():
            running[zone] = running.get(zone, 0.0) + dv
        out[d] = {z: v for z, v in running.items() if v > 1e-9}
        d += timedelta(days=1)
    return out


async def _model_load_by_hour(db: AsyncSession, start, end, stat: str) -> dict:
    """
    {(delivery_date, he): {load_zone: MW}} from ERCOT's by-model forecast (ercot_lfc_model,
    migration 058), newest publication per hour. stat: "avg", "min" or "max" across the
    models, taken zone by zone. Empty when the table is missing or has nothing current.
    """
    weather = ("coast", "east", "far_west", "north", "north_central", "south_central", "southern", "west")
    try:
        result = await db.execute(
            text(f"""
            SELECT delivery_date, hour_ending, publish_date, publish_time, {", ".join(weather)}
            FROM   ercot_lfc_model
            WHERE  delivery_date BETWEEN :start_date AND :end_date
              AND  publish_date >= CURDATE() - INTERVAL 1 DAY
            ORDER  BY delivery_date, hour_ending, publish_date DESC, publish_time DESC
        """),
            {"start_date": str(start), "end_date": str(end)},
        )
        rows = result.mappings().fetchall()
    except Exception:
        return {}

    newest: dict = {}
    models: dict = {}
    for row in rows:
        key = (row["delivery_date"], int(row["hour_ending"]))
        published = (row["publish_date"], row["publish_time"])
        if newest.setdefault(key, published) != published:
            continue
        zones = {z: 0.0 for z in get_load_zones()}
        for col in weather:
            zone = weather_to_load(col)
            if zone in zones:
                zones[zone] += float(row[col] or 0)
        models.setdefault(key, []).append(zones)

    pick = {"min": min, "max": max, "avg": lambda v: sum(v) / len(v)}[stat]
    return {key: {z: pick([m[z] for m in per_model]) for z in get_load_zones()}
            for key, per_model in models.items()}


async def _weather_year_ratios(db: AsyncSession) -> dict:
    """
    {(load_zone, month, he): (mildest, hottest)} from ERCOT actuals: each full past year's
    average for that month and hour, relative to that year's annual average (so growth
    drops out), divided by the all-year mean. Used beyond the 7-day model forecast.
    """
    weather = ("coast", "east", "far_west", "north", "north_central", "south_central", "southern", "west")
    result = await db.execute(
        text(f"""
        SELECT YEAR(oper_date), MONTH(oper_date), hour_ending, COUNT(*),
               {", ".join(f"AVG({c})" for c in weather)}
        FROM   ercot_load_history
        WHERE  dst_flag IS NULL AND hour_ending BETWEEN 1 AND 24
        GROUP  BY YEAR(oper_date), MONTH(oper_date), hour_ending
    """)
    )
    cells: dict = {}
    rows_in_year: dict = {}
    for row in result.fetchall():
        year, month, he, count = (int(v) for v in row[:4])
        zones = {z: 0.0 for z in get_load_zones()}
        for col, value in zip(weather, row[4:]):
            zone = weather_to_load(col)
            if zone in zones:
                zones[zone] += float(value or 0)
        cells[(year, month, he)] = zones
        rows_in_year[year] = rows_in_year.get(year, 0) + count

    by_key: dict = {}
    for year in [y for y, n in rows_in_year.items() if n >= 8700]:
        for zone in get_load_zones():
            values = {k: z[zone] for k, z in cells.items() if k[0] == year}
            annual = sum(values.values()) / len(values)
            if not annual:
                continue
            for (_y, month, he), v in values.items():
                by_key.setdefault((zone, month, he), []).append(v / annual)
    out = {}
    for key, values in by_key.items():
        mean = sum(values) / len(values)
        if mean:
            out[key] = (min(values) / mean, max(values) / mean)
    return out


async def get_forecast_data(criteria: dict, db: AsyncSession, stat: str = "avg") -> dict:
    """
    ERCOT shape-based forecast for position screen.
    Returns same structure as get_position_data for seamless integration.
    """
    from datetime import date, timedelta

    from_date = criteria.get("from_date", date.today().isoformat())
    through_date = criteria.get("through_date", from_date)
    from_he = int(criteria.get("from_he", 1))
    through_he = int(criteria.get("through_he", 24))
    zones = criteria.get("zones", get_load_zones())
    granularity = criteria.get("granularity", "hourly")
    forecast_year = criteria.get("forecast_year", date.today().year)

    start = date.fromisoformat(from_date)
    end = date.fromisoformat(through_date)

    # ── Step 1: Query contracts that are live on at least one day of the window ─
    # Dates are inclusive on both ends: a contract counts on its start date and on its end
    # date, not the day before the start or the day after the end. customer_forecast_dates
    # has no start date (counts from the beginning of the window); future_forecast_dates
    # has one. The per-day test is applied in Step 2.
    result = await db.execute(
        text("""
       SELECT esid, load_zone, annual_kwh, NULL AS start_date, forecast_end_date
       FROM   customer_forecast_dates
       WHERE  load_zone      IS NOT NULL
        AND  annual_kwh     IS NOT NULL
        AND  forecast_end_date >= :window_start

       UNION ALL

       SELECT esid, load_zone, annual_kwh, forecast_start_date, forecast_end_date
       FROM   future_forecast_dates
        WHERE  load_zone            IS NOT NULL
      AND  annual_kwh           IS NOT NULL
      AND  forecast_start_date  <= :window_end
      AND  forecast_end_date    >= :window_start
"""),
        {"window_start": str(start), "window_end": str(end)},
    )
    contracts = result.fetchall()

    # ── Step 2: Annual MWh per load_zone for EACH day of the window ──────────
    zone_mwh_by_day = _zone_annual_mwh_by_day(
        [(r[1], float(r[2] or 0), _as_date(r[3]), _as_date(r[4])) for r in contracts],
        zones, start, end,
    )
    zone_annual_mwh: dict[str, float] = {
        "HOUSTON": 0.0,
        "NORTH": 0.0,
        "SOUTH": 0.0,
        "WEST": 0.0,
    }
    for z, v in zone_mwh_by_day.get(start, {}).items():  # first day only (debug/display field)
        zone_annual_mwh[z] = zone_annual_mwh.get(z, 0.0) + v

    # ── Step 3: Build hour labels ─────────────────────────────────────────────
    hours = []
    d = start
    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24

        if granularity == "fifteen_min":
            for he in range(he_start, he_end + 1):
                for q in range(1, 5):
                    hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)} Q{q}")
        elif granularity == "hourly":
            for he in range(he_start, he_end + 1):
                hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)}")
        elif granularity == "daily":
            hours.append(d.strftime("%m/%d"))
        elif granularity == "monthly":
            label = d.strftime("%b %Y")
            if label not in hours:
                hours.append(label)

        d += timedelta(days=1)

    n = len(hours)
    zone_load = {z: [0.0] * n for z in zones}

    # ── Step 4: Apply shape factors ───────────────────────────────────────────
    # Fetch all shape rows for the date range in one query
    shape_result = await db.execute(
        text("""
        SELECT oper_date, month, day, hour,
               load_zone, hourly_shape, daily_shape, monthly_shape
        FROM   ercot_shape_loadzone
        WHERE  oper_date BETWEEN :start_date AND :end_date
          AND  load_zone IN :zones
        ORDER  BY load_zone, oper_date, hour
    """),
        {
            "start_date": str(start),
            "end_date": str(end),
            "zones": tuple(zones),
        },
    )
    shape_rows = shape_result.fetchall()

    # Build shape lookup: (oper_date, hour, load_zone) → (hourly, daily, monthly)
    shape_lookup: dict[tuple, tuple] = {}
    for row in shape_rows:
        key = (str(row[0]), int(row[3]), row[4])
        shape_lookup[key] = (
            float(row[5] or 0),  # hourly_shape
            float(row[6] or 0),  # daily_shape
            float(row[7] or 0),  # monthly_shape
        )

    # ── Step 4b: Layer 4 — 7-Day Override from ercot_lfc_history ─────────────
    from utils.zone_mapping import DB_COL_TO_ZONE

    # One publication per hour, never an average of several: the newest day's
    # pre-7 AM one if there is one, otherwise the newest.
    lfc_result = await db.execute(
        text("""
            SELECT delivery_date, hour_ending, coast, east, far_west, north,
                   north_central, south_central, southern, west, system_total
            FROM ercot_lfc_history
            WHERE delivery_date BETWEEN :start_date AND :end_date
              AND publish_date >= CURDATE() - INTERVAL 1 DAY
            ORDER BY delivery_date, hour_ending, publish_date DESC,
                     (publish_time < '07:00:00') DESC, publish_time DESC
        """),
        {"start_date": str(start), "end_date": str(end)},
    )
    lfc_rows = lfc_result.mappings().fetchall()

    lfc_by_date_hour: dict[tuple, dict] = {}
    for row in lfc_rows:
        key = (row["delivery_date"], int(row["hour_ending"]))
        if key not in lfc_by_date_hour:
            lfc_by_date_hour[key] = row

    model_load = await _model_load_by_hour(db, start, end, stat)
    weather_ratios = await _weather_year_ratios(db) if stat != "avg" else {}
    lfc_override_dates = {dh[0] for dh in lfc_by_date_hour} | {dh[0] for dh in model_load}

    # ERCOT zone annual totals (for customer_share = zone_annual_mwh / ercot_zone_annual_mwh)
    gf_result = await db.execute(
        text("""
        SELECT load_zone, base_total
        FROM forecast_growth_factors
        WHERE base_year = 2025
          AND load_zone IN :zones
    """),
        {"zones": tuple(zones)},
    )
    ercot_zone_annual_mwh: dict[str, float] = {}
    for row in gf_result.fetchall():
        ercot_zone_annual_mwh[row[0]] = float(row[1] or 0)

    # REP hourly load shape: (zone, month, day_of_week, hour_ending) → avg_share.
    # If the table is missing or empty, rep_shape stays empty and the flat share is used.
    rep_shape: dict[tuple, float] = {}
    try:
        shape_result = await db.execute(
            text("""
            SELECT zone, month, day_of_week, hour_ending, avg_share
            FROM   rep_load_shape
            WHERE  rep_id = :rep_id
        """),
            {"rep_id": "default"},
        )
        for row in shape_result.fetchall():
            rep_shape[(row[0], int(row[1]), int(row[2]), int(row[3]))] = float(row[4])
    except Exception:
        rep_shape = {}

    # Volume level from recent settled load (rep_load_level, migration 057).
    # Missing table or a stale level leaves the shape at 1.0.
    rep_level: dict[str, float] = {}
    try:
        level_result = await db.execute(
            text("""
            SELECT zone, level
            FROM   rep_load_level
            WHERE  rep_id = :rep_id
              AND  window_to >= CURDATE() - INTERVAL :max_age DAY
        """),
            {"rep_id": "default", "max_age": LEVEL_MAX_AGE},
        )
        for row in level_result.fetchall():
            rep_level[row[0]] = float(row[1])
    except Exception:
        rep_level = {}

    def lfc_load_by_zone(row) -> dict[str, float]:
        """Group ercot_lfc_history weather-zone columns into load zones."""
        grouped = {"HOUSTON": 0.0, "NORTH": 0.0, "SOUTH": 0.0, "WEST": 0.0}
        for db_col, weather_label in DB_COL_TO_ZONE.items():
            val = row.get(db_col)
            if val is None:
                continue
            load_zone = weather_to_load(weather_label)
            if load_zone in grouped:
                grouped[load_zone] += float(val)
        return grouped

    # Apply shapes to annual MWh (Layer 4 override takes precedence per date)
    d = start
    hour_offset = 0

    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24

        use_lfc_for_date = d in lfc_override_dates

        day_zone_mwh = zone_mwh_by_day.get(d, {})
        for zone in zones:
            annual_mwh = day_zone_mwh.get(zone, 0.0)
            if annual_mwh == 0:
                continue

            for he in range(he_start, he_end + 1):
                hourly_mwh = None

                if use_lfc_for_date:
                    # by-model forecast first; ERCOT's single published one otherwise
                    ercot_mw = model_load.get((d, he))
                    if ercot_mw is None and (d, he) in lfc_by_date_hour:
                        ercot_mw = lfc_load_by_zone(lfc_by_date_hour[(d, he)])
                    if ercot_mw is not None:
                        lfc_zone_mw = ercot_mw.get(zone, 0.0)
                        share = rep_shape.get((zone, d.month, d.weekday(), he))
                        if share is not None:
                            # Hourly REP load shape (rep_load_shape)
                            hourly_mwh = lfc_zone_mw * share * rep_level.get(zone, 1.0)
                        else:
                            # Fallback to flat share if no shape available
                            ercot_zone_total = ercot_zone_annual_mwh.get(zone, 0.0)
                            if ercot_zone_total:
                                customer_share = annual_mwh / ercot_zone_total
                                hourly_mwh = lfc_zone_mw * customer_share

                if hourly_mwh is None:
                    key = (str(d), he, zone)
                    shapes = shape_lookup.get(key)
                    if not shapes:
                        continue

                    hourly_shape, daily_shape, monthly_shape = shapes

                    # hourly_mwh = annual × monthly_shape × daily_shape × hourly_shape
                    hourly_mwh = annual_mwh * monthly_shape * daily_shape * hourly_shape
                    ratios = weather_ratios.get((zone, d.month, he))
                    if ratios:
                        hourly_mwh *= ratios[0] if stat == "min" else ratios[1]

                if granularity == "fifteen_min":
                    # 15-min = hourly / 4
                    for q in range(4):
                        pos = hour_offset + (he - he_start) * 4 + q
                        if pos < n:
                            zone_load[zone][pos] += hourly_mwh / 4

                elif granularity == "hourly":
                    pos = hour_offset + (he - he_start)
                    if pos < n:
                        zone_load[zone][pos] += hourly_mwh

                elif granularity == "daily":
                    pos = hour_offset
                    if pos < n:
                        zone_load[zone][pos] += hourly_mwh

                elif granularity == "monthly":
                    label = d.strftime("%b %Y")
                    if label in hours:
                        pos = hours.index(label)
                        zone_load[zone][pos] += hourly_mwh

        if granularity == "fifteen_min":
            hour_offset += (he_end - he_start + 1) * 4
        elif granularity == "hourly":
            hour_offset += he_end - he_start + 1
        elif granularity == "daily":
            hour_offset += 1

        d += timedelta(days=1)

    # ── Hedged supply and rows ────────────────────────────────────────────────
    loc_supply = await _hedge_supply(
        db, start, end, from_he, through_he, granularity, hours
    )
    rows = _position_rows(zones, zone_load, loc_supply, "Load (Forecast)", granularity)

    from utils.reference_freshness import get_latest_publication

    # Freshness is read from the data itself: the newest ERCOT load-forecast publication.
    freshness = await get_latest_publication(
        db,
        [("ercot_lfc_history", "publish_date", None), ("ercot_lfc_model", "publish_date", "publish_time")],
    )

    shape_notes: list[str] = []
    try:
        meta = (await db.execute(text(
            "SELECT MIN(built_from), MAX(built_to), COUNT(*) FROM rep_load_shape WHERE rep_id = 'default'"
        ))).fetchone()
    except Exception:
        meta = None
    if meta and meta[2]:
        shape_notes.append(
            f"Load shape: this company's own settled load ({meta[0]} to {meta[1]})"
            + ("" if rep_level else "; volume level not refreshed recently, so the shape is applied at 1.0")
            + "."
        )
    else:
        shape_notes.append(
            "Load shape: no company-specific shape has been built yet, so the ERCOT-wide shape "
            "is used. Load the company's settled load history to get its own shape."
        )

    return {
        "rows": rows,
        "hours": hours,
        "criteria": criteria,
        "notes": shape_notes,
        "zone_annual_mwh": zone_annual_mwh,  # for debug/display
        "active_contracts": len([r for r in contracts if True]),  # count
        "data_as_of": freshness["data_as_of"],
        "reference_data_sources": freshness["sources"],
    }


from datetime import date, timedelta
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from utils.zone_mapping import get_weather_zones_for_load, get_load_zones


async def get_dna_forecast_data(criteria: dict, db: AsyncSession) -> dict:
    from_date = criteria.get("from_date", date.today().isoformat())
    through_date = criteria.get("through_date", from_date)
    from_he = int(criteria.get("from_he", 1))
    through_he = int(criteria.get("through_he", 24))
    zones = criteria.get("zones", get_load_zones())
    granularity = criteria.get("granularity", "hourly")

    start = date.fromisoformat(from_date)
    end = date.fromisoformat(through_date)

    # ── Step 1: Build hour labels ─────────────────────────────────────────────
    hours = []
    d = start
    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24

        if granularity == "fifteen_min":
            for he in range(he_start, he_end + 1):
                for q in range(1, 5):
                    hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)} Q{q}")
        elif granularity == "hourly":
            for he in range(he_start, he_end + 1):
                hours.append(f"{d.strftime('%m/%d')} HE{str(he).zfill(2)}")
        elif granularity == "daily":
            hours.append(d.strftime("%m/%d"))
        elif granularity == "monthly":
            label = d.strftime("%b %Y")
            if label not in hours:
                hours.append(label)
        d += timedelta(days=1)

    n = len(hours)
    zone_load = {z: [0.0] * n for z in zones}

    # ── Step 2: Fetch DNA avg_load for all dates in range ─────────────────────
    # Fetch all 8 weather zones at once
    dna_result = await db.execute(text("""
        SELECT weather_zone, month, day_of_week, hour_ending, avg_load
        FROM   forecast_baseline_dna
        ORDER  BY weather_zone, month, day_of_week, hour_ending
    """))
    dna_rows = dna_result.fetchall()

    # Build lookup: (weather_zone, month, day_of_week, hour_ending) → avg_load
    dna_lookup: dict[tuple, float] = {}
    for row in dna_rows:
        key = (row[0], int(row[1]), int(row[2]), int(row[3]))
        dna_lookup[key] = float(row[4] or 0)

    # ── Step 3: Fetch portfolio annual MWh + ERCOT totals per year ───────────
    # Get all years in the forecast range
    forecast_years = list(set(range(start.year, end.year + 1)))

    # Portfolio annual MWh per year per load zone — pre-built by
    # populate_portfolio_load_annual.py (2024 backcast, 2025 direct from
    # customer_forecast_dates, 2026+ from customer_forecast_dates by year)
    pa_result = await db.execute(
        text("""
        SELECT year, load_zone, annual_mwh
        FROM   portfolio_load_annual
        WHERE  year IN :years
          AND  load_zone IN :zones
    """),
        {"years": tuple(forecast_years), "zones": tuple(zones)},
    )

    portfolio_annual: dict[tuple, float] = {}
    for row in pa_result.fetchall():
        portfolio_annual[(int(row[0]), row[1])] = float(row[2] or 0)

    # ERCOT annual totals per year per load zone (from growth factors)
    gf_result = await db.execute(
        text("""
        SELECT forecast_year, load_zone, year_total
        FROM   forecast_growth_factors
        WHERE  forecast_year IN :years
          AND  load_zone IN :zones
    """),
        {"years": tuple(forecast_years), "zones": tuple(zones)},
    )

    ercot_annual: dict[tuple, float] = {}
    for row in gf_result.fetchall():
        ercot_annual[(int(row[0]), row[1])] = float(row[2] or 0)

    # ── Step 4: Calculate customer_share per year per load zone ──────────────
    # customer_share = portfolio_annual_mwh / ercot_year_total.
    # The portfolio size comes from the live contracts (same source as the ERCOT Shape
    # forecast, evaluated on the first day of each year in the window) so the two load types
    # describe the same portfolio. portfolio_load_annual is only the fallback for a year the
    # contracts don't cover; it can lag the contracts and made DNA read far too low.
    contract_annual: dict[tuple, float] = {}
    try:
        crow = await db.execute(
            text("""
           SELECT load_zone, annual_kwh, NULL AS start_date, forecast_end_date
           FROM   customer_forecast_dates
           WHERE  load_zone IS NOT NULL AND annual_kwh IS NOT NULL
             AND  forecast_end_date >= :window_start
           UNION ALL
           SELECT load_zone, annual_kwh, forecast_start_date, forecast_end_date
           FROM   future_forecast_dates
           WHERE  load_zone IS NOT NULL AND annual_kwh IS NOT NULL
             AND  forecast_start_date <= :window_end AND forecast_end_date >= :window_start
        """),
            {"window_start": str(start), "window_end": str(end)},
        )
        contract_rows = [
            (r[0], float(r[1] or 0), _as_date(r[2]), _as_date(r[3])) for r in crow.fetchall()
        ]
        for year in forecast_years:
            day = max(start, date(year, 1, 1))
            by_day = _zone_annual_mwh_by_day(contract_rows, zones, day, day)
            for zone, mwh in by_day.get(day, {}).items():
                contract_annual[(year, zone)] = mwh
    except Exception:
        contract_annual = {}
    for key, mwh in contract_annual.items():
        portfolio_annual[key] = mwh

    customer_share: dict[tuple, float] = {}
    for year in forecast_years:
        for zone in zones:
            portfolio = portfolio_annual.get((year, zone), 0.0)
            ercot = ercot_annual.get((year, zone), 0.0)
            if ercot > 0:
                customer_share[(year, zone)] = portfolio / ercot
            else:
                customer_share[(year, zone)] = 0.0

    # ── Step 5: Apply DNA + customer_share to each hour ──────────────────────
    d = start
    hour_offset = 0

    while d <= end:
        he_start = from_he if d == start else 1
        he_end = through_he if d == end else 24
        month = d.month
        dow = d.weekday()  # 0=Monday, 6=Sunday
        year = d.year

        for zone in zones:
            share = customer_share.get((year, zone), 0.0)
            if share == 0:
                continue

            # Sum weather zones that map to this load zone
            weather_zones = get_weather_zones_for_load(zone)

            for he in range(he_start, he_end + 1):
                # Sum DNA avg_load across all weather zones for this load zone
                dna_total = 0.0
                for wz in weather_zones:
                    dna_key = (wz, month, dow, he)
                    dna_total += dna_lookup.get(dna_key, 0.0)

                hourly_mwh = dna_total * share

                if granularity == "fifteen_min":
                    for q in range(4):
                        pos = hour_offset + (he - he_start) * 4 + q
                        if pos < n:
                            zone_load[zone][pos] += hourly_mwh / 4

                elif granularity == "hourly":
                    pos = hour_offset + (he - he_start)
                    if pos < n:
                        zone_load[zone][pos] += hourly_mwh

                elif granularity == "daily":
                    pos = hour_offset
                    if pos < n:
                        zone_load[zone][pos] += hourly_mwh

                elif granularity == "monthly":
                    label = d.strftime("%b %Y")
                    if label in hours:
                        pos = hours.index(label)
                        zone_load[zone][pos] += hourly_mwh

        if granularity == "fifteen_min":
            hour_offset += (he_end - he_start + 1) * 4
        elif granularity == "hourly":
            hour_offset += he_end - he_start + 1
        elif granularity == "daily":
            hour_offset += 1

        d += timedelta(days=1)

    # ── Hedged supply and rows ────────────────────────────────────────────────
    loc_supply = await _hedge_supply(
        db, start, end, from_he, through_he, granularity, hours
    )
    rows = _position_rows(zones, zone_load, loc_supply, "Load (DNA Forecast)", granularity)

    from utils.reference_freshness import get_latest_publication

    freshness = await get_latest_publication(db, [("ercot_load_history", "oper_date", None)])

    return {
        "rows": rows,
        "hours": hours,
        "criteria": criteria,
        "customer_share": {
            f"{y}_{z}": round(v, 6) for (y, z), v in customer_share.items()
        },
        "zone_annual_mwh": {
            z: portfolio_annual.get((start.year, z), 0.0) for z in zones
        },
        "data_as_of": freshness["data_as_of"],
        "reference_data_sources": freshness["sources"],
    }


# ── Hour Blocks ────────────────────────────────────────────────────────────────
"""
get_hour_blocks_data
──────────────────────
Hourly shape within a selected block, for hedge sizing: a trader needs to see
the shape hour-by-hour to know the minimum flat MW they can safely buy.

Block definitions (peak window is HE07–HE22):
  7x16 = HE07-HE22, all 7 days
  5x16 = HE07-HE22, Mon-Fri excluding FULL holidays
  2x16 = HE07-HE22, Sat + Sun + FULL holidays
  7x8  = HE01-06 + HE23-24, all 7 days
  7x24 = all 24 hours, all 7 days

Only holiday_type = 'FULL' counts as a holiday for weekday/weekend
classification, matching the convention in build_patterns.py.

Each row is one hour (load_mw is the average MW for that hour — MWh over a
1-hour interval is numerically the same as MW). Supply MW for an hour is the
sum of hedge_book deals whose OWN block_type covers that hour (a 7x24 hedge
covers every hour, a 7x8 hedge only covers off-peak hours, etc.) — not just
deals matching the criteria's selected block_type — so the trader sees the
full hedged position against the shape. DAM purchases count in their own hour,
and sales take away.
"""

async def get_hour_blocks_data(criteria: dict, db: AsyncSession) -> dict:
    from datetime import date, timedelta

    from_date = criteria.get("from_date", date.today().isoformat())
    through_date = criteria.get("through_date", from_date)
    load_type = criteria.get("load_type", "Forecast")
    forecast_type = criteria.get("forecast_type", "ERCOT Shape Forecast")
    block_type = criteria.get("block_type", "7x16")
    zones = criteria.get("zones", get_load_zones())

    start = date.fromisoformat(from_date)
    end = date.fromisoformat(through_date)

    # ── Step 1: Holidays ──────────────────────────────────────────────────────
    holiday_result = await db.execute(
        text("SELECT observed_date FROM ercot_holidays WHERE holiday_type = 'FULL'")
    )
    full_holidays = {row[0] for row in holiday_result.fetchall()}

    # ── Step 2: Hourly load (MW) across the full range, all 24 hours/day ─────
    zone_load: dict[tuple, float] = {}  # (date, hour_ending) -> avg MW, all zones

    if load_type == "Actual":
        settlement_run = criteria.get("settlement_run", LATEST_RUN)
        day_runs = await load_runs(
            db, "portfolio_load_with_losses", start, end, settlement_run
        )

        d = start
        while d <= end:
            result = await db.execute(
                text("""
                SELECT interval_ending, settlement_zone, mwh
                FROM   portfolio_load_with_losses
                WHERE  oper_date      = :oper_date
                  AND  settlement_run = :settlement_run
            """),
                {"oper_date": str(d), "settlement_run": day_runs.get(d)},
            )
            for row in result.fetchall():
                if row[1] not in zones:
                    continue
                he = (int(row[0]) - 1) // 4 + 1
                key = (d, he)
                # 4 intervals of MWh summed over the hour == avg MW for that hour
                zone_load[key] = zone_load.get(key, 0.0) + float(row[2] or 0)
            d += timedelta(days=1)
    elif load_type == "Forecast" and forecast_type in (
        "ERCOT Shape Forecast",
        "DNA Forecast",
        "Smoothed Forecast",
        "Minimum Forecast",
        "Maximum Forecast",
    ):
        if forecast_type == "DNA Forecast":
            forecast_fn = get_dna_forecast_data
        elif forecast_type == "ERCOT Shape Forecast":
            forecast_fn = get_forecast_data
        else:
            from functools import partial
            from controllers.forecast_variants import variant_forecast

            forecast_fn = partial(variant_forecast, forecast_type)
        forecast_result = await forecast_fn(
            {
                **criteria,
                "from_date": from_date,
                "through_date": through_date,
                "from_he": 1,
                "through_he": 24,
                "granularity": "hourly",
                "zones": zones,
            },
            db,
        )
        zone_rows = [r for r in forecast_result["rows"] if r["type"] == "zone"]

        d = start
        idx = 0
        while d <= end:
            for he in range(1, 25):
                # hourly granularity -> each bucket is 1 hour, so MWh == avg MW
                zone_load[(d, he)] = sum(r["hours"][idx] for r in zone_rows)
                idx += 1
            d += timedelta(days=1)
    # else: Forecast Bands and What-If are not offered in Hour Blocks — zone_load stays empty and reads back as 0

    # ── Step 3: All hedge deals overlapping the range (any block type) ───────
    hedge_result = await db.execute(
        text("""
        SELECT zone, volume_mw, block_type, delivery_start, delivery_end, buy_sell
        FROM   hedge_book
        WHERE  delivery_start <= :end_date
          AND  delivery_end   >= :start_date
    """),
        {"start_date": from_date, "end_date": through_date},
    )
    hedges = [dict(r) for r in hedge_result.mappings() if r["zone"] in zones]
    dam_result = await db.execute(
        text("""
        SELECT oper_date, hour_ending, zone, volume_mw, buy_sell
        FROM   dam_purchases
        WHERE  oper_date BETWEEN :start_date AND :end_date
    """),
        {"start_date": from_date, "end_date": through_date},
    )
    dam_mw: dict[tuple, float] = {}
    for r in dam_result.mappings():
        if r["zone"] in zones:
            key = (_as_date(r["oper_date"]), r["hour_ending"])
            dam_mw[key] = dam_mw.get(key, 0.0) + signed(r["volume_mw"], r["buy_sell"])

    # ── Step 4: One row per hour in the selected block ────────────────────────
    rows: list[dict] = []
    d = start
    while d <= end:
        for he in range(1, 25):
            if not _hour_in_block(d, he, block_type, full_holidays):
                continue

            load_mw = zone_load.get((d, he), 0.0)
            supply_mw = dam_mw.get((d, he), 0.0) + sum(
                signed(h["volume_mw"], h["buy_sell"])
                for h in hedges
                if h["delivery_start"] <= d
                and h["delivery_end"] >= d
                and _hour_in_block(d, he, h["block_type"], full_holidays)
            )
            net_mw = supply_mw - load_mw

            rows.append({
                "hour_ending": he,
                "date": d.strftime("%m/%d"),
                "load_mw": round(load_mw, 3),
                "supply_mw": round(supply_mw, 3),
                "net_mw": round(net_mw, 3),
            })
        d += timedelta(days=1)

    load_values = [r["load_mw"] for r in rows]
    summary = {
        "min_load_mw": round(min(load_values), 3) if load_values else 0.0,
        "max_load_mw": round(max(load_values), 3) if load_values else 0.0,
        "avg_load_mw": round(sum(load_values) / len(load_values), 3)
        if load_values
        else 0.0,
        "total_hours": len(rows),
    }

    return {
        "rows": rows,
        "summary": summary,
        "block_type": block_type,
        "load_type": load_type,
        "zones": zones,
        "criteria": criteria,
    }
