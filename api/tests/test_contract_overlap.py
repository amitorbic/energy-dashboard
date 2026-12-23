"""Energy split across contracts; contracts on the same days hold the bill. Pure, no DB."""
from datetime import date
from decimal import Decimal

from controllers.billing_engine import _compute_energy_from_segments
from controllers.bill_exceptions import CONTRACT_OVERLAP, HOLD, REVERT_ONLY


def seg(rate, a, b):
    return {"rate_str": rate, "other": None, "c_start": a, "ov_start": a, "ov_end": b, "seg_days": (b - a).days}


def test_switch_mid_period_splits_energy_and_does_not_hold():
    m = _compute_energy_from_segments(
        [seg("0.062", date(2026, 11, 1), date(2026, 11, 15)), seg("0.09", date(2026, 11, 15), date(2026, 12, 1))],
        30, Decimal("1200"))
    assert m["energy_charge"] == Decimal("92.32")
    assert CONTRACT_OVERLAP not in m["flags"]


def test_three_contracts_split_energy():
    m = _compute_energy_from_segments(
        [seg("0.06", date(2026, 11, 1), date(2026, 11, 11)), seg("0.07", date(2026, 11, 11), date(2026, 11, 21)),
         seg("0.08", date(2026, 11, 21), date(2026, 12, 1))], 30, Decimal("1200"))
    assert m["energy_charge"] == Decimal("84.00")
    assert len(m["energy_rows"]) == 3 and CONTRACT_OVERLAP not in m["flags"]


def test_same_days_on_two_contracts_hold_the_bill():
    m = _compute_energy_from_segments(
        [seg("0.062", date(2026, 11, 1), date(2026, 12, 1)), seg("0.09", date(2026, 11, 1), date(2026, 12, 1))],
        30, Decimal("1200"))
    assert CONTRACT_OVERLAP in m["flags"] and CONTRACT_OVERLAP in HOLD and CONTRACT_OVERLAP in REVERT_ONLY
