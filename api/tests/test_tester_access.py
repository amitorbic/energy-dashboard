"""What a tester's login can reach, and the daily limits."""
import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text

import middleware.auth as ma
from controllers import auth as auth_ctl
from controllers import collections_letters as letters
from scripts import create_tester
from utils import tester_access as ta
from utils.database import get_engine_for_db, _DEFAULT_DB
from utils.jwt_util import create_token


@pytest.mark.parametrize("method,path,ok", [
    ("GET", "/api/auth/me", True),
    ("GET", "/api/collections/agent/queue", True),
    ("GET", "/api/collections/accounts", True),
    ("POST", "/api/collections/agent/calls", True),
    ("POST", "/api/collections/agent/outbox/5/release", True),
    ("GET", "/api/collections/agent/letters", True),
    ("POST", "/api/collections/accounts", False),
    ("POST", "/api/collections/accounts/", False),
    ("POST", "/api/collections/import/ar-sheet", False),
    ("PUT", "/api/collections/agent/letters/FINAL/mode", False),
    ("GET", "/api/collectionsx", False),
    ("GET", "/api/payments", False),
    ("GET", "/api/enrollment/list", False),
    ("POST", "/api/voice/speak", False),
])
def test_addresses(method, path, ok):
    assert ta.path_open(method, path) is ok


def _ask(path, method="GET", closed=None, monkeypatch=None, role="9", **claims):
    async def reason(_):
        return closed
    monkeypatch.setattr(ta, "closed_reason", reason)
    token = create_token(1, "t", role, "t@test.com", extra_claims={"modules": ["operations"], **claims})
    req = SimpleNamespace(method=method, url=SimpleNamespace(path=path))
    return asyncio.run(ma.require_auth(req, SimpleNamespace(credentials=token)))


def test_tester_is_kept_to_past_due(monkeypatch):
    assert _ask("/api/collections/accounts", monkeypatch=monkeypatch)["role"] == "9"
    for path, kw in (("/api/payments", {}), ("/api/collections/accounts", {"closed": "closed"}),
                     ("/api/collections/accounts", {"must_change_password": True})):
        with pytest.raises(HTTPException) as e:
            _ask(path, monkeypatch=monkeypatch, **kw)
        assert e.value.status_code == 403
    assert _ask("/api/payments", monkeypatch=monkeypatch, role="3")       # everyone else as before


def test_tester_plays_manager_but_not_admin(monkeypatch):
    assert letters.is_manager("9") and letters.is_manager(1) and not letters.is_manager("3")
    assert letters.is_admin("1") and not letters.is_admin("9")
    with pytest.raises(HTTPException):
        ma.require_admin({"role": "9"}) if not asyncio.iscoroutinefunction(ma.require_admin) \
            else asyncio.run(ma.require_admin({"role": "9"}))


def test_tester_modules(monkeypatch):
    monkeypatch.setattr(auth_ctl, "get_configured_modules", lambda: ["sales", "operations"])
    assert auth_ctl._modules_for(9) == ["operations"] and auth_ctl._modules_for(1) == ["sales", "operations"]


def test_limits_from_env(monkeypatch):
    monkeypatch.setenv("COLLECTIONS_CALLS_PER_DAY", "2, 5")
    assert ta.limits("call") == (2, 5)
    monkeypatch.setenv("COLLECTIONS_CALLS_PER_DAY", "lots")
    assert ta.limits("call") == (30, 100)


class _Db:
    def __init__(self, mine, everyone):
        self.row = (mine, everyone)

    async def execute(self, *_):
        return SimpleNamespace(one=lambda: self.row)


@pytest.mark.parametrize("mine,everyone,word", [(0, 0, None), (29, 99, None), (30, 40, "your 30"), (1, 100, "All 100")])
def test_limit_reached(monkeypatch, mine, everyone, word):
    monkeypatch.delenv("COLLECTIONS_CALLS_PER_DAY", raising=False)
    said = asyncio.run(ta.limit_reached(_Db(mine, everyone), "call", "maria"))
    assert (said is None) if word is None else word in said


def test_tester_login_in_the_database():
    """Real SQL, rolled back: make, refuse a second one, reset, remove; other logins are safe."""
    from sqlalchemy.ext.asyncio import AsyncSession

    async def go():
        eng = get_engine_for_db(_DEFAULT_DB)
        await eng.dispose()
        mail, name = f"{uuid.uuid4().hex}@test.com", uuid.uuid4().hex
        async with AsyncSession(eng) as db:
            try:
                pw = await create_tester.add(db, name, mail)
                row = (await db.execute(text("SELECT role, must_change_password, password FROM users WHERE email=:e"),
                                        {"e": mail})).one()
                assert (row.role, row.must_change_password, row.password) == (9, 1, auth_ctl.md5_hash(pw))
                with pytest.raises(SystemExit):
                    await create_tester.add(db, "someone else", mail)
                assert await create_tester.reset(db, mail) != pw
                uid = (await db.execute(text("SELECT uid FROM users WHERE email=:e"), {"e": mail})).scalar()
                ended = text("SELECT access_until < CURDATE() + INTERVAL 14 DAY, access_until >= CURDATE() "
                             "FROM users WHERE uid=:u")
                assert tuple((await db.execute(ended, {"u": uid})).one()) == (0, 1)   # 14 days by default
                await create_tester.extend(db, mail, 3)
                await db.execute(text("UPDATE users SET access_until = CURDATE() - INTERVAL 1 DAY WHERE uid=:u"),
                                 {"u": uid})
                gone = text("SELECT access_until IS NOT NULL AND access_until < CURDATE() FROM users WHERE uid=:u")
                assert (await db.execute(gone, {"u": uid})).scalar() == 1     # what closed_reason checks
                with pytest.raises(SystemExit):
                    await create_tester.extend(db, mail, 0)
                assert await ta.limit_reached(db, "call", name) is None
                assert await ta.limit_reached(db, "reply", name) is None
                await create_tester.remove(db, mail)
                await db.execute(text("INSERT INTO users (name, email, password, role) VALUES (:n, :e, 'x', 1)"),
                                 {"n": name, "e": mail})
                for f in (create_tester.remove, create_tester.reset):
                    with pytest.raises(SystemExit):
                        await f(db, mail)
            finally:
                await db.rollback()
        assert await ta.closed_reason(-1)           # no such tester: shut out
        await eng.dispose()
    asyncio.run(go())
