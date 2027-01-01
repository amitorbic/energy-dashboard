"""Enrollment engine: home + customer ID + default + new contract together or
nothing; Renewal/B&E keep the home; Assignment replaces the customer.

Builds a throwaway database (enroll_test_tmp_<pid>) with the structure of the
tables it touches and drops it afterwards; the dev database is not touched.
"""
import asyncio
import os
from datetime import date, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from controllers import enrollment_core as C
from routers import enrollment_engine as R

TMP_DB = f"enroll_test_tmp_{os.getpid()}"   # own name, so test files can run side by side
TABLES = ["enrollment_masterroll", "contract_renewal", "confirmation_log", "enrollment_batches",
          "enrollment_history", "customer_id_counter", "esi_id_master", "tdsp_meter_read_calendar",
          "account_ledger", "enrollment_start_dates", "ercot_responses", "edi_867_usage",
          "billing_periods", "invoices", "plan_codes", "enrollment_audit_marks", "enrollment",
          "tax_jurisdiction_rates", "enrollment_agent_rules", "enrollment_agent_emails",
          "collections_agent_settings", "broker", "confirmation_audit_log",
          "enrollment_calls", "enrollment_call_requests",
          "enrollment_outside_maps", "enrollment_outside_accounts"]
USER = {"user_id": 7, "username": "tester"}
E = [f"104437200000001{i:02d}" for i in range(20)]
TODAY = date.today()
us = C.us_date


def test_small_rules():
    assert C.add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert C.add_months(date(2026, 12, 1), 12) == date(2027, 12, 1)
    assert C.contract_kind("now") == "New" and C.contract_kind("Blend & Extend") == "B&E"
    with pytest.raises(C.EnrollmentError):
        C.contract_kind("whatever")
    assert C.to_date("02/30/2026") is None and C.to_date("2026-02-03") == date(2026, 2, 3)


def test_default_rate_is_set_per_company(monkeypatch):
    monkeypatch.delenv("DEFAULT_CONTRACT_RATE", raising=False)
    monkeypatch.delenv("DEFAULT_CONTRACT_YEARS", raising=False)
    assert str(C.default_contract_rate()) == "0.1300" and C.default_contract_years() == 30
    monkeypatch.setenv("DEFAULT_CONTRACT_RATE", "0.1575")
    assert str(C.default_contract_rate()) == "0.1575"


class Env:
    def __init__(self, loop, db):
        self.loop, self.db = loop, db

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def q(self, sql, **p):
        async def go():
            r = [dict(m) for m in (await self.db.execute(text(sql), p)).mappings().all()]
            await self.db.commit()
            return r
        return self.run(go())

    def x(self, sql, **p):
        async def go():
            r = await self.db.execute(text(sql), p)
            await self.db.commit()
            return r.lastrowid
        return self.run(go())

    def conf(self, esi, kind="New", start=None, **kw):
        v = {"esiid": esi, "customer_name": "Cust", "broker_code": "B1", "start_date": us(start or TODAY),
             "term": "12", "contract_rate": "9.99", "type_of_contract": kind, "asap": 1,
             "enroll_check": 0, **kw}
        return self.x(f"INSERT INTO confirmation_log ({', '.join(v)}) VALUES ({', '.join(':'+k for k in v)})", **v)

    def contract(self, esi, start, end, **kw):
        v = {"premise_id": esi, "status": "active", "contract_rate": "0.08", "account_type": "standalone",
             "contract_start_date": start, "contract_end_date": us(end) if end else None, "broker_code": "B1", **kw}
        return self.x(f"INSERT INTO contract_renewal ({', '.join(v)}) VALUES ({', '.join(':'+k for k in v)})", **v)

    def ercot(self, *sids):
        return self.run(R.generate_masterroll(R.GenerateRequest(record_sids=list(sids)), self.db, USER))

    def internal(self, *sids):
        return self.run(R.create_internal_batch(R.InternalBatchRequest(record_sids=list(sids)), self.db, USER))

    def activate(self, cid):
        return self.run(R.activate_customer(cid, self.db, USER))

    def homes(self, esi):
        return self.q("SELECT * FROM enrollment_masterroll WHERE esi_id=:e ORDER BY id", e=esi)

    def contracts(self, esi):
        return self.q("SELECT * FROM contract_renewal WHERE premise_id=:e ORDER BY serial", e=esi)

    def checked(self, sid):
        return self.q("SELECT enroll_check c FROM confirmation_log WHERE sid=:s", s=sid)[0]["c"]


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
            await c.execute(text(f"SELECT home_slot FROM {TMP_DB}.enrollment_masterroll"))
        eng = get_engine_for_db(TMP_DB)
        async with eng.begin() as c:
            for e in E:
                await c.execute(text("INSERT INTO esi_id_master (esi_id, address, city, state, zipcode, county, duns)"
                                     " VALUES (:e, '1 Test St', 'Houston', 'TX', '77001', 'HARRIS', '957877905')"), {"e": e})
        return eng
    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 085, 087, 088, 090, 092 and 093 applied): {e}")
    db = AsyncSession(eng, expire_on_commit=False)
    yield Env(loop, db)

    async def teardown():
        await db.close()
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
        await admin.dispose()
    loop.run_until_complete(teardown())
    loop.close()


