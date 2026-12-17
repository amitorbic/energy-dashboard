"""Dry-run report: duplicate collections accounts from the April 2026 AR re-import.

READ-ONLY. Changes nothing: the session is set to READ ONLY, and the script
runs only SELECTs.

Background. The AR sheet was imported twice on 2026-04-16:
  * run 1 (14:07)  stored the real ESIID (17 or 22 digits) in `esiid`;
  * run 2 (16:22)  stored a short customer ID (9-10 digits) in `esiid`.
`account_number` is blank on every row, so nothing links the two runs except
the money. This script pairs a short-ID row with a real-ESIID row when they
match on total_due, days_overdue, usage_balance, etf_amount, broker and track,
and the match is one-to-one in both directions.

Proposed fix, for each confident pair (NOT done by this script):
  keep the real-ESIID row, copy the short ID into its blank account_number,
  move any linked records from the short-ID row, then remove the short-ID row.

Usage (from api/):
    python scripts/report_collections_duplicates.py [--out DIR]
Writes duplicates_pairs.csv, duplicates_ambiguous.csv, duplicates_unmatched.csv
and prints a summary. Uses the DB_* settings in api/.env.
"""
import argparse
import asyncio
import bisect
import csv
import os
from collections import defaultdict
from pathlib import Path

import aiomysql
from dotenv import load_dotenv

SHORT_MAX_LEN = 10  # esiid values this short are customer IDs, not ESIIDs

COLS = (
    "id, esiid, account_number, customer_name, track, stage, total_due, "
    "days_overdue, usage_balance, etf_amount, broker_name, due_date, created_at"
)

# Tables whose rows point at a collections account; any of these on a
# short-ID row would have to be moved before that row could be removed.
LINKS = [
    ("collections_timeline", "account_id"),
    ("collections_etf", "account_id"),
    ("collections_payment_plans", "account_id"),
    ("collections_approval_queue", "account_id"),
    ("payments", "collections_account_id"),
    ("payment_plan_installments", "collections_account_id"),
]


def match_key(r):
    return (
        round(float(r["total_due"]), 2),
        r["days_overdue"],
        round(float(r["usage_balance"]), 2),
        round(float(r["etf_amount"]), 2),
        (r["broker_name"] or "").strip().lower(),
        r["track"],
    )


