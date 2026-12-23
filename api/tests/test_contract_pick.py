"""contract_pick.pick: a bill uses the contract active for its service period. Pure, no DB."""
from datetime import date

from controllers.contract_pick import pick

NOV = (date(2026, 11, 1), date(2026, 12, 1))


def c(serial, start, end):
    return {"serial": serial, "contract_start_date": start, "contract_end_date": end}


def test_future_contract_is_never_used_for_an_earlier_period():
    rows = [c(1, "2027-07-01", "06/30/2029"), c(2, date(2026, 1, 1), "12/31/2026")]
    assert pick(rows, *NOV)["serial"] == 2


def test_expired_contract_is_not_used():
    rows = [c(1, date(2024, 1, 1), "12/31/2025"), c(2, date(2026, 1, 1), None)]
    assert pick(rows, *NOV)["serial"] == 2


def test_contract_in_force_on_service_end_wins_when_two_overlap():
    rows = [c(1, date(2026, 1, 1), "11/15/2026"), c(2, date(2026, 11, 15), "12/31/2027")]
    assert pick(rows, *NOV)["serial"] == 2


def test_partly_covering_contract_is_used_when_none_covers_the_end():
    rows = [c(1, date(2026, 1, 1), "11/20/2026")]
    assert pick(rows, *NOV)["serial"] == 1


def test_no_overlapping_contract_gives_none():
    assert pick([c(1, date(2027, 1, 1), None)], *NOV) is None
    assert pick([c(1, None, None)], *NOV) is None


def test_iso_text_end_date_is_read():
    assert pick([c(1, "2026-01-01", "2026-12-31")], *NOV)["serial"] == 1


def test_default_contract_only_when_no_other_contract_covers():
    real = {"serial": 1, "contract_start_date": date(2026, 1, 1), "contract_end_date": "12/31/2026", "account_type": None}
    default = {"serial": 2, "contract_start_date": date(2026, 1, 1), "contract_end_date": "01/01/2056", "account_type": "default"}
    assert pick([real, default], date(2026, 11, 1), date(2026, 12, 1))["serial"] == 1
    assert pick([real, default], date(2027, 2, 1), date(2027, 3, 1))["serial"] == 2
