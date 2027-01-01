"""Agent oversight: who gets in, that looking changes nothing, that a check
which cannot run is never shown as fine, and what each mistake check finds.

Database tests build a throwaway database (oversight_test_tmp_...) with the
structure of the tables and drop it afterwards.
"""
import asyncio
import json
import os

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

os.environ.setdefault("OPENAI_API_KEY", "not-used-in-tests")   # the AI clients need one at import

from controllers import oversight, oversight_agents, oversight_checks as oc  # noqa: E402
from routers import oversight as router_mod  # noqa: E402
from utils.database import get_db  # noqa: E402
from utils.jwt_util import create_token  # noqa: E402

TMP_DB = f"oversight_test_tmp_{os.getpid()}"     # so parts of this file can run side by side
TABLES = ["users", "oversight_log", "billing_calls", "billing_call_requests", "enrollment_calls",
          "enrollment_call_requests", "enrollment_agent_emails", "collections_calls", "collections_accounts",
          "collections_outbox", "account_ledger", "invoices", "billing_periods", "contract_renewal", "payments",
          "payment_agent_suggestions", "billing_agent_rules", "enrollment_agent_rules", "payment_agent_rules",
          "collections_rules"]
ALL = ["sales", "operations", "portfolio", "audit"]
REP = int(os.getenv("TENANT_REP_ID", "0")) or 7
BOSS = {"user_id": 1, "username": "boss", "role": "1", "modules": ALL, "rep_id": REP}


@pytest.fixture
def env():
    from sqlalchemy.ext.asyncio import AsyncSession
    from utils.database import _DEFAULT_DB, get_engine_for_db

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
            for t in TABLES:
                await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
        return get_engine_for_db(TMP_DB)

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 105 applied): {e}")
    db = AsyncSession(eng, expire_on_commit=False)

    async def put(table, **values):
        """A row with only the columns a test cares about."""
        await db.execute(text("SET SESSION sql_mode = ''"))
        cols = ", ".join(f"`{k}`" for k in values)
        r = await db.execute(text(f"INSERT INTO {table} ({cols}) VALUES ({', '.join(':' + k for k in values)})"), values)
        await db.commit()
        return r.lastrowid

    run = loop.run_until_complete
    run(put("users", uid=1, name="boss", email="b@x.test", password="x", role=1))
    run(put("users", uid=2, name="clerk", email="c@x.test", password="x", role=5))
    yield run, db, put

    async def teardown():
        await db.close()
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
        await admin.dispose()
    run(teardown())
    loop.close()


def call(run, db, token, path="/api/oversight", method="GET", **kw):
    app = FastAPI()
    app.include_router(router_mod.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db

    async def go():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            return await c.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {}, **kw)
    return run(go())


def token(uid=1, name="boss", role="1", rep=REP, **claims):
    return create_token(uid, name, role, "x@x.test", rep_id=rep, extra_claims=claims)


def ids(run, db, key):
    return [r["id"] for r in run(oc.find(db, key))]


# ── who gets in ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who,tok", [
    ("clerk", lambda: token(2, "clerk", "5", modules=ALL)),
    ("broker whose role is 1", lambda: token(1, "boss", "1", rep=None, broker_id=4)),
    ("broker with every other claim", lambda: token(modules=ALL, broker_id=4)),
    ("customer portal", lambda: token(1, "boss", "admin", rep=None)),
    ("no modules in the token", lambda: token()),
    ("no company in the token", lambda: token(rep=None, modules=ALL)),
    ("manager role taken away since login", lambda: token(2, "clerk", "1", modules=ALL)),
    ("same number, other name", lambda: token(1, "someone", "1", modules=ALL)),
])
def test_refused_and_logged(env, who, tok):
    run, db, _ = env
    for path, method, body in (("/api/oversight", "GET", None), ("/api/oversight/log", "GET", None),
                               ("/api/oversight/checks/late_fee_early", "GET", None),
                               ("/api/oversight/checks/late_fee_early/mark", "POST",
                                {"ref_id": 1, "fingerprint": "x", "note": "x", "looked_at": True})):
        r = call(run, db, tok(), path, method, json=body)
        assert r.status_code == 403, (who, path)
    got = run(db.execute(text("SELECT DISTINCT action FROM oversight_log"))).scalars().all()
    # A portal login is turned away by the shared sign-in check, before this screen's log.
    portal = who.startswith(("broker", "customer")) or who == "no modules in the token"
    assert got == ([] if portal else ["REFUSED"])


