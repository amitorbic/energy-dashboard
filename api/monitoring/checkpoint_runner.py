"""
monitoring/checkpoint_runner.py
─────────────────────────────────
Nightly sanity checks for the forecast engine ("layer cake"). Each checkpoint
scores itself GREEN / YELLOW / RED and the result is upserted into
forecast_checkpoints (one row per checkpoint_id per run_date).

Checkpoint 1 — Company Forecast Check
  What the Position screen serves for the next day (ERCOT's pre-delivery forecast x this
  company's own shape x its volume level) against the company's own settled load, for the
  latest settled days. Also fails if the company shape or volume level is missing or stale.

Checkpoint 2 — Historical Backtest
  Rebuilds the Layer-1 DNA baseline from ercot_load_history using only data
  strictly before a randomly chosen date (bounded to the range that
  ercot_load_history actually has data for, minus a 30-day buffer from the
  most recent date), then compares the reconstructed ERCOT-wide day total
  against the actual total for that date.

Checkpoint 3 — Energy Balance Sanity
  Implied annual growth rate between forecast_growth_factors' base year
  (2025) and 2035 — catches a corrupted/mis-scaled growth build.

Checkpoint 4 — Portfolio Ratio Check
  Current portfolio annual MWh as a share of ERCOT's 2025 annual MWh,
  compared against the same ratio from portfolio_load_annual's prior year
  (if available) to catch runaway growth/shrink in the customer_share input.

Run: python monitoring/checkpoint_runner.py
"""

import asyncio
import json
import logging
import os
import random
import statistics
import sys
import urllib.parse
from datetime import date, timedelta
from decimal import Decimal

import aiomysql
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from utils.company_shape import LEVEL_MAX_AGE
from utils.zone_mapping import DB_COL_TO_ZONE, weather_to_load, get_load_zones

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

DB_CONFIG = dict(
    host=os.getenv("DB_HOST", "localhost"),
    port=int(os.getenv("DB_PORT", 3306)),
    user=os.getenv("DB_USER", "root"),
    password=urllib.parse.unquote(os.getenv("DB_PASSWORD", "")),
    db=os.getenv("DB_NAME"),
    charset="utf8mb4",
    autocommit=False,
)
if not DB_CONFIG["db"]:
    raise SystemExit("ERROR: DB_NAME environment variable is not set. Set it before running this script.")

BASE_YEAR = 2025
GROWTH_END_YEAR = 2035
GROWTH_EXPONENT_YEARS = 9  # (year10/year1)^(1/9) - 1, per spec

OUTLIER_THRESHOLD = 3.0
WEATHER_COLS = list(DB_COL_TO_ZONE.keys())  # coast, east, far_west, north, north_central, south_central, southern, west

CHECKPOINT_NAMES = {
    1: "Company Forecast Check",
    2: "Historical Backtest",
    3: "Energy Balance Sanity",
    4: "Portfolio Ratio Check",
}


def to_float(val) -> float:
    if val is None:
        return 0.0
    if isinstance(val, Decimal):
        return float(val)
    return float(val)


def remove_outliers(values: list[float]) -> list[float]:
    if len(values) < 4:
        return values
    mean = statistics.mean(values)
    stdev = statistics.stdev(values)
    if stdev == 0:
        return values
    return [v for v in values if abs(v - mean) <= OUTLIER_THRESHOLD * stdev]


def grade(score: float, green_max: float, yellow_max: float) -> str:
    if score <= green_max:
        return "GREEN"
    if score <= yellow_max:
        return "YELLOW"
    return "RED"


async def live_contract_mwh_by_zone(conn, on_day: date) -> dict:
    """
    Annual MWh per load zone of the contracts live on `on_day` -- the same portfolio size the
    Position screen's forecast uses (customer_forecast_dates + future_forecast_dates), not the
    pre-built portfolio_load_annual table, which can lag the contracts.
    """
    out: dict = {}
    async with conn.cursor() as cur:
        await cur.execute(
            """
            SELECT load_zone, SUM(annual_kwh) / 1000.0 FROM (
                SELECT load_zone, annual_kwh FROM customer_forecast_dates
                WHERE  load_zone IS NOT NULL AND annual_kwh IS NOT NULL
                  AND  forecast_end_date >= %s
                UNION ALL
                SELECT load_zone, annual_kwh FROM future_forecast_dates
                WHERE  load_zone IS NOT NULL AND annual_kwh IS NOT NULL
                  AND  forecast_start_date <= %s AND forecast_end_date >= %s
            ) c GROUP BY load_zone
            """,
            (on_day, on_day, on_day),
        )
        for zone, mwh in await cur.fetchall():
            out[zone] = to_float(mwh)
    return out