def test_new_enrollment_start_to_end(env):
    sid = env.conf(E[0], due_days=20, late_fee_pct=3, bundled=1, meter_fees="4.95")
    res = env.ercot(sid)
    assert res["inserted"] == 1 and res["file"] and not res["skipped"] and res["finished_sids"] == [sid]
    h, = env.homes(E[0])
    assert h["status"] == "pending" and h["premise_county"] == "HARRIS" and h["due_days"] == 20 and h["bundled"] == 1
    d, c = env.contracts(E[0])                       # default saved first
    assert (d["account_type"], d["contract_type"], d["bundled"]) == ("default", "Default", 0)
    assert {d["cust_id"], c["cust_id"]} == {h["customer_id"]} and h["customer_id"].startswith(TODAY.strftime("%y%m%d"))
    assert c["contract_end_date"] == us(C.add_months(TODAY, 12)) and h["contract_end_date"] == C.add_months(TODAY, 12)
    assert float(c["contract_rate"]) == 0.0999 and c["bundled"] == 1 and c["premise_county"] == "HARRIS"
    assert (d["due_days"], float(d["late_fee_pct"])) == (c["due_days"], float(c["late_fee_pct"])) == (20, 3.0)
    assert {d["status"], c["status"]} == {"pending"} and env.checked(sid) == 1

    b = env.run(R.submit_batch(res["batch_no"], env.db, USER))
    assert b["submitted"] == 1 and env.homes(E[0])[0]["status"] == "submitted"
    env.activate(h["customer_id"])
    assert env.homes(E[0])[0]["status"] == "active" and {x["status"] for x in env.contracts(E[0])} == {"active"}
    for again in (R.activate_customer, R.cancel_customer):
        with pytest.raises(HTTPException) as e:
            env.run(again(h["customer_id"], env.db, USER))
        assert e.value.status_code == 409
    assert [x["event"] for x in env.q("SELECT event FROM enrollment_history ORDER BY id")] == ["enrolled", "submitted", "activated"]
    # a second customer on the same meter is refused, and nothing is left behind
    sid2 = env.conf(E[0])
    with pytest.raises(HTTPException) as e:
        env.ercot(sid2)
    assert e.value.status_code == 409 and "Active contract exists" in e.value.detail["skipped"][0]["reason"]
    assert len(env.homes(E[0])) == 1 and len(env.q("SELECT id FROM enrollment_batches")) == 1 and env.checked(sid2) == 0


def test_bad_details_are_skipped_and_the_rest_enrolled(env):
    good = env.conf(f"{E[1]}\n{E[2]}, {E[3]}", tax_exempt="residential")
    bad = [env.conf(E[4], term=""), env.conf(E[5], contract_rate="abc"), env.conf(E[6], type_of_contract="Renewal"),
           env.conf(E[7], start_date="now")]
    part = env.conf(f"{E[8]},{E[1]}")
    res = env.ercot(good, *bad, part)
    assert res["inserted"] == 4 and len(res["skipped"]) == 5 and env.checked(good) == 1
    assert not any(env.checked(b) for b in bad + [part])     # half-done stays in the list
    assert len({env.homes(e)[0]["customer_id"] for e in (E[1], E[2], E[3], E[8])}) == 4
    assert not any(env.homes(e) or env.contracts(e) for e in E[4:8])


def test_cancel_frees_the_meter(env):
    env.ercot(env.conf(E[0]))
    cid = env.homes(E[0])[0]["customer_id"]
    env.run(R.cancel_customer(cid, env.db, USER))
    assert env.homes(E[0])[0]["status"] == "cancelled" and {c["status"] for c in env.contracts(E[0])} == {"cancelled"}
    env.ercot(env.conf(E[0]))
    a, b = env.homes(E[0])
    assert b["status"] == "pending" and a["customer_id"] != b["customer_id"]


