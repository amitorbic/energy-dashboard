"""Rank the bills first listed on one weekly sheet by risk of staying unpaid.

    python score.py [YYYY-MM-DD] [--db path]     default: the latest usable sheet
Writes out/scored_<date>.csv. Ranking only: it decides and sends nothing.

For a past week this is a demo, not a test: the saved model was trained on all
years, so it has already seen that week's outcome. Use train.py for accuracy.
"""
import argparse
import datetime as dt
from pathlib import Path

import joblib

import features as f

OUT = Path(__file__).parent / "out"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("week", nargs="?")
    ap.add_argument("--db", default=f.DEFAULT_DB)
    a = ap.parse_args()
    d = f.load(a.db)
    day = dt.date.fromisoformat(a.week).toordinal() if a.week else int(d.day.max())
    listed = d.loc[d.day == day, "account"].unique()
    if not len(listed):
        raise SystemExit("No usable sheet for that date.")
    r = f.build(d[(d.day <= day) & d.account.isin(listed)])
    r = r[r.day == day].copy()
    if r.empty:
        raise SystemExit("No new bills at 1-20 days past due on that sheet.")
    saved = joblib.load(OUT / "model.joblib")
    r["risk"] = saved["model"].predict_proba(r[saved["features"]])[:, 1]
    r["dollars_at_risk"] = (r.risk * r.past_due.clip(lower=0)).round(2)
    r["risk"] = r.risk.round(4)
    r = r.sort_values("risk", ascending=False)
    path = OUT / f"scored_{dt.date.fromordinal(day)}.csv"
    r[["account", "segment", "dpd", "past_due", "bills_late_1y", "unpaid_1y",
       "risk", "dollars_at_risk"]].to_csv(path, index=False)
    print(f"{len(listed)} accounts on the sheet, {len(r)} new bills scored -> {path}")
    print(f"risk: lowest {r.risk.min():.1%}, middle {r.risk.median():.1%}, highest {r.risk.max():.1%}")


if __name__ == "__main__":
    main()