# ── Checkpoint 1 — Company Forecast Check ───────────────────────────────────
def pick_publication(rows: list) -> dict:
    """{(delivery_date, he): row} -- one publication per hour, never an average: the pre-7 AM one
    if there is one (latest of those), otherwise the latest. rows: (delivery_date, he, publish_time, values)."""
    chosen: dict = {}
    for d, he, ptime, values in rows:
        before_7 = ptime < timedelta(hours=7)
        key = (d, int(he))
        best = chosen.get(key)
        if best is None or (before_7, ptime) > (best[0], best[1]):
            chosen[key] = (before_7, ptime, values)
    return {k: v[2] for k, v in chosen.items()}


def forecast_day_mwh(lfc_by_he: dict, d: date, share: dict, level: dict) -> dict:
    """{zone: MWh} for one day: ERCOT zone MW x the company's share x its volume level.
    lfc_by_he: {he: {zone: MW}}. Returns {} unless all 24 hours are there."""
    if any(he not in lfc_by_he for he in range(1, 25)):
        return {}
    out: dict = {}
    for he in range(1, 25):
        for zone, mw in lfc_by_he[he].items():
            s = share.get((zone, d.month, d.weekday(), he))
            if s is None:
                continue
            out[zone] = out.get(zone, 0.0) + mw * s * level.get(zone, 1.0)
    return out


def grade_company_forecast(level_age_days, has_shape: bool, errors: list) -> tuple:
    """(status, message). Staleness and accuracy each can fail it; the worse one wins."""
    problems, status = [], "GREEN"
    rank = {"GREEN": 0, "YELLOW": 1, "RED": 2}

    def worse(new):
        nonlocal status
        if rank[new] > rank[status]:
            status = new

    if not has_shape:
        problems.append("no company load shape has been built yet")
        worse("RED")
    elif level_age_days is None:
        problems.append("no volume level yet, so the shape runs at 1.0")
        worse("RED")
    elif level_age_days > LEVEL_MAX_AGE:
        problems.append(f"volume level is {level_age_days} days old (forecast ignores it after {LEVEL_MAX_AGE})")
        worse("RED")
    elif level_age_days > LEVEL_MAX_AGE // 2:
        problems.append(f"volume level is {level_age_days} days old")
        worse("YELLOW")

    if errors:
        avg = statistics.mean(errors)
        worse(grade(avg, 5.0, 10.0))
        problems.append(f"avg error {avg:.2f}% over {len(errors)} settled day(s)")
    else:
        problems.append("no settled day could be compared with a published ERCOT forecast")
        worse("YELLOW")
    return status, "; ".join(problems).capitalize() + "."