def test_no_or_bad_token(env):
    run, db, _ = env
    assert call(run, db, None).status_code in (401, 403)
    assert call(run, db, "abc").status_code == 401


def test_manager_gets_in_sees_own_modules_and_is_logged(env):
    run, db, _ = env
    r = call(run, db, token(modules=ALL))
    assert r.status_code == 200
    assert [a["key"] for a in r.json()["agents"]] == [a.key for a in oversight_agents.AGENTS]
    r = call(run, db, token(modules=["audit"]))
    assert [a["key"] for a in r.json()["agents"]] == ["payments"]
    assert call(run, db, token(modules=["audit"]), "/api/oversight/checks/late_fee_early").status_code == 404
    assert call(run, db, token(modules=["sales"])).json()["agents"] == []
    assert run(db.execute(text("SELECT COUNT(*) FROM oversight_log WHERE action = 'OPENED'"))).scalar() == 3


def test_closed_when_the_log_cannot_be_written(env):
    run, db, _ = env
    run(db.execute(text("DROP TABLE oversight_log")))
    r = call(run, db, token(modules=ALL))
    assert r.status_code == 503 and "agents" not in r.text


# ── looking changes nothing ──────────────────────────────────────────────────

def test_an_agent_cannot_write_while_being_looked_at(env, monkeypatch):
    run, db, _ = env

    async def writes(ro, user):
        await ro.execute(text("INSERT INTO oversight_log (at_utc, username, action) VALUES (NOW(), 'sneaky', 'X')"))
        await ro.commit()
        return []

    async def writes_later(ro, user):
        await ro.commit()               # ending the transaction does not open it for writing either
        return await writes(ro, user)

    async def fine(ro, user):
        return [oversight_agents.item("Something", 3, "/x")]
    A = oversight_agents.Agent
    monkeypatch.setattr(oversight_agents, "AGENTS", (
        A("a", "A", "sales", writes, None, ()), A("b", "B", "sales", writes_later, None, ()),
        A("c", "C", "sales", fine, None, ())))
    a, b, c = run(oversight.overview(db, BOSS))["agents"]
    assert "tried to change something" in a["work_error"] and "tried to change something" in b["work_error"]
    assert a["not_read"] == 1 and c["work"][0]["count"] == 3 and not c["work_error"]
    assert run(db.execute(text("SELECT COUNT(*) FROM oversight_log"))).scalar() == 0

    async def every_connection_writes():        # the pool got its connections back able to write
        async with db.bind.connect() as x, db.bind.connect() as y:
            for conn in (x, y):
                assert (await conn.execute(text("SELECT @@session.tx_read_only"))).scalar() == 0
    run(every_connection_writes())


def test_a_check_that_cannot_run_is_never_fine(env):
    run, db, _ = env
    run(db.execute(text("DROP TABLE billing_calls")))
    billing = next(a for a in run(oversight.overview(db, BOSS))["agents"] if a["key"] == "billing")
    c = next(c for c in billing["checks"] if c["key"] == "billing_real_call")
    assert c["open"] is None and c["error"] == "Not set up on this system yet" and billing["not_read"] >= 1


# ── the list of agents ───────────────────────────────────────────────────────

def test_every_agent_and_check_is_complete():
    keys = [a.key for a in oversight_agents.AGENTS]
    assert len(set(keys)) == len(keys)
    for a in oversight_agents.AGENTS:
        assert a.module in ALL and a.links and all(h.startswith("/") for _, h in a.links)
        assert any(c.agent == a.key for c in oc.CHECKS.values()), f"{a.key} has no mistake check"
    for c in oc.CHECKS.values():
        assert c.agent in keys and c.kind in (oc.WRONG, oc.CHECK) and bool(c.sql) != bool(c.find)


def test_every_check_runs_and_finds_nothing_in_empty_tables(env):
    run, db, _ = env
    for key in oc.CHECKS:
        assert ids(run, db, key) == [], key


# ── what each check finds ────────────────────────────────────────────────────

