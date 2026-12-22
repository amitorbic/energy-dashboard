"""Turn weekly AR history into one training row per late bill.

Stand-alone: imports nothing from the app and opens the history read-only.

A bill is (account, oldest due date), where due date = sheet date - days past
due. It is scored once, the first time it is listed at 1-20 days past due.

Outcome `unpaid` = the same bill is seen still open 18-45 days later. Leaving
the list is NOT proof of payment (many sheets are partial), so a bill only gets
an outcome when at least MIN_SHEETS usable sheets fall inside that window.

Every feature uses only sheets dated on or before the scoring date, and a past
bill's outcome counts only once its 45-day window has closed.
"""
import datetime as dt
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

DEFAULT_DB = Path.home() / "Desktop/Customer_csr/analysis/ar_history.sqlite"
MAX_DPD = 20
WIN = (18, 45)          # days after scoring in which the bill must be seen again
MIN_SHEETS = 2
SAME_BILL_DAYS = 4      # tolerance on the due date
LOOKBACK = 365          # fixed, so features mean the same thing in every year
FULL_LIST_ROWS = 900    # above this a sheet is the full customer list

NUMERIC = ["dpd", "total_due", "past_due", "current_due", "past_share",
           "days_since_pay", "last_pay_amt", "pay_to_due", "bills_late_1y",
           "unpaid_1y", "unpaid_rate_1y", "sheets_listed_1y", "max_dpd_1y",
           "days_since_listed", "due_vs_usual", "month"]
CATEGORICAL = ["segment"]
FEATURES = NUMERIC + CATEGORICAL


def load(db=DEFAULT_DB) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    try:
        d = pd.read_sql(
            "select week, account, segment, status, total_due, current_due, b0_30,"
            " b31_60, b61_90, b90p, dpd, last_pay_date, last_pay_amt from snap", con)
    finally:
        con.close()
    return clean(d)


def clean(d: pd.DataFrame) -> pd.DataFrame:
    d = d.copy()
    size = d.groupby("week")["account"].transform("size")
    d = d[(size <= FULL_LIST_ROWS) & d.dpd.notna()]
    d["day"] = pd.to_datetime(d.week).map(lambda x: x.toordinal())
    d["pay_day"] = pd.to_datetime(d.last_pay_date, errors="coerce").map(
        lambda x: x.toordinal() if pd.notna(x) else np.nan)
    b = d[["b0_30", "b31_60", "b61_90", "b90p"]].apply(pd.to_numeric)
    d["past_due"] = b.sum(axis=1)          # blank buckets count as 0
    d["total_due"] = d.total_due.fillna(d.past_due + d.current_due.fillna(0))
    d["due_day"] = d.day - d.dpd
    return d.sort_values(["account", "day"]).reset_index(drop=True)


def build(d: pd.DataFrame) -> pd.DataFrame:
    """One row per late bill. `unpaid` is NaN where no outcome can be known."""
    sheet_days = np.array(sorted(d.day.unique()))
    out = []
    cols = ["day", "dpd", "due_day", "total_due", "past_due", "current_due",
            "pay_day", "last_pay_amt"]
    for acc, g in d.groupby("account", sort=False):
        v = {c: g[c].to_numpy(float) for c in cols}
        seg, status = g.segment.to_numpy(), g.status.to_numpy()
        bills = []      # (scored day, closing day, outcome) of earlier bills
        last_due = None
        for i in range(len(g)):
            day, due = v["day"][i], v["due_day"][i]
            if last_due is not None and due <= last_due + SAME_BILL_DAYS:
                continue                    # a bill already seen
            last_due = due
            if not 1 <= v["dpd"][i] <= MAX_DPD or status[i] in ("I", "G"):
                continue
            lo, hi = day + WIN[0], day + WIN[1]
            later = (v["day"] >= lo) & (v["day"] <= hi)
            seen = bool((later & (v["due_day"] <= due + SAME_BILL_DAYS)).any())
            usable = int(((sheet_days >= lo) & (sheet_days <= hi)).sum())
            y = float(seen) if usable >= MIN_SHEETS else np.nan

            past = (v["day"] < day) & (v["day"] >= day - LOOKBACK)
            prev = [b for b in bills if b[0] >= day - LOOKBACK]
            known = [b[2] for b in prev if b[1] < day and not np.isnan(b[2])]
            total, paid = v["total_due"][i], v["last_pay_amt"][i]
            usual = np.median(v["total_due"][past]) if past.any() else np.nan
            out.append({
                "account": acc, "day": int(day), "dpd": v["dpd"][i],
                "total_due": total, "past_due": v["past_due"][i],
                "current_due": v["current_due"][i],
                "past_share": v["past_due"][i] / total if total > 0 else np.nan,
                "days_since_pay": day - v["pay_day"][i],
                "last_pay_amt": paid,
                "pay_to_due": min(paid / total, 20) if total > 0 else np.nan,
                "bills_late_1y": len(prev), "unpaid_1y": sum(known),
                "unpaid_rate_1y": sum(known) / len(known) if known else np.nan,
                "sheets_listed_1y": int(past.sum()),
                "max_dpd_1y": v["dpd"][past].max() if past.any() else 0,
                "days_since_listed": day - v["day"][past].max() if past.any() else np.nan,
                "due_vs_usual": min(total / usual, 20) if past.any() and usual > 0 else np.nan,
                "month": dt.date.fromordinal(int(day)).month,
                "segment": seg[i], "unpaid": y,
            })
            bills.append((day, hi, y))
    r = pd.DataFrame(out)
    r["segment"] = r.segment.astype(str)
    return r.sort_values(["day", "account"]).reset_index(drop=True)
