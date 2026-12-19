"""Load archived weekly AR sheets into collections_ar_snapshot (source HISTORY).

    python scripts/load_ar_history.py <folder> [--since 2015-01-01] [--replace] [--dry-run]

Each file name must start with the week's date (YYYY-MM-DD...), as the
history export writes them. One sheet per week: when a week has several
files, the one with the most rows wins. Files with macros/OLE are refused
(ar_intake.active_content). Columns are mapped by ar_intake.propose_mapping,
the same evidence-based proposal the upload screen shows; sheets that are not
AR (payment lists, DNP lists) are skipped.

History never touches collections_accounts: it only fills the snapshot table
that roll/cure rates are learned from. Weeks already loaded are skipped
unless --replace; weeks that came from an upload are never replaced.
Writes to the database in .env (DB_NAME). Prints counts only, no customer data.
"""
import argparse
import asyncio
import datetime as dt
import glob
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from sqlalchemy import text  # noqa: E402

from utils import ar_intake  # noqa: E402


def pick_weeks(folder: str, since: str) -> tuple[dict, dict]:
    weeks: dict[str, tuple] = {}
    skipped = {"before_since": 0, "no_date": 0, "unsafe": 0, "unreadable": 0, "not_ar": 0, "smaller_dup": 0}
    for path in sorted(glob.glob(os.path.join(folder, "*"))):
        name = os.path.basename(path)
        try:
            week = dt.date.fromisoformat(name[:10])
        except ValueError:
            skipped["no_date"] += 1
            continue
        if week.isoformat() < since:
            skipped["before_since"] += 1
            continue
        try:
            got = ar_intake.read_sheet(path)
        except ar_intake.UnsafeFile:
            skipped["unsafe"] += 1
            continue
        except Exception:
            skipped["unreadable"] += 1
            continue
        if not got:
            skipped["unreadable"] += 1
            continue
        headers, data = got
        profiles = ar_intake.profile(headers, data)
        proposals = ar_intake.propose_mapping(profiles)
        if ar_intake.sheet_kind(proposals) != "ar":
            skipped["not_ar"] += 1
            continue
        if week in weeks and weeks[week][3] >= len(data):
            skipped["smaller_dup"] += 1
            continue
        if week in weeks:
            skipped["smaller_dup"] += 1
        weeks[week] = (name, headers, proposals, len(data), data)
    return weeks, skipped


def mapped_rows(headers: list, proposals: list, data: list[list]) -> list[dict]:
    idx = {p.field: i for i, p in enumerate(proposals) if p.field != "skip"}
    out = []
    for row in data:
        r = {f: (row[i] if i < len(row) else None) for f, i in idx.items()}
        if not ar_intake._blank(r.get("esiid")):
            out.append(r)
    return out


async def main(args):
    import models.payment  # noqa: F401  (registers mappers used by the controller)
    from controllers.collections import record_ar_snapshot
    from utils.database import _DEFAULT_DB, _tenant_factory

    weeks, skipped = pick_weeks(args.folder, args.since)
    print(f"db {_DEFAULT_DB}: {len(weeks)} AR weeks found; skipped files {skipped}")
    if args.dry_run:
        return
    loaded = kept = lines = 0
    async with _tenant_factory() as db:
        existing = {
            r[0]: r[1]
            for r in (await db.execute(text("SELECT as_of, source FROM collections_ar_imports"))).fetchall()
        }
        for week in sorted(weeks):
            name, headers, proposals, _n, data = weeks[week]
            src = existing.get(week)
            if src and (src != "HISTORY" or not args.replace):
                kept += 1
                continue
            res = await record_ar_snapshot(
                db, mapped_rows(headers, proposals, data), as_of=week, filename=name,
                fingerprint=ar_intake.fingerprint(headers), actor="history-loader",
                source="HISTORY",
            )
            loaded += 1
            lines += res["lines"]
            if loaded % 25 == 0:
                print(f"  {loaded} weeks, {lines} lines (last {week})")
    print(f"loaded {loaded} weeks / {lines} lines; kept {kept} weeks already present")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--since", default="2015-01-01")
    ap.add_argument("--replace", action="store_true", help="reload weeks already loaded from history")
    ap.add_argument("--dry-run", action="store_true")
    asyncio.run(main(ap.parse_args()))