def test_renewal_keeps_home_and_adds_missing_one(env):
    end = TODAY + timedelta(days=40)
    env.contract(E[0], TODAY - timedelta(days=300), end, city_tax_exempt=1, due_days=25)
    sid = env.conf(E[0], "Renewal")
    res = env.internal(sid)
    assert res["inserted"] == 1, res
    h, = env.homes(E[0])
    assert h["status"] == "active"
    cs = env.contracts(E[0])
    assert {c["cust_id"] for c in cs} == {h["customer_id"]}
    assert sum(c["account_type"] == "default" for c in cs) == 1
    new = cs[-1]
    assert new["contract_start_date"] == end and new["status"] == "active" and str(new["city_tax_exempt"]) == "1"
    # a second renewal starts where the first ends, same home
    env.internal(env.conf(E[0], "Renewal"))
    assert len(env.homes(E[0])) == 1 and env.contracts(E[0])[-1]["contract_start_date"] == C.add_months(end, 12)
    batch = env.run(R.get_batch_customers(res["batch_no"], env.db, USER))
    assert [(c["esi_id"], c["is_home"]) for c in batch["customers"]] == [(E[0], 0)]
    # re-running the same confirmation does nothing
    r = env.internal(sid)
    assert r["inserted"] == 0 and r["batch_no"] is None and "Already enrolled" in r["skipped"][0]["reason"]


def test_be_ends_the_old_contract(env):
    old = env.contract(E[0], TODAY - timedelta(days=300), TODAY + timedelta(days=65), cust_id="OLD1")
    env.internal(env.conf(E[0], "B&E", TODAY + timedelta(days=5)))
    cs = {c["serial"]: c for c in env.contracts(E[0])}
    assert cs[old]["contract_end_date"] == us(TODAY + timedelta(days=5)) and cs[old]["status"] == "active"
    assert env.homes(E[0])[0]["customer_id"] == "OLD1"
    # a contract already signed for the same days blocks it
    env.contract(E[1], TODAY - timedelta(days=300), TODAY + timedelta(days=65))
    env.contract(E[1], TODAY + timedelta(days=65), TODAY + timedelta(days=430))
    r = env.internal(env.conf(E[1], "B&E"))
    assert r["inserted"] == 0 and "same days" in r["skipped"][0]["reason"] and not env.homes(E[1])
    assert "no active contract" in env.internal(env.conf(E[2], "Renewal"))["skipped"][0]["reason"].lower()


def test_assignment_replaces_the_customer(env):
    env.contract(E[0], TODAY - timedelta(days=300), TODAY + timedelta(days=65))
    env.contract(E[0], TODAY + timedelta(days=65), TODAY + timedelta(days=430))
    r = env.internal(env.conf(E[0], "Assignment"))
    assert r["inserted"] == 1 and not r["notes"], r
    homes = {h["status"]: h["customer_id"] for h in env.homes(E[0])}
    assert set(homes) == {"active", "going_final"}
    mine = [c for c in env.contracts(E[0]) if c["cust_id"] == homes["active"]]
    theirs = [c for c in env.contracts(E[0]) if c["cust_id"] == homes["going_final"]]
    assert len(mine) == 2 and {c["status"] for c in mine} == {"active"}
    assert sorted(c["status"] for c in theirs) == ["active", "active", "cancelled"]
    assert all(c["contract_end_date"] == us(TODAY) for c in theirs if c["status"] == "active")
    # a second one while the first customer is still going final waits
    r = env.internal(env.conf(E[0], "Assignment"))
    assert r["inserted"] == 1 and "going final" in r["notes"][0]["reason"]
    assert sorted(h["status"] for h in env.homes(E[0])) == ["active", "going_final", "pending"]
    # future one waits; one with a move-in goes to ERCOT
    env.contract(E[1], TODAY - timedelta(days=300), TODAY + timedelta(days=65))
    r = env.internal(env.conf(E[1], "Assignment", TODAY + timedelta(days=9)), env.conf(E[2], "Assignment", mvi=1))
    assert r["inserted"] == 1 and "goes to ERCOT" in r["skipped"][0]["reason"]
    assert env.homes(E[1])[0]["status"] == "pending"