async def checkpoint_1_company_forecast(conn) -> dict:
    """What the Position screen serves for the next-day forecast (ERCOT's forecast x this
    company's own shape x its volume level) against this company's own settled load."""
    today = date.today()
    share: dict = {}
    level: dict = {}
    level_to = None
    has_shape = False
    async with conn.cursor() as cur:
        try:
            await cur.execute(
                "SELECT zone, month, day_of_week, hour_ending, avg_share FROM rep_load_shape WHERE rep_id = 'default'")
            for z, m, w, he, v in await cur.fetchall():
                share[(z, int(m), int(w), int(he))] = to_float(v)
            has_shape = bool(share)
            await cur.execute("SELECT zone, level, window_to FROM rep_load_level WHERE rep_id = 'default'")
            for z, v, wt in await cur.fetchall():
                level[z] = to_float(v)
                level_to = wt if level_to is None else max(level_to, wt)
        except Exception as e:  # tables missing -> treated as "no shape"
            log.warning("CP1: company shape tables unreadable: %s", e)
    level_age = (today - level_to).days if level_to else None

    # Settled company load: latest-loaded run per day and zone, whole days only.
    days: dict = {}
    async with conn.cursor() as cur:
        await cur.execute("SELECT MAX(oper_date) FROM portfolio_load_with_losses")
        last = (await cur.fetchone())[0]
        if last is None or (today - last).days > LEVEL_MAX_AGE:
            # Nothing recent to grade against: not a forecast failure, just no data yet.
            newest = f"newest settled day is {last.isoformat()}" if last else "no settled load loaded"
            return {
                "status": "YELLOW",
                "score": None,
                "threshold_green": 5.0,
                "threshold_red": 10.0,
                "message": f"Waiting for company data: {newest}; nothing newer than {LEVEL_MAX_AGE} days to check the forecast against.",
                "details": {"days": [], "newest_settled_day": last, "waiting_for_data": True},
            }
        if last:
            await cur.execute(
                "SELECT oper_date, settlement_zone, settlement_run, interval_ending, mwh, loaded_at "
                "FROM portfolio_load_with_losses WHERE oper_date > %s",
                (last - timedelta(days=7),),
            )
            runs: dict = {}
            loaded: dict = {}
            for d, zone, run, interval, mwh, at in await cur.fetchall():
                runs.setdefault((d, zone), {}).setdefault(run, {})[interval] = to_float(mwh)
                loaded[(d, zone, run)] = max(at, loaded.get((d, zone, run), at))
            for (d, zone), by_run in runs.items():
                run = max(by_run, key=lambda r: loaded[(d, zone, r)])
                if len(by_run[run]) >= 96:
                    days.setdefault(d, {})[zone] = sum(by_run[run].values())

    per_day, errors = [], []
    if days:
        async with conn.cursor() as cur:
            await cur.execute(
                f"SELECT delivery_date, hour_ending, publish_time, {', '.join(WEATHER_COLS)} "
                "FROM ercot_lfc_history WHERE delivery_date IN (" + ",".join(["%s"] * len(days)) + ") "
                "AND publish_date = delivery_date - INTERVAL 1 DAY",
                tuple(days),
            )
            raw = []
            for row in await cur.fetchall():
                grouped: dict = {}
                for col, val in zip(WEATHER_COLS, row[3:]):
                    lz = weather_to_load(DB_COL_TO_ZONE[col])
                    if val is not None and lz:
                        grouped[lz] = grouped.get(lz, 0.0) + to_float(val)
                raw.append((row[0], row[1], row[2], grouped))
        picked = pick_publication(raw)
        for d in sorted(days):
            lfc_by_he = {he: z for (dd, he), z in picked.items() if dd == d}
            fc = forecast_day_mwh(lfc_by_he, d, share, level)
            zones = [z for z in days[d] if z in fc]
            if not zones:
                continue
            actual = sum(days[d][z] for z in zones)
            forecast = sum(fc[z] for z in zones)
            if not actual:
                continue
            err = abs(forecast - actual) / actual * 100
            errors.append(err)
            per_day.append({"date": d.isoformat(), "forecast_mwh": round(forecast, 2),
                            "settled_mwh": round(actual, 2), "error_pct": round(err, 2)})

    status, message = grade_company_forecast(level_age, has_shape, errors)
    return {
        "status": status,
        "score": round(statistics.mean(errors), 4) if errors else None,
        "threshold_green": 5.0,
        "threshold_red": 10.0,
        "message": message,
        "details": {"days": per_day, "level_window_to": level_to, "level_age_days": level_age,
                    "settled_days_found": len(days)},
    }


