"""After-billing exceptions: checks on bills that are made but not posted yet.

The old system ran 36 checks on its billing extract (controllers/billing.py,
_run_all_checks). The user (2026-12-24): "this is already built -- you just
have to design it in your own way and yes thats the list". These are the same
36, worked out from the engine's own bill, period, contract and enrollment
rows, for every draft bill at once.

Every check is a flag, not a hold: a person looks at the flagged bills. If a
bill is fine it is posted as it is; if not, its period is reverted, the cause
fixed, and the bill made again (user, 2026-12-22). The holds that stop posting
stay in bill_exceptions.HOLD.

Nothing is stored: the checks run each time the list is asked for, so a
reverted and remade bill is checked afresh.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers.contract_pick import pick as pick_contract

# The old system's limits, kept as they were (controllers/billing.py).
LIMITS = {
    "lmp_rate_low": Decimal("0.04"),           # 7: LMP energy $/kWh
    "lmp_rate_high": Decimal("0.08"),
    "commercial_tdsp_share": Decimal("0.30"),  # 9: TDSP vs energy charge
    "residential_low": Decimal("0.075"),       # 10: (energy + TDSP) $/kWh
    "residential_high": Decimal("0.15"),       # 11
    "commercial_high": Decimal("0.13"),        # 12: energy $/kWh
    "commercial_low": Decimal("0.036"),        # 13
    "partial_payment": Decimal("0.75"),        # 16: paid / previous balance
    "large_payment": Decimal("500"),           # 26: paid at least this ...
    "large_payment_share": Decimal("0.80"),    # ... and this share of the current charges
    "small_bill": Decimal("100"),              # 27
    "short_period_days": 27,                   # 32
}
RESIDENTIAL = {"R1"}
COMMERCIAL = {"C1", "C3"}
# Autopay codes on the contract (confirmed 2026-12-18 for the collections
# agent): 6 = ACH bank draft, C = credit card, blank = none.
CARD_CODES = {"C", "CREDITCARD"}

# (key, old check number, label). The order is the old system's.
CHECKS = [
    ("tax_is_zero", 1, "Tax is zero"),
    ("usage_billed_no_energy_charge", 2, "Usage billed, energy charge zero"),
    ("rated_usage_differs", 3, "810 kWh differs from 867 usage"),
    ("residential_grt_or_puc_missing", 4, "Residential, GRT or PUC tax missing"),
    ("residential_tax_exempt", 5, "Residential, tax exempt"),
    ("mcpe_bill", 6, "MCPE (LMP) bill"),
    ("lmp_rate_out_of_range", 7, "LMP rate under 4¢ or over 8¢"),
    ("sub_without_master", 8, "Sub with no master"),
    ("commercial_tdsp_low", 9, "Commercial TDSP under 30% of energy"),
    ("residential_price_low", 10, "Residential under 7.5¢/kWh"),
    ("residential_price_high", 11, "Residential over 15¢/kWh"),
    ("commercial_price_high", 12, "Commercial 13¢/kWh or more"),
    ("commercial_price_low", 13, "Commercial under 3.6¢/kWh"),
    ("balance_negative_or_short", 14, "Balance negative or under current charges"),
    ("zero_usage", 15, "Zero usage"),
    ("partial_payment", 16, "Partial payment"),
    ("zero_meter_fee", 17, "Zero meter fee"),
    ("first_bill", 18, "First bill"),
    ("final_bill", 19, "Final bill"),
    ("master_sub_final", 20, "Master/sub final bill"),
    ("state_tax_missing", 21, "No state tax"),
    ("card_autopay_final", 22, "Card autopay, final bill"),
    ("autopay_with_balance", 23, "Autopay with balance"),
    ("negative_meter_fee", 24, "Meter fee below zero"),
    ("rate_differs_from_contract", 25, "Billed rate differs from contract"),
    ("large_payment", 26, "Paid $500+ and 80%+ of charges"),
    ("small_paper_bill", 27, "Single bill $100 or less, not email"),
    ("multi_contract", 28, "Billed with 2+ contracts"),
    ("autopay_previous_not_paid", 29, "Autopay, previous balance not paid"),
    ("deposit_charges", 30, "Deposit charges"),
    ("first_bill_going_final", 31, "First bill is a final bill"),
    ("short_period", 32, "Under 27 days, not final"),
    ("one_day_period", 33, "One-day period"),
    ("master_sub_due_days_differ", 34, "Sub due days differ from master"),
    ("master_sub_autopay_differs", 35, "Sub autopay differs from master"),
    ("master_sub_bill_mode_differs", 36, "Sub bill mode differs from master"),
]
LABELS = {k: label for k, _, label in CHECKS}

# Not worked out yet, with the reason; shown as "Not checked yet".
OPEN = {
    # The engine bills no deposit charge, so there is nothing to find yet.
    "deposit_charges": "the engine has no deposit charges yet",
}


def _d(v) -> Optional[date]:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _m(v) -> Decimal:
    return Decimal(str(v)) if v not in (None, "") else Decimal("0")


def _s(v) -> str:
    return str(v or "").strip()


def _exempt(v) -> bool:
    s = _s(v).upper()
    return s not in ("", "0", "N", "NO", "FALSE", "0.00")


async def _fetch(db, sql: str, **params) -> list[dict]:
    stmt = text(sql)
    for k, v in params.items():
        if isinstance(v, (list, tuple, set)):
            stmt = stmt.bindparams(bindparam(k, expanding=True))
    return [dict(r) for r in (await db.execute(stmt, params)).mappings().fetchall()]


def _ratio(num: Decimal, den: Decimal) -> Optional[Decimal]:
    return num / den if den else None


async def exceptions_for(db: AsyncSession, bills: list[dict]) -> dict[int, list[str]]:
    """bills: invoice rows joined to their period (see routers/billing_engine
    review_generated). Returns the after-billing exceptions of each bill, by
    invoice id."""
    if not bills:
        return {}
    ids = [b["id"] for b in bills]
    bp_ids = [b["billing_period_id"] for b in bills]
    esis = sorted({b["esi_id"] for b in bills})

    contracts: dict = {}
    for c in await _fetch(db, "SELECT * FROM contract_renewal WHERE premise_id IN :esis AND status = 'active'",
                          esis=esis):
        contracts.setdefault(c["premise_id"], []).append(c)

    # Masters of the subs among these contracts, by the master's customer number.
    master_ids = sorted({_s(c.get("master_customer_id")) or _s(c.get("bill_to_id"))
                         for cs in contracts.values() for c in cs
                         if _s(c.get("cust_type")).lower() == "sub"} - {""})
    masters: dict = {}
    if master_ids:
        for c in await _fetch(db, """SELECT cust_id, due_days, auto_pay_type, bill_mode, contract_start_date, serial
                                     FROM contract_renewal
                                     WHERE cust_id IN :m AND cust_type = 'Master' AND status = 'active'""",
                              m=master_ids):
            k = _s(c["cust_id"])
            if k not in masters or (_d(c["contract_start_date"]) or date.min, c["serial"]) > \
                    (_d(masters[k]["contract_start_date"]) or date.min, masters[k]["serial"]):
                masters[k] = c

    taxes: dict = {}
    for t in await _fetch(db, """SELECT billing_period_id, charge_code FROM billing_period_charges
                                 WHERE billing_period_id IN :ids AND charge_source = 'tax'""", ids=bp_ids):
        taxes.setdefault(t["billing_period_id"], set()).add(t["charge_code"])

    kh: dict = {}
    for li in await _fetch(db, """SELECT billing_period_id, charge_quantity FROM edi_810_line_items
                                  WHERE billing_period_id IN :ids AND status <> 'cancelled'
                                    AND UPPER(charge_unit) = 'KH'""", ids=bp_ids):
        if _m(li["charge_quantity"]) != 0:
            kh.setdefault(li["billing_period_id"], []).append(_m(li["charge_quantity"]))

    homes: dict = {}
    for h in await _fetch(db, "SELECT esi_id, customer_id, status FROM enrollment_masterroll WHERE esi_id IN :esis",
                          esis=esis):
        homes.setdefault(h["esi_id"], []).append(h)

    # Earlier bills of the same ESI ID and customer ID (first bill = none).
    earlier = {(r["esi_id"], _s(r["account_number"])) for r in await _fetch(db, """
        SELECT DISTINCT esi_id, account_number FROM invoices
        WHERE esi_id IN :esis AND id NOT IN :ids AND account_number IS NOT NULL""", esis=esis, ids=ids)}

    out: dict = {}
    for b in bills:
        exc: list[str] = []
        add = exc.append
        esi, bp = b["esi_id"], b["billing_period_id"]
        start, end = _d(b["service_start"]), _d(b["service_end"])
        usage = _m(b["usage_kwh"]) if b["usage_kwh"] is not None else None
        energy = _m(b["energy_charge"])
        tdsp = _m(b["tdsp_total"])
        current = _m(b["total_amount"])
        paid, prev = _m(b["payments_total"]), _m(b["previous_balance"])
        cs = contracts.get(esi, [])
        c = pick_contract(cs, start, end) if start and end else None
        c = c or {}
        group = _s(c.get("plan_group")).upper()
        ctype = _s(c.get("contract_type")).upper()
        autopay = _s(c.get("auto_pay_type")).upper()
        cust_type = _s(c.get("cust_type")).lower()
        codes = taxes.get(bp, set())
        hs = homes.get(esi, [])
        final = b.get("purpose") == "ORIGINAL_FINAL" or any(h["status"] == "going_final" for h in hs)
        first = bool(_s(b["account_number"])) and (esi, _s(b["account_number"])) not in earlier

        if current and _m(b["tax_total"]) == 0:
            add("tax_is_zero")
        if usage and energy == 0:
            add("usage_billed_no_energy_charge")
        if usage is not None and any(q != usage for q in kh.get(bp, [])):
            add("rated_usage_differs")
        if group in RESIDENTIAL and not ({"MGRT", "PUCA"} <= codes):
            add("residential_grt_or_puc_missing")
        if group in RESIDENTIAL and any(_exempt(c.get(k)) for k in (
                "state_tax_exempt", "city_tax_exempt", "county_tax_exempt", "mtacda_tax_exempt",
                "spdt_tax_exempt", "spdt2_tax_exempt", "grt_tax_exempt", "puc_tax_exempt")):
            add("residential_tax_exempt")
        if ctype == "LMP":
            add("mcpe_bill")
            r = _ratio(energy, usage or Decimal(0))
            if r is not None and (r < LIMITS["lmp_rate_low"] or r > LIMITS["lmp_rate_high"]):
                add("lmp_rate_out_of_range")
        master_id = _s(c.get("master_customer_id")) or _s(c.get("bill_to_id"))
        master = masters.get(master_id) if cust_type == "sub" else None
        if cust_type == "sub" and master is None:
            add("sub_without_master")
        if group in COMMERCIAL and energy and tdsp < LIMITS["commercial_tdsp_share"] * energy:
            add("commercial_tdsp_low")
        if group in RESIDENTIAL and usage:
            r = (energy + tdsp) / usage
            if r < LIMITS["residential_low"]:
                add("residential_price_low")
            if r > LIMITS["residential_high"]:
                add("residential_price_high")
        if group in COMMERCIAL and usage:
            r = energy / usage
            if r >= LIMITS["commercial_high"]:
                add("commercial_price_high")
            if r < LIMITS["commercial_low"]:
                add("commercial_price_low")
        due = _m(b["amount_due"])
        if due < 0 or due < current:
            add("balance_negative_or_short")
        if usage is not None and usage == 0:
            add("zero_usage")
        if prev > 0 and paid > 0 and paid / prev <= LIMITS["partial_payment"]:
            add("partial_payment")
        if _m(b["meter_fee"]) == 0:
            add("zero_meter_fee")
        if first:
            add("first_bill")
        if final:
            add("final_bill")
            if cust_type in ("master", "sub"):
                add("master_sub_final")
            if autopay in CARD_CODES:
                add("card_autopay_final")
        if current and "STATE_TAX" not in codes:
            add("state_tax_missing")
        if autopay and due != current:
            add("autopay_with_balance")
        if _m(b["meter_fee"]) < 0:
            add("negative_meter_fee")
        billed_rate, contract_rate = b.get("contract_rate"), c.get("contract_rate")
        if billed_rate is not None and _s(contract_rate):
            try:
                if _m(billed_rate) != Decimal(_s(contract_rate)):
                    add("rate_differs_from_contract")
            except ArithmeticError:
                add("rate_differs_from_contract")
        if paid >= LIMITS["large_payment"] and paid >= LIMITS["large_payment_share"] * current:
            add("large_payment")
        if (cust_type in ("", "standalone") and _s(c.get("bill_mode")).lower() != "email"
                and current <= LIMITS["small_bill"]):
            add("small_paper_bill")
        overlapping = [x for x in cs if (x.get("account_type") or "").lower() != "default"
                       and _d(x.get("contract_start_date")) and start and end
                       and _d(x["contract_start_date"]) < end
                       and (_d(x.get("contract_end_date")) is None or _d(x["contract_end_date"]) > start)]
        if len(overlapping) >= 2:
            add("multi_contract")
        if autopay and prev > 0 and paid != prev:
            add("autopay_previous_not_paid")
        if first and final:
            add("first_bill_going_final")
        days = b.get("billing_days")
        if days is None and start and end:
            days = (end - start).days
        if not final and days is not None and days < LIMITS["short_period_days"]:
            add("short_period")
        if days is not None and days <= 1:
            add("one_day_period")
        if master is not None:
            if c.get("due_days") is not None and master.get("due_days") is not None \
                    and int(c["due_days"]) != int(master["due_days"]):
                add("master_sub_due_days_differ")
            if autopay != _s(master.get("auto_pay_type")).upper():
                add("master_sub_autopay_differs")
            if _s(c.get("bill_mode")).lower() != _s(master.get("bill_mode")).lower():
                add("master_sub_bill_mode_differs")

        out[b["id"]] = exc
    return out


def hold_flags(flags) -> list[str]:
    """The period's stored flags, as a list."""
    if isinstance(flags, str):
        try:
            return json.loads(flags) or []
        except ValueError:
            return []
    return list(flags or [])
