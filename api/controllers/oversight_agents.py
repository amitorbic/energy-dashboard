"""The list of agents the oversight screen watches.

One entry per agent. A new agent joins by adding its entry here (and its
checks in oversight_checks.py); the screen, the access rules and the log need
no change. An entry gives:

  key, name, module   module is the ORBIC module a token must include to see it
  work(db, user)      what waits for a person: a list of item(...)
  runs(db)            its daily run: run(...), or None when it has no daily run
  links               its own screens

The readers only return counts, never customer details. They are called on a
connection the database itself holds read-only (see oversight.read_only), so
an agent that tries to change something while being looked at gets an error.
"""
import json
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

DO, FIX, WAIT = "DO", "FIX", "WAIT"
COLLECTIONS_LATE_HOURS, COLLECTIONS_STUCK_HOURS = 26, 2


def item(label: str, count: int, link: str, kind: str = DO, more: bool = False) -> dict:
    return {"label": label, "count": int(count or 0), "link": link, "kind": kind, "more": more}


def run(started_at: Optional[str], problem: Optional[str], recorded: bool = True) -> dict:
    return {"started_at": started_at, "problem": problem, "recorded": recorded}


@dataclass(frozen=True)
class Agent:
    key: str
    name: str
    module: str
    work: Callable[[AsyncSession, dict], Awaitable[list]]
    runs: Optional[Callable[[AsyncSession], Awaitable[dict]]]
    links: tuple


async def _count(db: AsyncSession, sql: str) -> int:
    return int((await db.execute(text(sql))).scalar() or 0)


# ── Enrollment ───────────────────────────────────────────────────────────────

async def _enrollment_work(db: AsyncSession, user: dict) -> list:
    from controllers import enrollment_agent
    from routers.enrollment_engine import get_pending
    q = await enrollment_agent.queue(db, await get_pending(None, None, None, db, user))
    return [item(x["title"], x["count"],
                 "/enrollment/agent" + x["link"] if x["link"].startswith("#") else x["link"],
                 FIX if x["priority"] == 1 else DO) for x in q["items"]]


async def _not_recorded(db: AsyncSession) -> dict:
    return run(None, None, recorded=False)


# ── Billing ──────────────────────────────────────────────────────────────────

async def _billing_work(db: AsyncSession, user: dict) -> list:
    from controllers import billing_agent
    return [item(b["label"], b["count"], b["link"], b["kind"], bool(b["more"]))
            for b in (await billing_agent.today(db))["batches"]]


# ── Payments ─────────────────────────────────────────────────────────────────
# payment_agent.today() writes new fee suggestions, so its parts are read here.

async def _payment_work(db: AsyncSession, user: dict) -> list:
    from controllers import adjustments, payment_audit, payments_waiting
    waiting = (await payments_waiting.list_waiting(db, limit=1))["counts"]
    audit = await payment_audit.checks(db)
    kinds = dict((await db.execute(text(
        "SELECT kind, COUNT(*) FROM payment_agent_suggestions WHERE status = 'PENDING' GROUP BY kind"))).all())
    return [
        item("Payments that need checking", waiting["needs_check"], "/payments/waiting", FIX),
        item("Payments ready for the next posting", waiting["ready"], "/payments/waiting", WAIT),
        item("Suggested returned payments to confirm", kinds.get("RETURNED", 0), "/payments/agent/returned"),
        item("Suggested fees to confirm", kinds.get("FEE", 0), "/payments/agent/returned"),
        item("Adjustments to approve", (await adjustments.list_entries(db, "pending", limit=1))["counts"]["pending"],
             "/payments/adjustments"),
        item("Payment audit: wrong", audit["wrong"], "/payments/audit", FIX),
        item("Payment audit: to check", audit["to_check"], "/payments/audit"),
    ]


async def _payment_runs(db: AsyncSession) -> dict:
    from controllers import payments_daily
    r = await payments_daily.last_run(db)
    return run(r["started_at"], r["problem"]) if r else run(None, "Daily posting has never run")


# ── Collections ──────────────────────────────────────────────────────────────

async def _collections_work(db: AsyncSession, user: dict) -> list:
    from controllers import collections_agent
    q = await collections_agent.get_queue(db)
    out = [
        item("Accounts to work today", q["counts"]["today"], "/past-due"),
        item("Accounts waiting", q["counts"]["waiting"], "/past-due", WAIT),
        item("Letters to review", await _count(
            db, "SELECT COUNT(*) FROM collections_outbox WHERE status = 'NEEDS_REVIEW'"), "/past-due"),
    ]
    if q["needs_run"]:
        out.append(item("The work list is out of date and needs a run", 1, "/past-due", FIX))
    return out


async def _collections_runs(db: AsyncSession) -> dict:
    r = (await db.execute(text(
        "SELECT status, started_at, summary, TIMESTAMPDIFF(MINUTE, started_at, UTC_TIMESTAMP()) AS age"
        " FROM collections_agent_runs ORDER BY id DESC LIMIT 1"))).mappings().first()
    if not r:
        return run(None, "The daily run has never run")
    errors = (json.loads(r["summary"]) if r["summary"] else {}).get("errors") or []
    problem = None
    if r["status"] == "FAILED":
        problem = "The last run failed"
    elif r["status"] == "RUNNING" and r["age"] > COLLECTIONS_STUCK_HOURS * 60:
        problem = "The last run did not finish"
    elif r["age"] > COLLECTIONS_LATE_HOURS * 60:
        problem = "The daily run did not run in the last day"
    elif errors:
        problem = f"The last run had {len(errors) if isinstance(errors, list) else errors} errors"
    return run(r["started_at"].isoformat() + "Z", problem)


AGENTS: tuple = (
    Agent("enrollment", "Enrollment agent", "operations", _enrollment_work, _not_recorded,
          (("Today", "/enrollment/agent"), ("Calls", "/enrollment/agent-calls"), ("Rules", "/enrollment/agent-rules"))),
    Agent("billing", "Billing agent", "operations", _billing_work, _not_recorded,
          (("Today", "/billing/agent"), ("Calls", "/billing/agent/calls"), ("Rules", "/billing/agent/rules"))),
    Agent("payments", "Payment agent", "audit", _payment_work, _payment_runs,
          (("Payments", "/payments"), ("Audit", "/payments/audit"))),
    Agent("collections", "Collections agent", "operations", _collections_work, _collections_runs,
          (("Work list", "/past-due"),)),
)


def visible(user: dict) -> list:
    """The agents of the modules this login has. No modules in the token means none."""
    mods = user.get("modules")
    return [a for a in AGENTS if isinstance(mods, list) and a.module in mods]