def test_customer_ids_continue_and_database_blocks_second_home(env):
    env.contract(E[0], TODAY, None, cust_id=TODAY.strftime("%y%m%d") + "0041")
    ids = env.run(C.next_customer_ids(env.db, 2))
    assert [i[6:] for i in ids] == ["0042", "0043"]
    env.run(env.db.commit())
    env.x("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES ('T', :e, 'A', 'active')", e=E[1])
    with pytest.raises(Exception, match="uq_esi_home_slot"):
        env.x("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) VALUES ('T', :e, 'B', 'active')", e=E[1])
    env.run(env.db.rollback())


def test_consolidated_addition(env):
    env.contract(E[5], TODAY, TODAY + timedelta(days=365), cust_id="M1", cust_type="Master", due_days=30)
    env.ercot(env.conf(E[0], "Addition", billing_choice="consolidated", linked_cust_id="M1"))
    for c in env.contracts(E[0]):
        assert (c["cust_type"], c["master_customer_id"], c["bill_to_id"], c["due_days"]) == ("Sub", "M1", "M1", 30)


def test_load_existing_customers(env):
    from controllers import enrollment_load as L
    past, soon = TODAY - timedelta(days=300), TODAY + timedelta(days=65)
    env.contract(E[0], past, soon)                                         # plain
    env.contract(E[1], past, TODAY - timedelta(days=5), cust_id="KEEP1")   # ended, keeps its ID
    env.contract(E[2], past, soon); env.contract(E[2], past, soon)         # same days twice
    env.contract(E[3], past, soon, cust_id="A"); env.contract(E[3], soon, None, cust_id="B")
    env.contract(E[4], past, soon); env.contract(E[4], soon, None)         # one after the other
    env.ercot(env.conf(E[9]))                                              # pending: not touched
    rep = L.report(env.run(L.plan(env.db)))
    assert (rep["to_create"], rep["new_customer_ids"], rep["kept_customer_ids"], rep["blocked"]) == (3, 2, 1, 2)
    assert rep["warnings"]["ended"] == 1 and rep["warnings"]["no_county"] == 0
    assert not env.homes(E[0])                                             # the check saved nothing
    with pytest.raises(HTTPException) as e:
        env.run(R.load_existing_customers(R.ExistingLoadRequest(expected=99), env.db, USER))
    assert e.value.status_code == 409 and not env.homes(E[0])
    r = env.run(R.load_existing_customers(R.ExistingLoadRequest(expected=3), env.db, USER))
    assert r["created"] == 3 and r["default_contracts"] == 3
    assert env.homes(E[1])[0]["customer_id"] == "KEEP1"
    for e_ in (E[0], E[1], E[4]):
        h, = env.homes(e_)
        cs = env.contracts(e_)
        assert {c["cust_id"] for c in cs} == {h["customer_id"]} and h["status"] == "active"
        assert {c["premise_county"] for c in cs} == {"HARRIS"}
        d, = [c for c in cs if c["account_type"] == "default"]
        assert d["contract_start_date"] == past
    assert not env.homes(E[2]) and not env.homes(E[3])
    assert L.report(env.run(L.plan(env.db)))["to_create"] == 0


def _flags(row, home=False):
    names = ["mta_cda_tax_exempt" if home and f == "mtacda_tax_exempt" else f for f in C.TAX_FLAGS]
    return [int(row[n] or 0) for n in names]        # city county state mta spdt spdt2 grt puc


def test_tax_exemptions(env):
    import base64
    import io
    import openpyxl
    env.x("INSERT INTO tax_jurisdiction_rates (city_name, county_name, city_tax_rate, county_tax_rate, state_tax_rate,"
          " transit_tax_rate, effective_from) VALUES ('HOUSTON', 'Harris', 0.01, 0, 0.0625, 0.01, '2020-01-01')")
    home, cert = [100] * 6 + [0, 0], [100, 0, 100, 100, 0, 0, 0, 0]
    sids = [env.conf(E[0], tax_exempt="residential"), env.conf(E[1], tax_exempt="Certificate"),
            env.conf(E[2], tax_exempt="none"), env.conf(E[3])]
    env.x("UPDATE esi_id_master SET city = 'Nowhere' WHERE esi_id = :e", e=E[4])
    res = env.ercot(*sids, env.conf(E[4], tax_exempt="certificate"), env.conf(E[5], tax_exempt="maybe"))
    for e, want in ((E[0], home), (E[1], cert), (E[2], [0] * 8), (E[3], [0] * 8), (E[4], [0] * 8)):
        assert _flags(env.homes(e)[0], home=True) == want
        assert [_flags(c) for c in env.contracts(e)] == [want, want]          # default too
    assert [s["esi_id"] for s in res["skipped"]] == [E[5]] and "maybe" in res["skipped"][0]["reason"]
    assert sum("not known" in n["reason"] for n in res["notes"]) == 1
    # the sheet: city, county, state, GRT, PUC, MTA, SPDT, SPDT2
    ws = openpyxl.load_workbook(io.BytesIO(base64.b64decode(res["file"]))).active
    heads = [c.value for c in ws[2]]
    rows = {str(r[heads.index("Premise_ID")]): r for r in ws.iter_rows(min_row=3, values_only=True)}
    at = heads.index("tax_exempt1")
    assert list(rows[E[0]][at:at + 8]) == [100, 100, 100, 0, 0, 100, 100, 100]
    assert list(rows[E[1]][at:at + 8]) == [100, 0, 100, 0, 0, 100, 0, 0]
    assert rows[E[0]][heads.index("Cust_Type")] == "StandAlone"


