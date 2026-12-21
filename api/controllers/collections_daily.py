"""
Collections agent, step 3: the daily run.

run_daily() does the day's work without clicks:
  1. decides every open account's next step (run_playbook)
  2. for each step due today that is a letter: drafts it, or brings yesterday's
     unedited draft up to date. A template set to AUTO whose checks all pass is
     released and the account moves on; the rest wait for a person.
  3. skips an optional call or broker notice nobody did in time, so it cannot
     stall the account (collections_playbook.lapsed)
  4. writes what it did to collections_agent_runs

What it never does: calls, DNP or disconnect steps, manager decisions, or a
second customer letter on the same day. Letters a manager signs are drafted,
never released. When the AR sheet is too old it decides but writes no letters,
because the customer may have paid since. NOTHING IS EMAILED.

Safe to run twice in a day: the second run finds the drafts and releases of the
first. What is left for people is on the Today page (get_queue: "need").
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import collections_letters as cl
from controllers.collections import CollectionsConflict
from controllers.collections_agent import _OPEN, _gather, complete_step, episode_start, run_playbook
from models.collections import ActorType
from utils import collections_letters as lt
from utils import collections_playbook as pb

log = logging.getLogger(__name__)

AGENT = "automatic"
LETTERS_MAX_AGE_DAYS = 8   # AR sheets come weekly: older than this means one was missed
MAX_STEPS_A_DAY = 4


async def _letter_sent_today(db: AsyncSession, account_id: int, today: date) -> bool:
    midnight = datetime.combine(today, time()).astimezone(timezone.utc).replace(tzinfo=None)
    return bool((await db.execute(text(
        "SELECT COUNT(*) FROM collections_outbox WHERE account_id = :a AND audience = 'CUSTOMER' "
        "AND status = 'SENT_LOCAL' AND sent_at >= :m"), {"a": account_id, "m": midnight})).scalar())


async def _work_account(db: AsyncSession, account_id: int, today: date, out: dict) -> None:
    for _ in range(MAX_STEPS_A_DAY):
        row = (await db.execute(text(
            "SELECT step_key, due_on FROM collections_next_actions WHERE account_id = :a"), {"a": account_id})).first()
        if row is None or (row.due_on and row.due_on > today):
            return
        step = pb.step_by_key(row.step_key)
        if step is None:
            return
        facts, _ = await _gather(db, today, account_id=account_id)
        if not facts:
            return

        moved = await _letter(db, account_id, step, facts[0], today, out)
        if moved is None:   # no letter was possible: a call, or nobody to write to
            if not pb.lapsed(step.key, facts[0], today):
                return
            await complete_step(db, account_id, step.key, "SKIPPED", AGENT,
                                note="Not done in time: the next step is already due.",
                                today=today, actor_type=ActorType.SYSTEM)
            out["skipped"] += 1
            moved = True
        if not moved:
            return


async def _letter(db: AsyncSession, account_id: int, step: pb.Step, f: pb.Facts, today: date,
                  out: dict) -> Optional[bool]:
    """Draft or release the step's letter. True = released, False = waits, None = no letter possible."""
    t = lt.template_for_step(step.key)
    if t is None or t.channel == lt.CALL or t.via_dnp_review:
        return None
    if f.no_written and t.audience == lt.CUSTOMER:
        return None   # asked us to stop writing: never drafted or sent automatically
    last = (await db.execute(text(
        "SELECT id, status, edited, template_key, created_at FROM collections_outbox "
        "WHERE account_id = :a AND step_key = :s ORDER BY id DESC LIMIT 1"
    ), {"a": account_id, "s": step.key})).first()

    if last and last.status == cl.NEEDS_REVIEW:
        if last.edited:
            return False
        outbox_id = last.id
        item = await cl.refresh_draft(db, outbox_id, today)
        out["refreshed"] += 1
    elif last and last.created_at.replace(tzinfo=timezone.utc).astimezone().date() >= episode_start(f.days_late, today):
        return False   # a person discarded it, or it went out but the step was not recorded
    else:
        a = await cl._account(db, account_id)
        chosen, _ = cl._pick(a, None)
        if chosen.channel == lt.EMAIL and "@" not in cl._acct_state(a, chosen).recipient:
            return None
        try:
            item = await cl.draft(db, account_id, AGENT, today=today, allow_auto=False)
        except CollectionsConflict:   # the same letter was already drafted by hand
            return False
        out["drafted"] += 1

    if item["audience"] == lt.CUSTOMER and await _letter_sent_today(db, account_id, today):
        return False
    if not await cl.may_release(db, item):
        return False
    await cl.release(db, item["id"], AGENT, role="system", today=today, _auto=True)
    out["released"] += 1
    return True


