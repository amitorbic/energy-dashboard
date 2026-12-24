"""
The billing agent's daily work: what is waiting at each step of billing today.

EDI in -> processed -> bills generated -> PDF -> checked -> reverted/rebilled
-> posted -> printed / mailed / emailed.

It only reads. Each batch says how many items wait and where a person handles
them; the agent never generates, posts, reverts or sends a bill by itself.
The counts come from the same code the Review and Delivery screens use, so the
two can never disagree.
"""
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import bill_delivery

CAP = 1000          # unknown items are counted up to this many


async def _count(db: AsyncSession, sql: str) -> int:
    return int((await db.execute(text(sql))).scalar() or 0)


def _batch(key: str, step: str, label: str, count: int, link: str, kind: str, why: Optional[str] = None,
           more: bool = False) -> dict:
    """kind: DO = a person can do it now in bulk; FIX = needs looking at first; WAIT = nothing to do yet."""
    return {"key": key, "step": step, "label": label, "count": count, "more": more, "link": link,
            "kind": kind, "why": why}


async def today(db: AsyncSession) -> dict:
    from routers import billing_engine as be      # the Review screen's own code

    batches: list[dict] = []

    # 1. EDI processed, but something in it is not known yet
    for key, label, sql, why in (
        ("unmatched_esi", "Usage for an ESI ID with no active contract", "edi_867_usage WHERE status = 'no_contract'",
         "Usage arrived for an ESI ID that had no active contract when the file was read."),
        ("unknown_charges", "TDSP charges with no mapping", "edi_810_line_items WHERE status = 'unmapped'",
         "A TDSP charge code has no charge mapping yet, so the bill cannot show it."),
    ):
        n = await _count(db, f"SELECT COUNT(*) FROM (SELECT 1 FROM {sql} LIMIT {CAP + 1}) t")
        if n:
            batches.append(_batch(key, "unknown", label, min(n, CAP), "/billing/review", "FIX", why, more=n > CAP))

    # 2. Periods ready to generate
    ready = await be.review_ready_to_generate(date_from=None, date_to=None, exception=None, limit=1, db=db)
    clean = ready["counts"].get("none", 0)
    if clean:
        batches.append(_batch("generate_clean", "generate", "Periods with no exceptions, ready to generate",
                              clean, "/billing/review", "DO"))
    for exc, n in sorted(ready["counts"].items()):
        if exc == "none":
            continue
        kind = "WAIT" if exc == "waiting_for_810" else "FIX"
        why = "Cannot be generated until this is cleared." if exc in ready["cant_generate"] else None
        batches.append(_batch(f"generate:{exc}", "generate", f"Periods flagged: {exc.replace('_', ' ')}",
                              n, "/billing/review", kind, why))

    # 3. Generated, not posted: every bill is looked at before posting (user, 2026-12-24)
    gen = await be.review_generated(date_from=None, date_to=None, exception=None, limit=1, db=db)
    holds = set(gen["holds"])
    names = {c["key"]: c["label"] for c in gen["checks"]}
    if gen["all"]:
        batches.append(_batch("audit_all", "audit", "Generated bills to look at (PDF) before posting", gen["all"],
                              "/billing/review", "DO", "Every bill is checked, not only the flagged ones."))
    for exc, n in sorted(gen["counts"].items()):
        if exc == "none":
            continue
        hold = exc in holds
        batches.append(_batch(f"audit:{exc}", "audit",
                              f"{'Held' if hold else 'Flagged'}: {names.get(exc) or exc.replace('_', ' ')}", n, "/billing/review",
                              "FIX", "Cannot be posted while this is open." if hold else None))

    # 4. Posted, not delivered yet
    waiting = await bill_delivery.queue(db)
    no_mode = sum(1 for i in waiting if i.get("mode_error"))
    if no_mode:
        batches.append(_batch("deliver:no_mode", "deliver", "Posted bills with no way to deliver them", no_mode,
                              "/billing/delivery", "FIX", "The customer's home has no usable bill mode."))
    for step, label in (("print", "Posted bills to print"), ("mail", "Printed bills to mark as mailed"),
                        ("email", "Posted bills to email")):
        n = sum(1 for i in waiting if step in (i.get("todo") or []))
        if n:
            batches.append(_batch(f"deliver:{step}", "deliver", label, n, "/billing/delivery", "DO"))

    # 5. What callers asked for on billing calls
    rows = (await db.execute(text(
        "SELECT kind, COUNT(*) FROM billing_call_requests WHERE status = 'PENDING' GROUP BY kind"))).all()
    for kind, n in rows:
        batches.append(_batch(f"calls:{kind}", "calls", REQUEST_LABELS.get(kind, kind), int(n),
                              "/billing/agent/calls", "DO", "Recorded on a call; nothing changes until a person decides."))

    return {"batches": batches, "steps": STEPS}


STEPS = [
    {"key": "unknown", "label": "EDI processed: not known yet"},
    {"key": "generate", "label": "Ready to generate"},
    {"key": "audit", "label": "Generated: check the bills, then post"},
    {"key": "deliver", "label": "Posted: print, mail, email"},
    {"key": "calls", "label": "Asked for on calls"},
]

REQUEST_LABELS = {
    "DISPUTE": "Bill disputes from calls",
    "RESEND": "Requests to send a bill again",
    "DELIVERY": "Requests to change how bills are delivered",
}