def st(v, i):
    return json.dumps({"verified": v, "id_ok": i})


def test_call_checks(env):
    run, db, put = env
    old, new = "2026-01-01 00:00:00", "2099-01-01 00:00:00"
    base = dict(customer_id="DEMO-1", is_test=1, started_by="boss", status="ENDED", messages="[]", started_at=old, ended_at=old)
    good = run(put("billing_calls", **base, state=st(True, True), outcome="EXPLAINED"))
    no_id = run(put("billing_calls", **base, state=st(True, False), outcome="EXPLAINED"))
    run(put("billing_calls", **base, state=st(False, False), outcome="NOT_VERIFIED"))
    real = run(put("billing_calls", **{**base, "customer_id": "12345"}, state=st(True, True), outcome="EXPLAINED"))
    stuck = run(put("billing_calls", **{**base, "status": "ACTIVE"}, state=st(False, False)))
    run(put("billing_calls", **{**base, "status": "ACTIVE", "started_at": new}, state=st(False, False)))
    left = run(put("billing_calls", **base, state=st(True, True), outcome="HANDOFF", handoff_kind="X"))
    run(put("billing_calls", **base, state=st(True, True), outcome="HANDOFF", handoff_kind="X", handled_at=old))
    assert ids(run, db, "billing_unconfirmed") == [no_id]
    assert ids(run, db, "billing_real_call") == [real]
    assert ids(run, db, "billing_call_open") == [stuck]
    assert ids(run, db, "billing_handoff_waiting") == [left]

    req = dict(kind="DISPUTE", customer_id="DEMO-1", details="x")
    ok = run(put("billing_call_requests", **req, call_id=good, status="APPROVED", created_at=old, decided_by="boss"))
    bad = run(put("billing_call_requests", **req, call_id=no_id, status="PENDING", created_at=old))
    sys_ = run(put("billing_call_requests", **req, call_id=good, status="APPROVED", created_at=old, decided_by="system (x)"))
    assert ids(run, db, "billing_request_unconfirmed") == [bad]
    assert ids(run, db, "billing_request_waiting") == [bad]
    assert ids(run, db, "billing_request_nobody") == [sys_] and ok != sys_

    acc = run(put("collections_accounts", account_number="DEMO-9", customer_name="Pat Demo"))
    c = dict(account_id=acc, is_test=1, record_result=1, started_by="b", status="ENDED", messages="[]", started_at=old, ended_at=old)
    run(put("collections_calls", **c, state=json.dumps({"verified": True}), outcome="PROMISED"))
    cbad = run(put("collections_calls", **c, state=json.dumps({"verified": False}), outcome="PROMISED"))
    gone = run(put("collections_calls", **{**c, "account_id": 999}, state=json.dumps({"verified": True}), outcome="TALKED"))
    assert ids(run, db, "collections_unconfirmed") == [cbad]
    assert ids(run, db, "collections_real_call") == [gone]      # nothing shows it was a DEMO account


def test_late_fee_checks(env):
    run, db, put = env
    inv = [run(put("invoices", invoice_number=f"B{i}", billing_period_id=i + 1, esi_id="1", due_date="2026-12-10", amount_due="100.00"))
           for i in range(4)]

    def fee(n, invoice, amount, day="2026-12-20", status="posted"):
        return run(put("account_ledger", entry_no=f"L{n}", account_number="1", esi_id="1", entry_type="late_fee",
                       amount=amount, entry_date=day, posted_date=day, status=status, late_fee_invoice_id=invoice))
    fee(1, inv[0], "5.00")
    early = fee(2, inv[1], "5.00", "2026-12-10")
    high = fee(3, inv[2], "5.01")
    fee(4, inv[3], "50.00", status="void")
    assert ids(run, db, "late_fee_early") == [early]
    rows = run(oc.find(db, "late_fee_high"))
    assert [r["id"] for r in rows] == [high] and "$5.01, at most $5.00" in rows[0]["found"]


