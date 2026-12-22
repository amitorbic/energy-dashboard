"""One row per late bill, built from the daily billing extracts (bills.sqlite).

Moment scored: GRACE days after the due date, for bills not fully paid by then.
Customers on autopay are left out: their "late" bills are mostly drafts in transit.
A payment shows up in one of two ways on the next bill: in `pay`, or already taken off
the balance brought forward. Both count; a lower balance without a newer last-payment
date is unexplained, so that bill's outcome is left unknown.
Two outcomes, with payments counted against the oldest debt first:
  missed_next  still open when the next bill is issued (about 11 days later)
  serious      still open after the bill that follows too (about six weeks), or the
               customer stopped being billed while this bill was still open
Leaving out customers who stop being billed would hide most of the worst payers.
Features use only this bill and earlier ones.
"""
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

DB = Path.home() / "Desktop/Customer_csr/billing_extracts/bills.sqlite"
LAST_DAY = "2021-12-31"  # the company closed in January 2022; that month is not normal billing
GRACE = 3           # days after the due date when the list is made
MIN_DUE = 20        # smaller balances are not chased
GONE = 60           # days without a new bill before a customer counts as gone
OUTCOME_DAYS = 80   # by then both outcomes are known
OPEN = 0.05         # a bill counts as open if more than 5% (and $5) is unpaid
NUMERIC = [
    "due", "curr", "carried", "carried_share", "deposit", "adj", "terms", "cycles", "month",
    "due_vs_usual", "usage_vs_usual", "paid_share_prev", "late_days_prev", "days_since_paid",
    "missed_prev", "missed_3", "missed_6", "missed_12", "late_rate_6", "late_rate_12",
    "late_days_6", "late_days_max_6", "carried_mean_6", "long_unpaid_12", "payer_accounts",
    "payer_missed_rate",
]
CATEGORICAL = ["cust_type", "contract_type", "load_class", "zone", "plan_group",
               "bill_mode", "cust_status", "credit_rating"]
FEATURES = NUMERIC + CATEGORICAL


def load(db=DB):
    cols = ("bill_to,cust_type,cust_id,bill_no,bill_date,due_date,service_start,bal_fwd,curr,adj,pay,due,"
            "deposit,usage,last_paid,autopay,bill_mode,contract_type,plan_group,load_profile,"
            "credit_rating,cust_status")
    with sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True, timeout=60) as c:
        return pd.read_sql(f"select {cols} from bill where bill_date <= ?", c, params=[LAST_DAY])


def cycles(b):
    """One row per customer and billing period: the latest reissue of each bill."""
    b = b.copy()
    for k in ("bill_date", "due_date", "service_start", "last_paid"):
        b[k] = pd.to_datetime(b[k], errors="coerce")
    b = b.dropna(subset=["cust_id", "bill_date", "due_date", "service_start"])
    b = b.sort_values(["cust_id", "service_start", "bill_date", "bill_no"], kind="stable")
    return b.drop_duplicates(["cust_id", "service_start"], keep="last").reset_index(drop=True)


def still_open(rest, due):
    return rest > np.maximum(5, OPEN * due)


