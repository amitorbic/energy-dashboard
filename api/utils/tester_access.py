"""Outside testers of the collections agent: what their login may reach.

A tester is a `users` row with role 9, made by scripts/create_tester.py. Testers
play every part (collector and manager) on DEMO accounts, so this is enforced for
every request in middleware/auth.py's require_auth, not page by page:

  * only the Past Due API is open, without imports, new accounts or the
    company-wide letter settings;
  * a removed tester is out at once, not when the token runs out;
  * while any account or AR line that is not DEMO is loaded, testers see nothing at all, so
    a real customer can never be shown to them.
"""

import os
from typing import Optional

from sqlalchemy import text

TESTER_ROLE = "9"
TESTER_MODULES = ["operations"]

_AUTH = "/api/auth/"
_COLLECTIONS = "/api/collections/"


def is_tester(role) -> bool:
    return str(role) == TESTER_ROLE


def path_open(method: str, path: str) -> bool:
    """Whether a tester's login may call this address."""
    if path.startswith(_AUTH):
        return True
    if not path.startswith(_COLLECTIONS):
        return False
    rest = path[len(_COLLECTIONS):].strip("/")
    if rest.startswith("import/"):
        return False
    if method.upper() == "POST" and rest == "accounts":
        return False
    if rest.startswith("agent/letters/"):       # send modes: one setting for the whole company
        return False
    return True


async def closed_reason(user_id) -> Optional[str]:
    """Why this tester may not go on right now, or None."""
    from utils.database import _tenant_factory

    async with _tenant_factory() as db:
        active = (await db.execute(text("SELECT access_until IS NOT NULL AND access_until < CURDATE() AS ended "
                                        "FROM users WHERE uid = :u AND role = :r LIMIT 1"),
                                   {"u": user_id, "r": int(TESTER_ROLE)})).first()
        if active is None:
            return "This tester login has been closed."
        if active.ended:
            return "This tester login has ended. Ask the person who invited you."
        real = (await db.execute(text(
            "SELECT 1 FROM collections_accounts "
            "WHERE account_number IS NULL OR account_number NOT LIKE 'DEMO-%' "
            "UNION ALL SELECT 1 FROM collections_ar_snapshot WHERE account_number NOT LIKE 'DEMO-%' LIMIT 1"
        ))).first()
        if real is not None:
            return "Testing is closed while customer accounts are loaded. Ask the person who invited you."
    return None


# =============================================================================
# DAILY LIMITS: every test call and every reply read costs AI credits
# =============================================================================

# kind -> (table, who column, when column, env name, per person, everyone together)
_LIMITS = {
    "call": ("collections_calls", "started_by", "started_at", "COLLECTIONS_CALLS_PER_DAY", 30, 100),
    "reply": ("collections_replies", "entered_by", "created_at", "COLLECTIONS_REPLIES_PER_DAY", 50, 200),
    "rule": ("collections_rules", "created_by", "created_at", "COLLECTIONS_RULES_PER_DAY", 30, 100),
}


def limits(kind: str) -> tuple[int, int]:
    """(per person, everyone together) in 24 hours. Env format: "30,100"."""
    *_, env, person, total = _LIMITS[kind]
    try:
        a, b = (int(x) for x in os.getenv(env, "").split(","))
        if a >= 0 and b >= 0:
            return a, b
    except ValueError:
        pass
    return person, total


async def limit_reached(db, kind: str, who: str) -> Optional[str]:
    """The message to show when no more calls or replies are allowed for now, or None."""
    table, col, at, *_ = _LIMITS[kind]
    person, total = limits(kind)
    mine, everyone = (await db.execute(text(
        f"SELECT COALESCE(SUM({col} = :w), 0), COUNT(*) FROM {table} "
        f"WHERE {at} > UTC_TIMESTAMP() - INTERVAL 1 DAY"), {"w": who[:100]})).one()
    what = {"call": "test calls", "reply": "replies", "rule": "new rules"}[kind]
    if int(mine) >= person:
        return f"You have used your {person} {what} for the last 24 hours. Try again tomorrow."
    if int(everyone) >= total:
        return f"All {total} {what} for the last 24 hours are used. Try again tomorrow."
    return None
