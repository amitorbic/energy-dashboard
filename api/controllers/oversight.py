"""Agent oversight: one view over every agent, and its mistake checks.

It watches; it does not start, stop or correct an agent. The only thing it
writes is its own log (migration 105), and that log is only added to.

An agent or check that could not be read is shown as not read. It is never
counted as fine.
"""
import hashlib
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import oversight_agents as agents
from controllers import oversight_checks as checks

logger = logging.getLogger(__name__)
LIST_MAX = 200
OPENED, REFUSED, LOOKED_AT, REOPENED = "OPENED", "REFUSED", "LOOKED_AT", "REOPENED"


class OversightError(Exception):
    """Something the person can act on; the message is shown."""


@asynccontextmanager
async def read_only(db: AsyncSession):
    """A session of its own on which the database refuses every change."""
    async with db.bind.connect() as conn:
        try:
            await conn.execute(text("SET SESSION TRANSACTION READ ONLY"))
            await conn.commit()
            session = AsyncSession(bind=conn, expire_on_commit=False)
            try:
                yield session
            finally:
                await session.close()
        finally:
            try:
                await conn.rollback()
                await conn.execute(text("SET SESSION TRANSACTION READ WRITE"))
                await conn.commit()
            except BaseException:
                await conn.invalidate()      # never hand a read-only connection to the rest of the app
                raise


def _why(e: Exception, what: str) -> str:
    """What to show. The error's own words stay out: they can hold customer data."""
    code = e.orig.args[0] if isinstance(e, DBAPIError) and getattr(e.orig, "args", None) else None
    logger.error("Oversight could not read %s: %s %s", what, type(e).__name__, code or "")
    if code in (1146, 1054):
        return "Not set up on this system yet"
    if code == 1792:
        return "Stopped: it tried to change something while being read"
    return "Could not be read"


async def log(db: AsyncSession, user: dict, action: str, check_key: Optional[str] = None,
              ref_id: Optional[int] = None, fingerprint: Optional[str] = None, note: Optional[str] = None) -> None:
    await db.execute(text("""
        INSERT INTO oversight_log (at_utc, username, user_id, action, check_key, ref_id, fingerprint, note)
        VALUES (UTC_TIMESTAMP(), :u, :uid, :a, :c, :r, :f, :n)"""),
        {"u": str(user.get("username") or "unknown")[:100], "uid": user.get("user_id"), "a": action, "c": check_key,
         "r": ref_id, "f": fingerprint, "n": note})
    await db.commit()


def fingerprint(row: dict) -> str:
    return hashlib.sha256(f"{row['what']}|{row['found']}".encode()).hexdigest()


async def _marks(db: AsyncSession, key: Optional[str] = None) -> dict:
    """The last word on each finding: looked at, or opened again."""
    rows = (await db.execute(text(f"""
        SELECT l.check_key, l.ref_id, l.action, l.fingerprint, l.note, l.username, l.at_utc FROM oversight_log l
        JOIN (SELECT MAX(id) id FROM oversight_log WHERE action IN ('LOOKED_AT', 'REOPENED')
              {'AND check_key = :k' if key else ''} GROUP BY check_key, ref_id) x ON x.id = l.id"""),
        {"k": key} if key else {})).mappings().all()
    return {(r["check_key"], r["ref_id"]): r for r in rows if r["action"] == LOOKED_AT}


def _looked_at(marks: dict, key: str, row: dict):
    m = marks.get((key, row["id"]))
    return m if m and m["fingerprint"] == fingerprint(row) else None


