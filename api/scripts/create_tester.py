"""Make, reset, list or remove a tester login for the collections agent.

A tester sees the Past Due pages only (utils/tester_access.py). Run it by hand on
the server, next to the database:

    cd /var/www/energyapp/api
    python3 scripts/create_tester.py add "Maria Lopez" maria@example.com        # 14 days
    python3 scripts/create_tester.py add "Maria Lopez" maria@example.com --days 7
    python3 scripts/create_tester.py extend maria@example.com --days 14
    python3 scripts/create_tester.py reset maria@example.com
    python3 scripts/create_tester.py list
    python3 scripts/create_tester.py remove maria@example.com

add and reset print a one-time password on this screen only. The tester has to
choose a new one at the first login. A login ends by itself after its days (the
last day still works); extend gives it more days from today. Only tester logins
can be changed here.
"""
import argparse
import asyncio
import secrets
import sys
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

from controllers.auth import md5_hash  # noqa: E402
from utils.database import _tenant_factory, engine  # noqa: E402
from utils.tester_access import TESTER_ROLE  # noqa: E402

ROLE = int(TESTER_ROLE)
DAYS = 14


def _password() -> str:
    letters = "abcdefghjkmnpqrstuvwxyz23456789"      # no look-alikes: it is read out or typed over
    return "-".join("".join(secrets.choice(letters) for _ in range(5)) for _ in range(3))


def _days(days: int) -> int:
    if not 1 <= days <= 90:
        raise SystemExit("Give between 1 and 90 days.")
    return days


async def add(db, name: str, email: str, days: int = DAYS) -> str:
    name, email = name.strip(), email.strip().lower()
    if not name or "@" not in email or "@" in name:
        raise SystemExit("Give a name and an email address.")
    # people log in with either one, so neither may already be in use
    if (await db.execute(text("SELECT 1 FROM users WHERE email IN (:e, :n) OR name IN (:e, :n) LIMIT 1"),
                         {"e": email, "n": name})).first():
        raise SystemExit("That name or email address already has a login.")
    pw = _password()
    await db.execute(text("INSERT INTO users (name, email, password, role, must_change_password, access_until) "
                          "VALUES (:n, :e, :p, :r, 1, CURDATE() + INTERVAL :d DAY)"),
                     {"n": name, "e": email, "p": md5_hash(pw), "r": ROLE, "d": _days(days)})
    return pw


async def reset(db, email: str) -> str:
    pw = _password()
    done = await db.execute(text("UPDATE users SET password = :p, must_change_password = 1 "
                                 "WHERE email = :e AND role = :r"),
                            {"p": md5_hash(pw), "e": email.strip().lower(), "r": ROLE})
    if not done.rowcount:
        raise SystemExit("No tester has that email address.")
    return pw


async def extend(db, email: str, days: int = DAYS) -> None:
    done = await db.execute(text("UPDATE users SET access_until = CURDATE() + INTERVAL :d DAY "
                                 "WHERE email = :e AND role = :r"),
                            {"d": _days(days), "e": email.strip().lower(), "r": ROLE})
    if not done.rowcount:
        raise SystemExit("No tester has that email address.")


async def remove(db, email: str) -> None:
    done = await db.execute(text("DELETE FROM users WHERE email = :e AND role = :r"),
                            {"e": email.strip().lower(), "r": ROLE})
    if not done.rowcount:
        raise SystemExit("No tester has that email address.")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    p = sub.add_parser("add")
    p.add_argument("name")
    p.add_argument("email")
    p.add_argument("--days", type=int, default=DAYS)
    p = sub.add_parser("extend")
    p.add_argument("email")
    p.add_argument("--days", type=int, default=DAYS)
    for w in ("reset", "remove"):
        sub.add_parser(w).add_argument("email")
    sub.add_parser("list")
    a = ap.parse_args()
    try:
        async with _tenant_factory() as db:
            if a.what == "list":
                rows = (await db.execute(text("SELECT name, email, must_change_password, access_until, last_login "
                                              "FROM users WHERE role = :r ORDER BY name"), {"r": ROLE})).all()
                for n, e, must, until, seen in rows:
                    print(f"{n} <{e}>  {'until ' + str(until) if until else 'no end date'}"
                          f"  {'last login ' + seen.strftime('%Y-%m-%d %H:%M') + ' (server time)' if seen else 'no login yet'}"
                          f"{'  (has not chosen a password yet)' if must else ''}")
                print(f"{len(rows)} testers.")
                return
            if a.what == "remove":
                await remove(db, a.email)
                print("Removed. The login stopped working now.")
            elif a.what == "extend":
                await extend(db, a.email, a.days)
                print(f"Extended: the login works for {a.days} more days.")
            else:
                pw = await (add(db, a.name, a.email, a.days) if a.what == "add" else reset(db, a.email))
                print(f"One-time password: {pw}\nShown only once. Send it to the tester yourself.")
            await db.commit()
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