def build(b):
    b = cycles(b)
    g = b.groupby("cust_id", sort=False)
    nxt = lambda k, n=1: g[k].shift(-n)     # noqa: E731
    prv = lambda k, n=1: g[k].shift(n)      # noqa: E731
    days = lambda a, z: (a - z).dt.days     # noqa: E731

    # what was paid between this bill and the next, however the next bill shows it
    net = b.due - nxt("bal_fwd")
    newer = nxt("last_paid").notna() & (b.last_paid.isna() | (nxt("last_paid") > b.last_paid))
    link = days(nxt("bill_date"), b.bill_date).between(20, 45) & ((net < 0.02) | newer)
    b["link"] = link
    b["paid_after"] = (nxt("pay") + net).where(link)
    link2 = link & g["link"].shift(-1, fill_value=False)
    b["decision"] = b.due_date + pd.Timedelta(days=GRACE)
    rest1 = b.due - b.paid_after
    in_time = link & ~still_open(rest1, b.due) & (nxt("last_paid") <= b.decision)
    b["late"] = (link & ~in_time).where(link)
    b["unpaid"] = still_open(rest1 - g["paid_after"].shift(-1), b.due).astype(float).where(link2)
    b["missed_next"] = still_open(rest1, b.due).astype(float).where(link)
    gone = nxt("bill_date", 2).isna() & (nxt("bill_date") <= b.bill_date.max() - pd.Timedelta(days=GONE))
    b["left_owing"] = link & gone & b.missed_next.eq(1)
    b["serious"] = b.unpaid.mask(b.missed_next.eq(0), 0.0).mask(b.left_owing, 1.0)

    # what the current bill says about the previous one
    back = prv("link").eq(True)
    b["carried"] = (b.bal_fwd - b.pay).clip(lower=0)
    b["carried_share"] = b.carried / b.due.where(b.due > 1)
    b["paid_share_prev"] = (prv("paid_after") / prv("due").where(prv("due") > 1)).clip(0, 2)
    b["missed_prev"] = prv("missed_next").where(back)
    paid = back & b.last_paid.gt(prv("bill_date"))
    b["late_days_prev"] = days(b.last_paid, prv("due_date")).where(paid).clip(-30, 60)
    b["days_since_paid"] = days(b.bill_date, b.last_paid).clip(0, 400)
    b["was_late"] = prv("late").where(back).astype(float)
    b["long_known"] = prv("unpaid", 2)
    b["terms"] = days(b.due_date, b.bill_date)
    b["cycles"] = g.cumcount()
    b["month"] = b.bill_date.dt.month

    g = b.groupby("cust_id", sort=False)

    def roll(k, n, how="mean"):
        r = getattr(g[k].rolling(n, min_periods=1), how)()
        return r.reset_index(level=0, drop=True).reindex(b.index)

    for n in (3, 6, 12):
        b[f"missed_{n}"] = roll("missed_prev", n)
    for n in (6, 12):
        b[f"late_rate_{n}"] = roll("was_late", n)
    b["late_days_6"], b["late_days_max_6"] = roll("late_days_prev", 6), roll("late_days_prev", 6, "max")
    b["carried_mean_6"] = roll("carried_share", 6)
    b["long_unpaid_12"] = roll("long_known", 12)
    for k, out in (("curr", "due_vs_usual"), ("usage", "usage_vs_usual")):
        b["_x"] = g[k].shift(1)
        usual = b.groupby("cust_id", sort=False)["_x"].rolling(12, min_periods=2).mean()
        usual = usual.reset_index(level=0, drop=True).reindex(b.index)
        b[out] = (b["due" if k == "curr" else k] / usual.where(usual > 1)).clip(-5, 50)

    # the same payer's other accounts, counting only days before this bill
    b["payer"] = b.bill_to.fillna(b.cust_id)
    d = b.groupby(["payer", "bill_date"], as_index=False).agg(
        m=("missed_prev", "sum"), n=("missed_prev", "count"))
    cum = d.groupby("payer")[["m", "n"]].cumsum() - d[["m", "n"]]
    d["payer_missed_rate"] = cum.m / cum.n.where(cum.n > 0)
    b = b.merge(d[["payer", "bill_date", "payer_missed_rate"]], on=["payer", "bill_date"], how="left")
    first = ~b.sort_values("bill_date", kind="stable").duplicated(["payer", "cust_id"])
    seen = pd.DataFrame({"payer": b.payer, "bill_date": b.bill_date, "new": first.reindex(b.index).astype(int)})
    seen = seen.groupby(["payer", "bill_date"], as_index=False).new.sum()
    seen["payer_accounts"] = seen.groupby("payer").new.cumsum()
    b = b.merge(seen[["payer", "bill_date", "payer_accounts"]], on=["payer", "bill_date"], how="left")

    parts = b.load_profile.fillna("").str.split("_")
    b["load_class"], b["zone"] = parts.str[0], parts.str[1]
    for k in CATEGORICAL + ["autopay"]:
        b[k] = b[k].fillna("none").replace("", "none").str.strip().str.lower()
    b[NUMERIC] = b[NUMERIC].astype("float32")
    return b


def late_bills(b):
    """The bills on the list: late at the decision day, big enough, already issued."""
    r = b[b.late.eq(True) & b.autopay.eq("none") & (b.due >= MIN_DUE) & (b.bill_date < b.decision)].copy()
    monday = r.decision - pd.to_timedelta(r.decision.dt.weekday, unit="D")
    r["day"] = monday.map(pd.Timestamp.toordinal)       # weekly work list
    return r.sort_values(["decision", "cust_id"]).reset_index(drop=True)