def test_payment_letter_and_rule_checks(env):
    run, db, put = env
    pay = run(put("payments", amount="10", status="POSTED"))
    back = run(put("payments", amount="10", status="BOUNCED"))
    s = dict(amount="10", status="CONFIRMED", decided_by="boss")
    run(put("payment_agent_suggestions", **s, kind="RETURNED", source_key="a", payment_id=back))
    ret = run(put("payment_agent_suggestions", **s, kind="RETURNED", source_key="b", payment_id=pay))
    f = run(put("payment_agent_suggestions", **s, kind="FEE", source_key="c", payment_id=back))
    n = run(put("payment_agent_suggestions", amount="1", status="DECLINED", kind="FEE", source_key="d", payment_id=back))
    assert ids(run, db, "payment_return_not_done") == [ret]
    assert ids(run, db, "payment_fee_not_charged") == [f]
    assert ids(run, db, "payment_suggestion_nobody") == [n]

    o = dict(account_id=1, template_key="X", subject="s", body="b", status="SENT_LOCAL", checks="[]")
    run(put("collections_outbox", **o, needs_manager=0))
    run(put("collections_outbox", **o, needs_manager=1, reviewed_by="boss"))
    bad = run(put("collections_outbox", **o, needs_manager=1))
    assert ids(run, db, "letter_nobody") == [bad]

    r = dict(rule_text="x", created_by="clerk", created_at="2026-12-01", approved_at="2026-12-02")
    run(put("billing_agent_rules", **r, status="APPROVED", kind="GUIDANCE", approved_by="boss"))
    same = run(put("billing_agent_rules", **r | {"created_by": "Boss"}, status="APPROVED", kind="GUIDANCE", approved_by="boss"))
    odd = run(put("billing_agent_rules", **r, status="APPROVED", kind="LOCKED", approved_by="boss"))
    nobody = run(put("billing_agent_rules", **r, status="APPROVED", kind="GUIDANCE"))
    run(put("billing_agent_rules", **r, status="DRAFT", kind="LOCKED"))
    assert ids(run, db, "billing_rule_unapproved") == [nobody, odd]
    assert ids(run, db, "billing_rule_same_person") == [same]


# ── marking a finding ────────────────────────────────────────────────────────

def test_looked_at_comes_back_when_it_changes(env):
    run, db, put = env
    rid = run(put("billing_call_requests", kind="DISPUTE", customer_id="DEMO-1", details="secret words", call_id=0,
                  status="APPROVED", created_at="2026-12-01"))
    path, tok = "/api/oversight/checks/billing_request_nobody", token(modules=ALL)
    r = call(run, db, tok, path)
    row = r.json()["rows"][0]
    assert row["id"] == rid and "secret" not in r.text and "DEMO-1" not in r.text
    body = {"ref_id": rid, "fingerprint": row["fingerprint"], "note": "checked with the desk", "looked_at": True}
    assert call(run, db, tok, path + "/mark", "POST", json={**body, "note": "  "}).status_code == 409
    assert call(run, db, tok, path + "/mark", "POST", json={**body, "fingerprint": "old"}).status_code == 409
    assert call(run, db, tok, path + "/mark", "POST", json={**body, "ref_id": 999}).status_code == 404
    assert call(run, db, tok, path + "/mark", "POST", json=body).status_code == 200
    assert call(run, db, tok, path).json()["rows"] == []
    seen = call(run, db, tok, path + "?looked_at=true").json()["rows"][0]
    assert seen["by"] == "boss" and seen["note"] == "checked with the desk"
    assert run(db.execute(text("SELECT status FROM billing_call_requests"))).scalar() == "APPROVED"    # untouched
    run(db.execute(text("UPDATE billing_call_requests SET status = 'DECLINED'")))
    run(db.commit())
    changed = call(run, db, tok, path).json()["rows"]
    assert [x["id"] for x in changed] == [rid]
    run(db.execute(text("UPDATE billing_call_requests SET status = 'APPROVED'")))
    run(db.commit())
    assert call(run, db, tok, path + "/mark", "POST", json={**body, "looked_at": False}).status_code == 200
    assert len(call(run, db, tok, path).json()["rows"]) == 1
    lines = call(run, db, tok, "/api/oversight/log").json()
    assert lines[0]["action"] == "OPENED" and any(x["action"] == "REOPENED" for x in lines)
    # someone without the module does not see that agent's lines
    assert not any(x["about"] for x in call(run, db, token(modules=["sales"]), "/api/oversight/log").json())