async def main(out: Path):
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    conn = await aiomysql.connect(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        db=os.getenv("DB_NAME"),
        cursorclass=aiomysql.DictCursor,
    )
    try:
        async with conn.cursor() as cur:
            await cur.execute("SET SESSION TRANSACTION READ ONLY")
            await cur.execute(f"SELECT {COLS} FROM collections_accounts ORDER BY id")
            rows = await cur.fetchall()

            links = defaultdict(dict)  # account id -> {table: count}
            for table, col in LINKS:
                await cur.execute(
                    f"SELECT {col} AS aid, COUNT(*) AS n FROM {table} "
                    f"WHERE {col} IS NOT NULL GROUP BY {col}"
                )
                for r in await cur.fetchall():
                    links[r["aid"]][table] = r["n"]
    finally:
        conn.close()

    short = [r for r in rows if len(r["esiid"] or "") <= SHORT_MAX_LEN]
    real = [r for r in rows if len(r["esiid"] or "") > SHORT_MAX_LEN]

    real_by_key = defaultdict(list)
    for r in real:
        real_by_key[match_key(r)].append(r)
    short_by_key = defaultdict(list)
    for r in short:
        short_by_key[match_key(r)].append(r)

    pairs, ambiguous, unmatched = [], [], []
    for s in short:
        k = match_key(s)
        cands = real_by_key.get(k, [])
        if not cands:
            unmatched.append(s)
        elif len(cands) == 1 and len(short_by_key[k]) == 1:
            pairs.append((s, cands[0]))
        else:
            ambiguous.append((s, cands))
    # Run 2 was the same sheet in the same order (plus a few extra rows), so
    # true pairs keep their order: as short-row ids rise, real-row ids rise.
    # A value match that breaks that order is a coincidence (common small
    # amounts), so it goes to review instead of being trusted.
    pairs.sort(key=lambda p: p[0]["id"])
    out_of_order = set()
    for i, (s, r) in enumerate(pairs):
        prev_r = pairs[i - 1][1]["id"] if i > 0 else -1
        next_r = pairs[i + 1][1]["id"] if i + 1 < len(pairs) else 10**12
        if not prev_r < r["id"] < next_r:
            out_of_order.add(s["id"])
    ordered = [p for p in pairs if p[0]["id"] not in out_of_order]
    reviewed = [p for p in pairs if p[0]["id"] in out_of_order]

    # Settle an ambiguous short row by sheet order: its partner must lie
    # between the real rows of the nearest trusted pairs before and after it.
    s_ids = [s["id"] for s, _ in ordered]
    used = {r["id"] for _, r in ordered}
    still_ambiguous = []
    by_order = []
    for s, cands in ambiguous:
        i = bisect.bisect_left(s_ids, s["id"])
        lo = ordered[i - 1][1]["id"] if i > 0 else -1
        hi = ordered[i][1]["id"] if i < len(ordered) else 10**12
        fit = [c for c in cands if lo < c["id"] < hi and c["id"] not in used]
        if len(fit) == 1:
            by_order.append((s, fit[0]))
            used.add(fit[0]["id"])
        else:
            still_ambiguous.append((s, cands))
    ambiguous = still_ambiguous
    pairs = sorted(ordered + by_order + reviewed, key=lambda p: p[0]["id"])
    how = {s["id"]: "values" for s, _ in ordered}
    how.update({s["id"]: "values + sheet order" for s, _ in by_order})
    how.update({s["id"]: "values only, out of sheet order" for s, _ in reviewed})

    paired_real = {r["id"] for _, r in pairs}
    ambiguous_real = {c["id"] for _, cs in ambiguous for c in cs}
    real_only = [r for r in real if r["id"] not in paired_real | ambiguous_real]

    def link_text(aid):
        return "; ".join(f"{t}={n}" for t, n in links.get(aid, {}).items())

    out.mkdir(parents=True, exist_ok=True)
    with open(out / "duplicates_pairs.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "keep_id", "keep_esiid", "remove_id", "remove_short_id",
            "total_due", "days_overdue", "keep_stage", "remove_stage",
            "remove_linked_records", "keep_linked_records", "matched_by", "needs_review",
        ])
        for s, r in pairs:
            review = []
            if s["id"] in out_of_order:
                review.append("breaks sheet order, likely coincidence")
            if s["stage"] != r["stage"]:
                review.append("stage differs")
            if links.get(s["id"]):
                review.append("short-ID row has linked records")
            w.writerow([
                r["id"], r["esiid"], s["id"], s["esiid"],
                f'{float(s["total_due"]):.2f}', s["days_overdue"],
                r["stage"], s["stage"], link_text(s["id"]), link_text(r["id"]),
                how[s["id"]], "; ".join(review),
            ])
    with open(out / "duplicates_ambiguous.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["short_id_row", "short_id", "total_due", "days_overdue",
                    "candidate_real_rows", "short_rows_with_same_values"])
        for s, cands in ambiguous:
            w.writerow([s["id"], s["esiid"], f'{float(s["total_due"]):.2f}',
                        s["days_overdue"], " ".join(str(c["id"]) for c in cands),
                        len(short_by_key[match_key(s)])])
    with open(out / "duplicates_unmatched.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "esiid", "kind", "total_due", "days_overdue", "stage"])
        for r in unmatched:
            w.writerow([r["id"], r["esiid"], "short ID, no real-ESIID match",
                        f'{float(r["total_due"]):.2f}', r["days_overdue"], r["stage"]])
        for r in real_only:
            w.writerow([r["id"], r["esiid"], "real ESIID, no short-ID match",
                        f'{float(r["total_due"]):.2f}', r["days_overdue"], r["stage"]])

    money = lambda rs: sum(float(r["total_due"]) for r in rs)
    total = money(rows)
    safe = [(s, r) for s, r in pairs
            if s["id"] not in out_of_order and s["stage"] == r["stage"]
            and not links.get(s["id"])]
    dup_money = money([s for s, _ in safe])
    print(f"Database:              {os.getenv('DB_NAME')} on {os.getenv('DB_HOST')}")
    print(f"Accounts:              {len(rows):>6}   ${total:,.2f}")
    print(f"  real ESIID rows:     {len(real):>6}   ${money(real):,.2f}")
    print(f"  short-ID rows:       {len(short):>6}   ${money(short):,.2f}")
    print(f"Pairs found:           {len(pairs):>6}")
    print(f"  by values:           {len(ordered):>6}")
    print(f"  by values + order:   {len(by_order):>6}")
    print(f"  needing review:      {len(pairs) - len(safe):>6}")
    print(f"Safe to merge:         {len(safe):>6}   ${dup_money:,.2f} counted twice")
    print(f"Ambiguous short rows:  {len(ambiguous):>6}   (same values as several rows)")
    print(f"Unmatched short rows:  {len(unmatched):>6}")
    print(f"Unmatched real rows:   {len(real_only):>6}")
    print(f"After merging safe:    {len(rows) - len(safe):>6}   ${total - dup_money:,.2f}")
    print(f"Short-ID rows with linked records: {sum(1 for s in short if links.get(s['id']))}")
    print(f"CSV files written to:  {out.resolve()}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", default="duplicates_report", help="output folder")
    asyncio.run(main(Path(p.parse_args().out)))
