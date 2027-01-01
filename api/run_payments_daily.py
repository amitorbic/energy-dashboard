"""
Daily payment posting, for the scheduler (ecosystem.payments.config.js).

Posts the waiting payments whose customer ID is confirmed and that have nothing to
check; the rest stay on the waiting list. Prints counts only, no customer details.

    python run_payments_daily.py            # post
    python run_payments_daily.py --dry-run  # show counts, change nothing
"""
import asyncio
import sys

import models.payment  # noqa: F401  (completes the ORM relationships)
from controllers.payments_daily import run_daily
from utils.database import _tenant_factory, engine


async def main() -> int:
    try:
        async with _tenant_factory() as db:
            r = await run_daily(db, dry_run="--dry-run" in sys.argv)
    except ValueError as e:   # already running
        print(e)
        return 1
    finally:
        await engine.dispose()
    print(f"daily posting {r['status']}: {r['posted_count']} posted ({r['posted_amount']:.2f}), "
          f"{r['left_count']} left for a person, {r['failed_count']} failed.")
    for why, n in r["left_reasons"].items():
        print(f"  {n}: {why}")
    if r["error"]:
        print(r["error"])
    return 1 if r["error"] or r["failed_count"] else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