# ── Checkpoint 2 — Historical Backtest ──────────────────────────────────────
async def checkpoint_2_backtest(conn) -> dict:
    async with conn.cursor() as cur:
        await cur.execute("SELECT MIN(oper_date), MAX(oper_date) FROM ercot_load_history")
        min_date, max_date = await cur.fetchone()

    if not min_date or not max_date:
        return {
            "status": "RED",
            "score": None,
            "threshold_green": 5.0,
            "threshold_red": 10.0,
            "message": "No ercot_load_history data available to backtest against.",
            "details": {},
        }

    upper_bound = max_date - timedelta(days=30)
    if upper_bound < min_date:
        upper_bound = min_date

    days_range = (upper_bound - min_date).days
    backtest_date = min_date + timedelta(days=random.randint(0, days_range)) if days_range > 0 else min_date
    days_back = (date.today() - backtest_date).days
    month = backtest_date.month
    dow = backtest_date.weekday()  # 0=Monday..6=Sunday, matches MySQL WEEKDAY()

    select_cols = ", ".join(WEATHER_COLS)
    async with conn.cursor() as cur:
        await cur.execute(
            f"""
            SELECT hour_ending, {select_cols}
            FROM   ercot_load_history
            WHERE  oper_date < %s
              AND  MONTH(oper_date) = %s
              AND  WEEKDAY(oper_date) = %s
            """,
            (backtest_date, month, dow),
        )
        rows = await cur.fetchall()

    groups: dict[tuple, list[float]] = {}
    for row in rows:
        hour_ending = int(row[0])
        for i, col in enumerate(WEATHER_COLS):
            val = row[1 + i]
            if val is None:
                continue
            groups.setdefault((col, hour_ending), []).append(to_float(val))

    forecast_total = 0.0
    for (_col, _he), values in groups.items():
        clean = remove_outliers(values)
        if clean:
            forecast_total += statistics.mean(clean)

    async with conn.cursor() as cur:
        await cur.execute(
            f"""
            SELECT ercot_total, {select_cols}
            FROM   ercot_load_history
            WHERE  oper_date = %s
            """,
            (backtest_date,),
        )
        actual_rows = await cur.fetchall()

    actual_total = 0.0
    for row in actual_rows:
        ercot_total = row[0]
        if ercot_total is not None:
            actual_total += to_float(ercot_total)
        else:
            actual_total += sum(to_float(v) for v in row[1:] if v is not None)

    details = {
        "backtest_date": backtest_date.isoformat(),
        "days_back": days_back,
        "forecast_mwh": round(forecast_total, 2),
        "actual_mwh": round(actual_total, 2),
        "sample_hours_with_actuals": len(actual_rows),
    }

    if not actual_total:
        return {
            "status": "RED",
            "score": None,
            "threshold_green": 5.0,
            "threshold_red": 10.0,
            "message": f"No actual ercot_load_history data found for backtest date {backtest_date.isoformat()}.",
            "details": details,
        }

    deviation = abs(forecast_total - actual_total) / actual_total * 100
    status = grade(deviation, 5.0, 10.0)
    return {
        "status": status,
        "score": round(deviation, 4),
        "threshold_green": 5.0,
        "threshold_red": 10.0,
        "message": f"DNA backtest for {backtest_date.isoformat()} deviated {deviation:.2f}% from actual.",
        "details": details,
    }


# ── Checkpoint 3 — Energy Balance Sanity ────────────────────────────────────
async def checkpoint_3_energy_balance(conn) -> dict:
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT load_zone, MAX(base_total) FROM forecast_growth_factors "
            "WHERE base_year = %s GROUP BY load_zone",
            (BASE_YEAR,),
        )
        year1_by_zone = {r[0]: to_float(r[1]) for r in await cur.fetchall()}

    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT load_zone, year_total FROM forecast_growth_factors WHERE forecast_year = %s",
            (GROWTH_END_YEAR,),
        )
        year10_by_zone = {r[0]: to_float(r[1]) for r in await cur.fetchall()}

    year1_total = sum(year1_by_zone.values())
    year10_total = sum(year10_by_zone.values())

    details = {
        "base_year": BASE_YEAR,
        "end_year": GROWTH_END_YEAR,
        "year1_total_mwh": round(year1_total, 2),
        "year10_total_mwh": round(year10_total, 2),
    }

    if not year1_total or not year10_total:
        return {
            "status": "RED",
            "score": None,
            "threshold_green": None,
            "threshold_red": None,
            "message": f"Missing forecast_growth_factors data for {BASE_YEAR} or {GROWTH_END_YEAR}.",
            "details": details,
        }

    annual_growth_rate = (year10_total / year1_total) ** (1 / GROWTH_EXPONENT_YEARS) - 1

    if 0.01 <= annual_growth_rate <= 0.15:
        status = "GREEN"
    elif 0.005 <= annual_growth_rate <= 0.20:
        status = "YELLOW"
    else:
        status = "RED"

    return {
        "status": status,
        "score": round(annual_growth_rate, 4),
        "threshold_green": 0.15,
        "threshold_red": 0.20,
        "message": f"Implied annual growth rate {annual_growth_rate * 100:.2f}% ({BASE_YEAR}->{GROWTH_END_YEAR}).",
        "details": details,
    }


