import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bill_features as f  # noqa: E402


def customer(cid, pays, start="2015-01-05", charge=100.0, paid_after=20):
    """Monthly $100 bills; pays[i] is what is paid between bill i and bill i+1."""
    rows, bal, d = [], 0.0, pd.Timestamp(start)
    prev, last = 0.0, None
    for i in range(len(pays) + 1):
        due = bal - prev + charge
        rows.append(dict(
            bill_to=None, cust_type=None, cust_id=cid, bill_no=f"{cid}{i:03}", bill_date=str(d.date()),
            due_date=str((d + pd.Timedelta(days=16)).date()), service_start=str((d - pd.Timedelta(days=31)).date()),
            bal_fwd=bal, curr=charge, adj=0.0, pay=prev, due=due, deposit=0.0, usage=1000.0, last_paid=last,
            autopay=None, bill_mode="Email", contract_type="Fixed Rate", plan_group="C1",
            load_profile="BUSMEDLF_COAST_IDR", credit_rating=None, cust_status="Active"))
        if i < len(pays):
            prev = pays[i]
            last = str((d + pd.Timedelta(days=paid_after)).date()) if prev else last
        bal, d = due, d + pd.Timedelta(days=30)
    return pd.DataFrame(rows)


def test_outcome_late_then_paid_and_never_paid():
    good = f.build(customer("A", [100] * 5))              # 4 days late each month
    assert good.late.iloc[:5].eq(True).all() and good.unpaid.iloc[:4].eq(0).all()
    bad = f.build(customer("B", [100, 100, 0, 0, 0]))
    assert bad.unpaid.iloc[:4].tolist() == [0, 0, 1, 1]
    assert bad.unpaid.iloc[4:].isna().all()               # outcome not known yet


def test_skipping_one_bill_then_catching_up_is_not_unpaid():
    r = f.build(customer("A", [100, 0, 200, 100, 100]))
    assert r.missed_next.iloc[1] == 1 and r.unpaid.iloc[1] == 0


def net_off(b, i, amount, last_paid):
    """Show a payment as a lower balance brought forward instead of in `pay`."""
    b = b.copy()
    b.loc[i, ["bal_fwd", "pay"]] = [b.due[i - 1] - amount, 0.0]
    b.loc[i, "last_paid"] = last_paid
    b.loc[i, "due"] = b.bal_fwd[i] + b.curr[i]
    return b


def test_payment_taken_off_the_balance_counts_as_paid():
    b = customer("A", [100, 100, 0])
    paid = f.build(net_off(b, 3, 100, "2015-03-28"))      # 7 days after the due date
    assert paid.late.iloc[2] == True and paid.missed_next.iloc[2] == 0  # noqa: E712


def test_lower_balance_without_a_payment_date_stays_unknown():
    b = customer("A", [100, 100, 0])
    r = f.build(net_off(b, 3, 100, b.last_paid[2]))
    assert np.isnan(r.missed_next.iloc[2]) and np.isnan(r.serious.iloc[2])


def test_autopay_customers_are_not_on_the_list():
    b = customer("A", [100] * 5)
    assert len(f.late_bills(f.build(b))) == 5
    assert f.late_bills(f.build(b.assign(autopay="C"))).empty


def test_customer_who_leaves_owing_is_serious_and_a_payer_who_leaves_is_not():
    stays = customer("C", [100] * 10)
    r = f.build(pd.concat([stays, customer("A", [100, 100, 0]), customer("B", [100, 100, 100])]))
    a, b = r[r.cust_id == "A"].serious.tolist(), r[r.cust_id == "B"].serious.tolist()
    assert a[:3] == [0, 0, 1] and b[:3] == [0, 0, 0]
    assert np.isnan(a[3]) and np.isnan(b[3])              # final bill: never known


def test_recent_silence_is_not_counted_as_leaving():
    r = f.build(customer("A", [100, 100, 0]))             # the data simply ends here
    assert np.isnan(r.serious.iloc[2])


def test_bills_paid_in_time_are_not_on_the_list():
    assert f.late_bills(f.build(customer("A", [100] * 5, paid_after=10))).empty


def test_reissued_bill_counts_once_and_latest_wins():
    b = customer("A", [100] * 4)
    again = b.iloc[[2]].assign(bill_no="A9", bill_date="2015-03-08", curr=90.0)
    c = f.cycles(pd.concat([b, again]))
    assert len(c) == 5 and c.curr.iloc[2] == 90


def test_missing_month_gives_no_outcome():
    b = customer("A", [100] * 5).drop(index=2)
    r = f.build(b)
    assert np.isnan(r.unpaid.iloc[1]) and np.isnan(r.unpaid.iloc[0])


def test_features_do_not_see_the_future():
    b = pd.concat([customer("A", [100, 0, 50, 300, 0, 0, 100]), customer("B", [0, 100, 0, 0, 100, 100, 0])
                   .assign(bill_to="A")], ignore_index=True)
    full = f.build(b).set_index("bill_no")
    for cut in sorted(b.bill_date.unique()):
        now = f.build(b[b.bill_date <= cut]).set_index("bill_no")
        pd.testing.assert_frame_equal(now[f.FEATURES], full.loc[now.index, f.FEATURES])


def test_closing_month_is_not_loaded(tmp_path):
    import sqlite3
    b = customer("A", [100] * 3, start="2021-10-20")      # bills 10-20, 11-19, 12-19, 01-18
    extra = ["bill_to", "cust_type", "autopay", "credit_rating"]
    with sqlite3.connect(tmp_path / "bills.sqlite") as c:
        b.astype({k: "object" for k in extra}).to_sql("bill", c, index=False)
    c.close()
    assert f.load(tmp_path / "bills.sqlite").bill_date.max() == "2021-12-19"


def test_last_weeks_without_time_for_an_outcome_are_left_out():
    import bill_train as t
    r = pd.DataFrame({"decision": pd.to_datetime(["2021-09-01", "2021-12-01", "2021-09-01"]),
                      "serious": [1, 0, np.nan]})
    assert t.complete(r, "serious").index.tolist() == [0]