def test_renewal_tax(env):
    past, end = TODAY - timedelta(days=300), TODAY + timedelta(days=40)
    env.contract(E[0], past, end, city_tax_exempt=100)
    res = env.internal(env.conf(E[0], "Renewal", tax_exempt="none"))          # kept, with a note
    assert _flags(env.contracts(E[0])[-1])[0] == 100 and any("on record" in n["reason"] for n in res["notes"])
    env.contract(E[1], past, end)
    env.internal(env.conf(E[1], "Renewal", tax_exempt="residential"))         # newly set
    assert _flags(env.contracts(E[1])[-1]) == [100] * 6 + [0, 0]


def _massroll(*rows):
    import io
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.append(["enrolment_queue"])
    wb.active.append(["Batch_No", "Premise_ID", "Cust_Type", "Master_Id", "billto_cust_id"])
    for r in rows:
        wb.active.append(["B1", *r])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def test_masters_from_the_sheet(env):
    from controllers import enrollment_masters as M
    from starlette.datastructures import UploadFile
    import io
    env.ercot(env.conf(E[0], due_days=30), *[env.conf(e) for e in E[1:9]])
    ids = {e: env.homes(e)[0]["customer_id"] for e in E[:9]}
    data = _massroll(
        (E[0], "Master", None, None), (E[1], "sub", ids[E[0]], None), (E[2], "Sub", None, ids[E[0]]),
        (E[3], "StandAlone", None, None), (E[4], None, None, None),
        (E[5], "Sub", ids[E[5]], None), (E[6], "Sub", ids[E[3]], None), (E[7], "Sub", ids[E[1]], None),
        (E[8], "Sub", ids[E[0]], ids[E[1]]), (E[9], "Sub", ids[E[0]], None), (E[10], "Boss", None, None),
        (E[11], "Sub", None, None), (int(E[1]), "Sub", ids[E[0]], None), (E[4], None, ids[E[0]], None))
    up = lambda: UploadFile(io.BytesIO(data), filename="m.xlsx")   # noqa: E731
    rep = env.run(R.check_masters(up(), env.db, USER))
    assert (rep["masters"], rep["subs"], rep["untouched"], rep["due_days_differ"]) == (1, 2, 2, 2)
    assert rep["problems"] == 9 and not env.homes(E[1])[0]["master_customer_id"]     # the check saved nothing
    with pytest.raises(HTTPException) as e:
        env.run(R.save_masters(up(), 99, env.db, USER))
    assert e.value.status_code == 409
    env.run(R.save_masters(up(), 3, env.db, USER))
    for e_, kind, m in ((E[0], "Master", None), (E[1], "Sub", ids[E[0]]), (E[2], "Sub", ids[E[0]])):
        for x in (*env.homes(e_), *env.contracts(e_)):
            assert (x["cust_type"], x["master_customer_id"], x["bill_to_id"]) == (kind, m, m)
    assert {c["due_days"] for c in env.contracts(E[1])} != {30}                      # never changed
    assert len(env.q("SELECT id FROM enrollment_history WHERE event = 'master_set'")) == 3
    again = env.run(R.check_masters(up(), env.db, USER))
    assert again["to_change"] == 0 and again["already_set"] == 3
    # a master with subs cannot become a sub; an unmarked or failed master is refused
    res = M.report(env.run(M.plan(env.db, _massroll((E[3], "Master", None, None), (E[0], "Sub", ids[E[3]], None)))))
    assert (res["masters"], res["subs"], res["problems"]) == (1, 0, 1)
    with pytest.raises(HTTPException) as e:
        env.run(R.check_masters(UploadFile(io.BytesIO(b"x"), filename="x"), env.db, USER))
    assert e.value.status_code == 400