# ── Checkpoint 4 — Portfolio Ratio Check ────────────────────────────────────
async def checkpoint_4_portfolio_ratio(conn) -> dict:
    current_portfolio_mwh = sum((await live_contract_mwh_by_zone(conn, date.today())).values())

    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT load_zone, MAX(base_total) FROM forecast_growth_factors "
            "WHERE base_year = %s GROUP BY load_zone",
            (BASE_YEAR,),
        )
        ercot_annual_2025 = sum(to_float(r[1]) for r in await cur.fetchall())

    details = {
        "current_portfolio_mwh": round(current_portfolio_mwh, 2),
        "ercot_annual_mwh_2025": round(ercot_annual_2025, 2),
    }

    if not ercot_annual_2025:
        return {
            "status": "RED",
            "score": None,
            "threshold_green": None,
            "threshold_red": None,
            "message": f"Missing forecast_growth_factors base_year={BASE_YEAR} data.",
            "details": details,
        }

    ratio = current_portfolio_mwh / ercot_annual_2025
    details["ratio"] = round(ratio, 6)

    baseline_year = date.today().year - 1
    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT SUM(annual_mwh) FROM portfolio_load_annual WHERE year = %s",
            (baseline_year,),
        )
        row = await cur.fetchone()
        historical_portfolio_mwh = to_float(row[0]) if row and row[0] is not None else 0.0

    async with conn.cursor() as cur:
        await cur.execute(
            "SELECT SUM(year_total) FROM forecast_growth_factors WHERE forecast_year = %s",
            (baseline_year,),
        )
        row = await cur.fetchone()
        historical_ercot_mwh = to_float(row[0]) if row and row[0] is not None else 0.0

    details["baseline_year"] = baseline_year
    details["historical_portfolio_mwh"] = round(historical_portfolio_mwh, 2)
    details["historical_ercot_mwh"] = round(historical_ercot_mwh, 2)

    if not historical_portfolio_mwh or not historical_ercot_mwh:
        return {
            "status": "GREEN",
            "score": round(ratio, 4),
            "threshold_green": 50.0,
            "threshold_red": 50.0,
            "message": f"No historical baseline available for {baseline_year} — reporting current ratio only.",
            "details": details,
        }

    historical_ratio = historical_portfolio_mwh / historical_ercot_mwh
    details["historical_ratio"] = round(historical_ratio, 6)
    drift_pct = abs(ratio - historical_ratio) / historical_ratio * 100
    details["drift_pct"] = round(drift_pct, 2)

    status = "GREEN" if drift_pct <= 50.0 else "RED"
    return {
        "status": status,
        "score": round(ratio, 4),
        "threshold_green": 50.0,
        "threshold_red": 50.0,
        "message": f"Portfolio/ERCOT ratio drifted {drift_pct:.2f}% from the {baseline_year} baseline.",
        "details": details,
    }


CHECKPOINT_FUNCS = {
    1: checkpoint_1_company_forecast,
    2: checkpoint_2_backtest,
    3: checkpoint_3_energy_balance,
    4: checkpoint_4_portfolio_ratio,
}


# ── Persist + orchestrate ────────────────────────────────────────────────────
UPSERT_SQL = """
    INSERT INTO forecast_checkpoints
        (checkpoint_id, checkpoint_name, run_date, status, score,
         threshold_green, threshold_red, message, details)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON DUPLICATE KEY UPDATE
        status          = VALUES(status),
        score           = VALUES(score),
        threshold_green = VALUES(threshold_green),
        threshold_red   = VALUES(threshold_red),
        message         = VALUES(message),
        details         = VALUES(details),
        created_at      = CURRENT_TIMESTAMP
"""


async def run_checkpoint(conn, checkpoint_id: int, run_date: date):
    name = CHECKPOINT_NAMES[checkpoint_id]
    try:
        result = await CHECKPOINT_FUNCS[checkpoint_id](conn)
    except Exception as e:
        log.exception("Checkpoint %d (%s) failed", checkpoint_id, name)
        result = {
            "status": "RED",
            "score": None,
            "threshold_green": None,
            "threshold_red": None,
            "message": f"Checkpoint failed: {e}",
            "details": {},
        }

    async with conn.cursor() as cur:
        await cur.execute(
            UPSERT_SQL,
            (
                checkpoint_id,
                name,
                run_date,
                result["status"],
                result["score"],
                result["threshold_green"],
                result["threshold_red"],
                result["message"],
                json.dumps(result["details"], default=str),
            ),
        )
    await conn.commit()

    log.info("Checkpoint %d [%s] -> %s  %s", checkpoint_id, name, result["status"], result["message"])
    return result


async def run():
    run_date = date.today()
    conn = await aiomysql.connect(**DB_CONFIG)
    try:
        for checkpoint_id in (1, 2, 3, 4):
            await run_checkpoint(conn, checkpoint_id, run_date)
    finally:
        conn.close()

    log.info("Forecast checkpoint run complete for %s.", run_date.isoformat())


def main():
    try:
        asyncio.run(run())
    except Exception as e:
        log.error("Checkpoint runner failed: %s", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
