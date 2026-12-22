"""
Billing engine: the daily run, for the scheduler (ecosystem.billing.config.js).

Charges late fees on bills past their due date (contract %, default 5%; never
on late fees). Prints counts only, no customer details.

    python run_billing_daily.py            # charge
    python run_billing_daily.py --dry-run  # show counts, change nothing
"""
import asyncio
import sys

import models.payment  # noqa: F401  (completes the ORM relationships)
from controllers.late_fee import run_late_fees
from utils.database import _tenant_factory, engine


async def main() -> int:
    dry = "--dry-run" in sys.argv
    try:
        async with _tenant_factory() as db:
            r = await run_late_fees(db, dry_run=dry)
    finally:
        await engine.dispose()
    print(f"{r['run_date']} late fees{' (dry run)' if dry else ''}: {r['checked']} bills past due, "
          f"{r['charged']} charged ({r['charged_total']}), {r['paid_or_no_fee']} paid or no fee, "
          f"{r['newer_bill_out']} skipped (newer bill out), {len(r['errors'])} failed.")
    return 0 if not r["errors"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