async def run_daily(db: AsyncSession, started_by: str, trigger: str = "MANUAL",
                    today: Optional[date] = None) -> dict:
    today = today or date.today()
    # One run at a time. The lock lives on its own connection because the session's
    # goes back to the pool on every commit.
    async with db.bind.connect() as guard:
        name = f"collections_daily:{db.bind.url.database}"[:64]
        if not (await guard.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": name})).scalar():
            raise CollectionsConflict("The daily run is already going. Refresh in a minute.")
        try:
            return await _run(db, started_by, trigger, today)
        finally:
            await guard.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": name})


async def _run(db: AsyncSession, started_by: str, trigger: str, today: date) -> dict:
    # we hold the lock, so a run still marked RUNNING died
    await db.execute(text("UPDATE collections_agent_runs SET status = 'FAILED', error = 'Stopped before it finished', "
                          "finished_at = UTC_TIMESTAMP() WHERE status = 'RUNNING'"))
    run_id = (await db.execute(text(
        "INSERT INTO collections_agent_runs (run_date, run_trigger, started_by, status, started_at) "
        "VALUES (:d, :t, :u, 'RUNNING', UTC_TIMESTAMP())"
    ), {"d": today, "t": trigger, "u": started_by[:100]})).lastrowid
    await db.commit()

    out: dict = {"decided": 0, "drafted": 0, "refreshed": 0, "released": 0, "skipped": 0,
                 "letters_off": None, "errors": []}
    status, error = "DONE", None
    try:
        decided = await run_playbook(db, today)
        out.update(decided=decided["decided"], data_as_of=decided["data_as_of"],
                   playbook_version=decided["playbook_version"])
        as_of = decided["data_as_of"]
        age = (today - date.fromisoformat(as_of)).days if as_of else None
        if age is None or age > LETTERS_MAX_AGE_DAYS:
            out["letters_off"] = (f"No letters were written: the latest AR sheet is from {as_of or 'never'}. "
                                  "Import this week's sheet, then run the day again.")
        else:
            due = (await db.execute(text(f"""
                SELECT n.account_id, a.account_number
                FROM collections_next_actions n JOIN collections_accounts a ON a.id = n.account_id
                WHERE {_OPEN} AND (n.due_on IS NULL OR n.due_on <= :d)
                ORDER BY n.red_flag DESC, n.priority_score DESC
            """), {"d": today})).all()
            for account_id, number in due:
                try:
                    await _work_account(db, account_id, today, out)
                except Exception as e:   # one bad account must not stop the others
                    await db.rollback()
                    log.exception("collections daily run: account %s failed", account_id)
                    # rule messages are written for staff; anything else stays in the log
                    msg = str(e) if isinstance(e, ValueError) else f"Unexpected error ({type(e).__name__})"
                    out["errors"].append({"account_id": account_id, "account_number": number, "message": msg[:300]})
    except Exception as e:
        await db.rollback()
        log.exception("collections daily run failed")
        status, error = "FAILED", f"Unexpected error ({type(e).__name__})"

    await db.execute(text(
        "UPDATE collections_agent_runs SET status = :s, error = :e, summary = :j, finished_at = UTC_TIMESTAMP() "
        "WHERE id = :i"), {"s": status, "e": error, "j": json.dumps(out), "i": run_id})
    await db.commit()
    return (await list_runs(db, 1))[0]


async def list_runs(db: AsyncSession, limit: int = 10) -> list[dict]:
    rows = (await db.execute(text(
        "SELECT * FROM collections_agent_runs ORDER BY id DESC LIMIT :l"), {"l": max(1, min(limit, 100))})).mappings()
    out = []
    for r in rows:
        d = dict(r)
        d["summary"] = json.loads(d["summary"]) if d["summary"] else None
        d["run_date"] = d["run_date"].isoformat()
        for k in ("started_at", "finished_at"):
            d[k] = d[k].isoformat() + "Z" if d[k] else None
        out.append(d)
    return out
