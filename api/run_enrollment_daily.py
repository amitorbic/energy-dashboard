"""
Enrollment engine: the daily run, for the scheduler (ecosystem.enrollment.config.js).

Closes customers who left and whose final bill is posted. Prints counts only,
no customer details.

    python run_enrollment_daily.py            # close
    python run_enrollment_daily.py --dry-run  # show counts, change nothing
"""
import asyncio
import sys
from datetime import date

from controllers.enrollment_lifecycle import close_finished
from utils.database import _tenant_factory, engine


async def main() -> int:
    dry = "--dry-run" in sys.argv
    try:
        async with _tenant_factory() as db:
            r = await close_finished(db, {"user_id": "", "username": "daily run"}, dry_run=dry)
            await db.commit()
    finally:
        await engine.dispose()
    print(f"{date.today()} enrollment{' (dry run)' if dry else ''}: {r['going_final']} going final, "
          f"{r['ready']} ready to close, {r['closed']} closed.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
