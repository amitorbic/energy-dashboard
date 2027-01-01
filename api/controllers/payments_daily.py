"""
Daily posting: posts the waiting payments that need no person.

Same checks and same save as the Post button (controllers/payments_waiting.py). A
payment is posted only when nothing stops it and its customer ID came with it or was
saved by a person; every other one stays on the waiting list with its reason.
Keeps one row per run in payment_posting_runs: counts and amounts only.
"""

import json
import logging
from collections import Counter
from datetime import date
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import payments_waiting as waiting

log = logging.getLogger(__name__)
RUN_BY = "system (daily posting)"
LATE_AFTER_HOURS = 25                        # it runs every 24
STUCK_AFTER_HOURS = 1


def _reason(why: str) -> str:
    """Without the value from the file ("Amount could not be read: ...") and only the first of several."""
    return why.split("; ")[0].split(": ")[0]


async def _sort(db: AsyncSession) -> tuple[list[dict], Counter]:
    """(payments to post, how many are left by reason)."""
    r = await db.execute(text("SELECT * FROM payments_waiting WHERE status = 'waiting' ORDER BY id"))
    rows = await waiting.check(db, [dict(x) for x in r.mappings().all()])
    alone = await waiting.person_only(db, rows)
    post, left = [], Counter()
    for w in rows:
        why = w["flags"][0] if w["flags"] else alone.get(w["id"]) or (w["split"] and w["split"]["reason"])
        if why:
            left[_reason(why)] += 1
        else:
            post.append(w)
    return post, left


async def run_daily(db: AsyncSession, dry_run: bool = False) -> dict:
    """dry_run changes and records nothing."""
    if dry_run:
        post, left = await _sort(db)
        await db.rollback()
        return {"status": "dry run", "posted_count": len(post), "posted_amount": sum(w["amount"] for w in post),
                "left_count": sum(left.values()), "left_reasons": dict(left), "failed_count": 0, "error": None}
    # One run at a time. The lock lives on its own connection because the session's
    # goes back to the pool on every commit.
    async with db.bind.connect() as guard:
        name = f"payments_daily:{db.bind.url.database}"[:64]
        if not (await guard.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": name})).scalar():
            raise ValueError("Daily posting is already running.")
        try:
            return await _run(db)
        finally:
            await guard.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": name})


async def _run(db: AsyncSession) -> dict:
    # We hold the lock, so a run still marked running died.
    await db.execute(text("UPDATE payment_posting_runs SET status = 'failed', error = 'Stopped before it finished',"
                          " finished_at = UTC_TIMESTAMP() WHERE status = 'running'"))
    run_id = (await db.execute(text(
        "INSERT INTO payment_posting_runs (run_date, started_at) VALUES (:d, UTC_TIMESTAMP())"),
        {"d": date.today()})).lastrowid
    await db.commit()

    posted, amount, left, failed, error = 0, 0, Counter(), 0, None
    try:
        post, left = await _sort(db)
        await db.rollback()                  # each payment below reads fresh
        for w in post:
            try:
                got = await waiting.post_many(db, [{"id": w["id"], "customer_id": w["customer_id"]}], RUN_BY, daily=True)
                if got["posted"]:
                    posted, amount = posted + 1, amount + w["amount"]
                left.update(_reason(s["reason"]) for s in got["skipped"])
            except Exception:                # one bad payment must not stop the others
                await db.rollback()
                log.exception("daily posting: waiting payment %s failed", w["id"])
                failed += 1
    except Exception as e:
        await db.rollback()
        log.exception("daily posting failed")
        error = f"Unexpected error ({type(e).__name__})"

    await db.execute(text(
        "UPDATE payment_posting_runs SET status = :s, posted_count = :n, posted_amount = :a, left_count = :l,"
        " left_reasons = :r, failed_count = :f, error = :e, finished_at = UTC_TIMESTAMP() WHERE id = :i"),
        {"s": "failed" if error else "done", "n": posted, "a": amount, "l": sum(left.values()),
         "r": json.dumps(dict(left)), "f": failed, "e": error, "i": run_id})
    await db.commit()
    return await last_run(db)


async def last_run(db: AsyncSession) -> Optional[dict]:
    """The latest run, with what is wrong with it (problem), if anything."""
    r = (await db.execute(text(
        "SELECT *, TIMESTAMPDIFF(MINUTE, started_at, UTC_TIMESTAMP()) AS age FROM payment_posting_runs"
        " ORDER BY id DESC LIMIT 1"))).mappings().first()
    if not r:
        return None
    d = dict(r)
    age = d.pop("age")
    problem = None
    if d["status"] == "failed":
        problem = "The last run failed"
    elif d["status"] == "running" and age > STUCK_AFTER_HOURS * 60:
        problem = "The last run did not finish"
    elif age > LATE_AFTER_HOURS * 60:
        problem = "Daily posting did not run in the last day"
    elif d["failed_count"]:
        problem = f"{d['failed_count']} could not be posted because of an unexpected error"
    for k in ("started_at", "finished_at"):
        d[k] = d[k].isoformat() + "Z" if d[k] else None
    return {**d, "posted_amount": float(d["posted_amount"]), "left_reasons": json.loads(d["left_reasons"] or "{}"),
            "problem": problem}
