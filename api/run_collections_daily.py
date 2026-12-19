"""
Collections agent: the morning run, for the scheduler (ecosystem.collections.config.js).

Checks every open account, drafts the letters that are due, releases the ones set to
Automatic and leaves the rest on the Today page. Released letters go to the outbox in the
database only: nothing is emailed. Prints counts, no customer details.

    python run_collections_daily.py
"""
import asyncio
import sys

import models.payment  # noqa: F401  (completes the ORM relationships)
from controllers.collections_daily import run_daily
from utils.database import _tenant_factory, engine


async def main() -> int:
    try:
        async with _tenant_factory() as db:
            run = await run_daily(db, "schedule", trigger="SCHEDULED")
    except ValueError as e:   # already running
        print(e)
        return 1
    finally:
        await engine.dispose()
    s = run["summary"]
    print(f"{run['run_date']} {run['status']}: {s['decided']} accounts checked, {s['drafted']} drafted, "
          f"{s['refreshed']} refreshed, {s['released']} released, {s['skipped']} skipped, {len(s['errors'])} failed.")
    if s["letters_off"]:
        print(s["letters_off"])
    return 0 if run["status"] == "DONE" and not s["errors"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