async def overview(db: AsyncSession, user: dict) -> dict:
    marks, out = await _marks(db), []
    async with read_only(db) as ro:
        async def read(what, call):
            try:
                return await call, None
            except Exception as e:      # one agent that cannot be read must not hide the others
                return None, _why(e, what)
            finally:
                await ro.rollback()

        for a in agents.visible(user):
            work, work_error = await read(f"{a.key} work", a.work(ro, user))
            runs, runs_error = await read(f"{a.key} runs", a.runs(ro)) if a.runs else (None, None)
            found = []
            for c in (c for c in checks.CHECKS.values() if c.agent == a.key):
                rows, error = await read(c.key, checks.find(ro, c.key))
                open_ = [r for r in rows or [] if not _looked_at(marks, c.key, r)]
                found.append({"key": c.key, "label": c.label, "kind": c.kind, "error": error,
                              "open": None if error else len(open_),
                              "looked_at": None if error else len(rows) - len(open_)})
            out.append({
                "key": a.key, "name": a.name, "links": [{"label": t, "href": h} for t, h in a.links],
                "work": [w for w in work or [] if w["count"]], "work_error": work_error,
                "run": runs, "run_error": runs_error, "checks": found,
                "wrong": sum(c["open"] or 0 for c in found if c["kind"] == checks.WRONG),
                "to_check": sum(c["open"] or 0 for c in found if c["kind"] == checks.CHECK),
                "not_read": sum(bool(c["error"]) for c in found) + bool(work_error) + bool(runs_error),
            })
    return {"at": datetime.now(timezone.utc).isoformat(), "agents": out}


def _check_for(user: dict, key: str):
    """The check, only when its agent is one this login may see."""
    c = checks.CHECKS.get(key)
    if not c or c.agent not in {a.key for a in agents.visible(user)}:
        raise LookupError("No such check")
    return c


async def _rows(db: AsyncSession, key: str) -> list:
    async with read_only(db) as ro:
        try:
            return await checks.find(ro, key)
        except Exception as e:
            raise OversightError(_why(e, key)) from None


async def findings(db: AsyncSession, user: dict, key: str, looked_at: bool = False) -> dict:
    c = _check_for(user, key)
    marks, out = await _marks(db, key), []
    for r in await _rows(db, key):
        m = _looked_at(marks, key, r)
        if bool(m) == looked_at:
            out.append({"id": r["id"], "what": r["what"], "found": r["found"], "fingerprint": fingerprint(r),
                        "note": m["note"] if m else None, "by": m["username"] if m else None,
                        "at": m["at_utc"].isoformat() + "Z" if m else None})
    return {"key": key, "label": c.label, "kind": c.kind, "link": c.link, "total": len(out), "rows": out[:LIST_MAX]}


async def mark(db: AsyncSession, user: dict, key: str, ref_id: int, seen: str, note: str, looked_at: bool) -> None:
    """Say a finding was looked at, or open it again. The record itself is not touched."""
    _check_for(user, key)
    note = (note or "").strip()
    if not note:
        raise OversightError("Write what you found, so the next person can follow it.")
    row = next((r for r in await _rows(db, key) if r["id"] == ref_id), None)
    if not row:
        raise LookupError("This finding is no longer there")
    if fingerprint(row) != seen:
        raise OversightError("This finding has changed since you opened it. Refresh and look again.")
    await log(db, user, LOOKED_AT if looked_at else REOPENED, key, ref_id, seen, note[:500])


async def history(db: AsyncSession, user: dict, limit: int = 100) -> list:
    """The log, newest first. Lines about an agent this login may not see are left out."""
    seen = {a.key for a in agents.visible(user)}
    keys = [k for k, c in checks.CHECKS.items() if c.agent in seen]
    rows = (await db.execute(text("SELECT id, at_utc, username, action, check_key, ref_id, note FROM oversight_log"
                                  " ORDER BY id DESC LIMIT :n"), {"n": limit})).mappings().all()
    return [{"id": r["id"], "at": r["at_utc"].isoformat() + "Z", "username": r["username"], "action": r["action"],
             "about": checks.CHECKS[r["check_key"]].label if r["check_key"] in keys else None,
             "ref_id": r["ref_id"], "note": r["note"]}
            for r in rows if not r["check_key"] or r["check_key"] in keys]
