"""Cancel / rebill (billing engine step 2).

Pure test for the purpose code, plus one flow through the real 867/810
ingest in a throwaway database whose tables are copied (structure only)
from the local dev database -- so migrations 077, 078 and 079 must be applied
there. No customer data is read or copied.
"""
import asyncio
from datetime import date
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from controllers import account_ledger as L
from controllers import billing_engine as BE
from controllers import cancel_rebill as CR

TMP_DB = "rebill_test_tmp"
ESI = "10443720000000001"
DUNS = "1039940674000"
TABLES = ["edi_files", "edi_867_usage", "edi_810_line_items", "billing_periods",
          "billing_period_charges", "invoices", "account_ledger", "contract_renewal",
          "tdsp_charge_mappings", "contract_addon_charges", "addon_charge_types",
          "addon_charge_type_rates", "payments", "cancel_rebill_queue", "user_log"]


def test_purpose_codes():
    assert CR.classify_purpose("ORIGINAL") == "original"
    assert CR.classify_purpose("ORIGINAL_FINAL") == "original"
    assert CR.classify_purpose("") == "original"
    assert CR.classify_purpose(None) == "original"
    assert CR.classify_purpose("CANCEL") == "cancel"
    assert CR.classify_purpose("cancel_final") == "cancel"
    assert CR.classify_purpose("REPLACE") == "replace"
    assert CR.classify_purpose("SOMETHING") == "unknown"
    assert CR.classify_purpose("Rebill") == "replace"
    # Original_Tracking_Number filled = cancel/rebill, whatever the purpose says
    assert CR.classify_purpose("ORIGINAL", "T1") == "replace"
    assert CR.classify_purpose("ORIGINAL_FINAL", "T1") == "replace"
    assert CR.classify_purpose("", "T1") == "replace"
    assert CR.classify_purpose("CANCEL", "T1") == "cancel"
    assert CR.classify_purpose("ORIGINAL", "  ") == "original"
    assert CR.classify_purpose("SOMETHING", "T1") == "unknown"


# ── file builders (field positions as in billing_engine._P867 / _P810) ────────

def _row(n: int, fields: dict) -> str:
    parts = [""] * n
    for i, v in fields.items():
        parts[i] = v
    return "~".join(parts)


def f867(ic: str, recs: list) -> str:
    """recs: (purpose, tracking, orig_tracking, start, end, kwh)"""
    lines = [f"H~{ic}~867_03~1/1/2026"]
    for purpose, trk, orig, s, e, kwh in recs:
        lines.append(_row(62, {0: "D", 1: "867", 2: "867_03", 3: purpose, 5: trk,
                               10: DUNS, 11: "ONCOR", 14: ESI, 15: orig or "",
                               21: "SU", 23: "QD", 25: str(kwh), 26: "M1",
                               34: "KHMON", 50: s, 52: e}))
    return "\n".join(lines + ["T~1"])


def f810(ic: str, recs: list) -> str:
    """recs: (purpose, tracking, orig_tracking, start, end, code, amount)"""
    lines = [f"H~{ic}~810_02~1/1/2026"]
    for i, (purpose, trk, orig, s, e, code, amt) in enumerate(recs, 1):
        lines.append(_row(43, {0: "D", 1: "810", 2: "810_02", 3: purpose, 4: "MONTH",
                               5: trk, 10: DUNS, 11: "ONCOR", 14: ESI, 15: orig or "",
                               16: "UTILINV1", 19: str(i), 23: s, 24: e, 31: code,
                               33: str(amt), 42: str(amt)}))
    return "\n".join(lines + ["T~1"])


@pytest.fixture(scope="module")
def db_session():
    from utils.database import get_engine_for_db, _DEFAULT_DB
    from sqlalchemy.ext.asyncio import AsyncSession

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
            for t in TABLES:   # structure only, no rows
                await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
        eng = get_engine_for_db(TMP_DB)
        async with eng.begin() as c:
            await c.execute(text(
                "INSERT INTO contract_renewal (premise_id, cust_id, status, contract_rate, "
                "contract_start_date, contract_end_date) "
                f"VALUES ('{ESI}', 'C100', 'active', '0.08', '2025-01-01', '12/31/2027')"))
            await c.execute(text(
                "INSERT INTO tdsp_charge_mappings (charge_code, billing_category, is_taxable) "
                "VALUES ('BAS001', 'customer_charge', 1), ('DIS001', 'distribution', 1)"))
        return eng

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 077-079 applied): {e}")
    session = AsyncSession(eng, expire_on_commit=False)
    yield loop, session

    async def teardown():
        await session.close()
        await eng.dispose()
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
        await admin.dispose()
    loop.run_until_complete(teardown())
    loop.close()


def test_cancel_rebill_bucket(db_session):
    loop, db = db_session

    async def one(sql, **p):
        return (await db.execute(text(sql), p)).mappings().fetchone()

    async def charges(bp):
        r = await one("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM billing_period_charges "
                      "WHERE billing_period_id=:b AND edi_810_line_item_id IS NOT NULL", b=bp)
        return r["n"], r["s"]

    async def flags(bp):
        return (await one("SELECT flags FROM billing_periods WHERE id=:b", b=bp))["flags"] or ""

    async def flow():
        P = ("1/1/2026", "2/1/2026")
        # 1. normal bill: usage + charges, draft invoice
        r = await BE.ingest_867(f867("I1", [("ORIGINAL", "U1", None, *P, 1000)]), "a", "t", db)
        bp1 = r["results"][0]["billing_period_id"]
        assert r["results"][0]["status"] == "matched"
        await BE.ingest_810(f810("C1", [("ORIGINAL", "B1", None, *P, "BAS001", "9.25"),
                                        ("ORIGINAL", "B1", None, *P, "DIS001", "20.00")]),
                            "b", "t", db)
        assert await charges(bp1) == (2, D("29.25"))
        await db.execute(text(
            "INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, "
            "invoice_date, total_amount, status) VALUES ('INV1', :b, :e, 'C100', '2026-02-05', "
            "109.25, 'draft')"), {"b": bp1, "e": ESI})
        await db.commit()

        # 2. an ORIGINAL sent again for the same dates: skipped
        r = await BE.ingest_867(f867("I2", [("ORIGINAL", "U9", None, *P, 1000)]), "a", "t", db)
        assert r["results"][0]["status"] == "skipped_duplicate"

        # 2b. purpose says ORIGINAL but Original_Tracking_Number is filled:
        #     a rebill, so it goes to the bucket (not skipped as a duplicate)
        r = await BE.ingest_867(f867("I2b", [("ORIGINAL", "U8", "U1", *P, 1050)]), "a", "t", db)
        res = r["results"][0]
        assert res["status"] == "cancel_rebill_bucket" and res["kind"] == "replace"
        assert res["target_billing_period_id"] == bp1
        await CR.decide(db, res["queue_id"], "dismiss", "t", "test: superseded by U2 below")
        await db.commit()
        r = await BE.ingest_810(f810("C1b", [("ORIGINAL", "B1b", "B1", *P, "BAS001", "9.50")]),
                                "b", "t", db)
        item = r["cancel_rebill"][0]
        assert item["target_lines"] == 2
        await CR.decide(db, item["queue_id"], "dismiss", "t", "test only")
        await db.commit()
        assert await charges(bp1) == (2, D("29.25"))

        # 3. usage replace arrives early (bill still draft): bucket only
        r = await BE.ingest_867(f867("I3", [("REPLACE", "U2", "U1", *P, 1100)]), "a", "t", db)
        res = r["results"][0]
        assert res["status"] == "cancel_rebill_bucket" and res["target_billing_period_id"] == bp1
        q1 = res["queue_id"]
        bp = await one("SELECT status FROM billing_periods WHERE id=:b", b=bp1)
        assert bp["status"] != "cancelled" and CR.FLAG in await flags(bp1)
        assert (await one("SELECT COUNT(*) n FROM invoices WHERE invoice_number='INV1'"))["n"] == 1
        q = await one("SELECT * FROM cancel_rebill_queue WHERE id=:q", q=q1)
        assert q["kwh_before"] == D("1000") and q["kwh_after"] == D("1100")

        # 4. decide: bill with corrected usage
        out = await CR.decide(db, q1, "rebill", "t")
        await db.commit()
        bp2 = out["new_billing_period_id"]
        assert out["draft_invoice_deleted"] == "INV1"
        assert (await one("SELECT status FROM billing_periods WHERE id=:b", b=bp1))["status"] == "cancelled"
        assert (await one("SELECT replaces_billing_period_id r FROM billing_periods WHERE id=:b",
                          b=bp2))["r"] == bp1
        assert await charges(bp2) == (2, D("29.25"))   # good charge lines carried over
        assert (await one("SELECT status FROM edi_867_usage WHERE document_tracking_number='U1'"))["status"] == "cancelled"

        # 5. charges replace: bucket; bp2 untouched until decided
        r = await BE.ingest_810(f810("C2", [("REPLACE", "B2", "B1", *P, "BAS001", "9.25"),
                                            ("REPLACE", "B2", "B1", *P, "DIS001", "25.00")]),
                                "b", "t", db)
        item = r["cancel_rebill"][0]
        assert item["target_billing_period_id"] == bp2 and item["target_lines"] == 2
        assert await charges(bp2) == (2, D("29.25"))
        q2 = item["queue_id"]
        assert (await one("SELECT document_amount a, old_charge_amount o FROM cancel_rebill_queue "
                          "WHERE id=:q", q=q2)) == {"a": D("34.25"), "o": D("29.25")}
        row = [x for x in await CR.list_queue(db) if x["id"] == q2][0]
        assert row["adjustment_amount"] == D("5.00")

        # 6. decide: rebill -> old lines cancelled, new lines billed
        await CR.decide(db, q2, "rebill", "t")
        await db.commit()
        assert await charges(bp2) == (2, D("34.25"))
        assert (await one("SELECT COUNT(*) n FROM edi_810_line_items WHERE document_tracking_number='B1' "
                          "AND status='cancelled'"))["n"] == 2

        # 7. bill bp2 and post it
        await db.execute(text(
            "INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, "
            "invoice_date, total_amount, status) VALUES ('INV2', :b, :e, 'C100', '2026-02-06', "
            "122.00, 'draft')"), {"b": bp2, "e": ESI})
        inv2 = (await one("SELECT id FROM invoices WHERE invoice_number='INV2'"))["id"]
        await L.post_invoice_to_ledger(db, inv2, "t")
        await db.execute(text("UPDATE invoices SET status='posted' WHERE id=:i"), {"i": inv2})
        await db.commit()

        # 8. usage cancel arrives late (bill posted): bucket; rebill refused,
        #    mass rebill skips it (and an id that doesn't exist)
        r = await BE.ingest_867(f867("I4", [("CANCEL", "U3", "U2", *P, 0)]), "a", "t", db)
        q3 = r["results"][0]["queue_id"]
        many = await CR.decide_many(db, [q3, 999999], "rebill", "t")
        await db.commit()
        assert many["succeeded"] == 0 and many["skipped"] == 2
        assert "posted" in many["results"][0]["reason"]
        assert (await one("SELECT status FROM billing_periods WHERE id=:b", b=bp2))["status"] != "cancelled"
        assert (await one("SELECT status FROM cancel_rebill_queue WHERE id=:q", q=q3))["status"] == "open"

        # 9. keep the bill, send to adjustments
        await CR.decide(db, q3, "to_adjustment", "t", "apply as adjustment")
        await db.commit()
        assert (await one("SELECT status FROM invoices WHERE id=:i", i=inv2))["status"] == "posted"
        assert CR.FLAG not in await flags(bp2)
        assert (await one("SELECT COUNT(*) n FROM account_ledger WHERE entry_type='rebill'"))["n"] == 0

        # 10. purpose not recognised: can't rebill; dismiss needs a note
        Q = ("3/1/2026", "4/1/2026")
        r = await BE.ingest_867(f867("I5", [("WEIRD", "U5", None, *Q, 10)]), "a", "t", db)
        q4 = r["results"][0]["queue_id"]
        with pytest.raises(CR.RebillError):
            await CR.decide(db, q4, "rebill", "t")
        with pytest.raises(CR.RebillError):
            await CR.decide(db, q4, "dismiss", "t")
        await CR.decide(db, q4, "dismiss", "t", "test file")
        await db.commit()
        with pytest.raises(CR.RebillError):
            await CR.decide(db, q4, "dismiss", "t", "again")
        await db.rollback()

        # 11. the bucket lists
        assert await CR.list_queue(db) == []
        assert len(await CR.list_queue(db, None)) == 6

        # 12. REP revert is refused for a posted bill (ledger row would be orphaned)
        from fastapi import HTTPException
        from routers.admin_billing import _revert_one
        with pytest.raises(HTTPException) as e:
            await _revert_one(db, {"id": 1, "email": "t"}, bp2)
        assert e.value.status_code == 409
        await db.rollback()

    loop.run_until_complete(flow())


def test_unpost_then_revert_then_bill_again(db_session):
    """Admin unpost of a posted / sent bill: the charge leaves the ledger as if
    never posted, what it picked up waits for the next bill, it is logged;
    then a single revert, and the EDI bills again."""
    loop, db = db_session
    from fastapi import HTTPException
    from routers.admin_billing import _revert_one, bulk_revert_billing_periods, unpost_invoice
    ADMIN = {"user_id": 1, "username": "admin-t"}
    WHY = {"reason": "usage was billed on the wrong rate"}
    today = date.today()

    async def one(sql, **p):
        return (await db.execute(text(sql), p)).mappings().fetchone()

    async def make_bill(bp, number):
        await db.execute(text(
            "INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, "
            "invoice_date, total_amount, status) VALUES (:n, :b, :e, 'C100', :d, 50.00, 'draft')"),
            {"n": number, "b": bp, "e": ESI, "d": today})
        return (await one("SELECT id FROM invoices WHERE invoice_number=:n", n=number))["id"]

    async def post(inv):
        await L.post_invoice_to_ledger(db, inv, "t")
        await db.execute(text("UPDATE invoices SET status='posted' WHERE id=:i"), {"i": inv})
        await db.commit()

    async def flow():
        P = ("5/1/2026", "6/1/2026")
        r = await BE.ingest_867(f867("I30", [("ORIGINAL", "U30", None, *P, 500)]), "a", "t", db)
        bp3 = r["results"][0]["billing_period_id"]
        await BE.ingest_810(f810("C30", [("ORIGINAL", "B30", None, *P, "BAS001", "5.00")]),
                            "b", "t", db)
        adj = await L.insert_entry(db, esi_id=ESI, account_number="C100", entry_type="adjustment",
                                   amount=D("-10.00"), entry_date=today, posted_date=today,
                                   status="posted", entry_source="manual", entered_by="t")
        inv3 = await make_bill(bp3, "INV3")
        await post(inv3)
        assert (await one("SELECT billed_invoice_id b FROM account_ledger WHERE id=:i",
                          i=adj["id"]))["b"] == inv3

        # a second, later bill on the account, posted and sent
        Q = ("6/1/2026", "7/1/2026")
        r = await BE.ingest_867(f867("I31", [("ORIGINAL", "U31", None, *Q, 600)]), "a", "t", db)
        bp4 = r["results"][0]["billing_period_id"]
        inv4 = await make_bill(bp4, "INV4")
        await post(inv4)
        await db.execute(text("UPDATE invoices SET status='sent' WHERE id=:i"), {"i": inv4})
        await db.commit()

        # earlier bill can't come out while the later one carries its balance
        with pytest.raises(HTTPException) as e:
            await unpost_invoice(inv3, WHY, ADMIN, db)
        assert e.value.status_code == 409 and "INV4" in e.value.detail
        # placeholder reason refused
        with pytest.raises(HTTPException) as e:
            await unpost_invoice(inv4, {"reason": "unpost"}, ADMIN, db)
        assert e.value.status_code == 422

        # unpost the sent bill, then the posted one
        out = await unpost_invoice(inv4, WHY, ADMIN, db)
        assert out["prior_status"] == "sent" and out["removed_entry"]["amount"] == "50.00"
        out = await unpost_invoice(inv3, WHY, ADMIN, db)
        assert out["prior_status"] == "posted" and adj["id"] in out["released_entry_ids"]
        assert (await one("SELECT COUNT(*) n FROM account_ledger WHERE invoice_id IN (:a,:b)",
                          a=inv3, b=inv4))["n"] == 0
        assert (await one("SELECT billed_invoice_id b FROM account_ledger WHERE id=:i",
                          i=adj["id"]))["b"] is None
        assert (await one("SELECT status FROM invoices WHERE id=:i", i=inv3))["status"] == "draft"
        log = await one("SELECT COUNT(*) n, MAX(action) a FROM user_log WHERE flag='invoice_unpost' "
                        "AND action LIKE '%INV3%'")
        assert log["n"] == 1 and "ledger_entry_removed=" in log["a"] and "wrong rate" in log["a"]

        # bulk revert skips an unposted bill; single revert does it
        res = await bulk_revert_billing_periods({"billing_period_ids": [bp3]}, ADMIN, db)
        assert res["succeeded"] == 0 and "on its own" in res["results"][0]["reason"]
        await _revert_one(db, ADMIN, bp3)
        await db.commit()
        assert (await one("SELECT COUNT(*) n FROM invoices WHERE id=:i", i=inv3))["n"] == 0
        assert "unposted" not in ((await one("SELECT flags f FROM billing_periods WHERE id=:b",
                                             b=bp3))["f"] or "")

        # bill again from the same EDI: picks up the adjustment again
        inv5 = await make_bill(bp3, "INV5")
        await post(inv5)
        assert (await one("SELECT billed_invoice_id b FROM account_ledger WHERE id=:i",
                          i=adj["id"]))["b"] == inv5
        assert (await one("SELECT adjustments_total a FROM invoices WHERE id=:i",
                          i=inv5))["a"] == D("-10.00")

        # paid is never unposted
        await db.execute(text("UPDATE invoices SET status='paid' WHERE id=:i"), {"i": inv5})
        await db.commit()
        with pytest.raises(HTTPException) as e:
            await unpost_invoice(inv5, WHY, ADMIN, db)
        assert e.value.status_code == 409

    loop.run_until_complete(flow())


def test_auto_replace_full_set_before_billing(db_session):
    """No bill yet + cancel and rebill for both 867 and 810 all in -> replaced
    automatically. Anything less, or a bill on the period, stays in the bucket."""
    loop, db = db_session

    async def one(sql, **p):
        return (await db.execute(text(sql), p)).mappings().fetchone()

    async def charges(bp):
        r = await one("SELECT COUNT(*) n, COALESCE(SUM(amount),0) s FROM billing_period_charges "
                      "WHERE billing_period_id=:b AND edi_810_line_item_id IS NOT NULL", b=bp)
        return r["n"], r["s"]

    async def full_set(tag, P, start_kwh):
        """Original 867 + 810 for the period; returns the period."""
        r = await BE.ingest_867(f867(f"{tag}a", [("ORIGINAL", f"{tag}U0", None, *P, start_kwh)]),
                                "a", "t", db)
        bp = r["results"][0]["billing_period_id"]
        await BE.ingest_810(f810(f"{tag}b", [("ORIGINAL", f"{tag}B0", None, *P, "BAS001", "9.25"),
                                             ("ORIGINAL", f"{tag}B0", None, *P, "DIS001", "20.00")]),
                            "b", "t", db)
        return bp

    async def rest(tag, P, new_kwh, new_dis, until=4):
        """The four cancel/rebill documents one upload at a time; auto results of each."""
        autos = []
        steps = [
            lambda: BE.ingest_867(f867(f"{tag}c", [("CANCEL", f"{tag}U1", f"{tag}U0", *P, 0)]), "a", "t", db),
            lambda: BE.ingest_867(f867(f"{tag}d", [("ORIGINAL", f"{tag}U2", f"{tag}U0", *P, new_kwh)]), "a", "t", db),
            lambda: BE.ingest_810(f810(f"{tag}e", [("CANCEL", f"{tag}B1", f"{tag}B0", *P, "BAS001", "-9.25"),
                                                   ("CANCEL", f"{tag}B1", f"{tag}B0", *P, "DIS001", "-20.00")]), "b", "t", db),
            lambda: BE.ingest_810(f810(f"{tag}f", [("ORIGINAL", f"{tag}B2", f"{tag}B0", *P, "BAS001", "9.25"),
                                                   ("ORIGINAL", f"{tag}B2", f"{tag}B0", *P, "DIS001", new_dis)]), "b", "t", db),
        ]
        for step in steps[:until]:
            autos.append((await step())["auto_replaced"])
        return autos

    async def flow():
        # A. no bill: first three documents wait, the fourth completes the set
        P = ("7/1/2026", "8/1/2026")
        bp = await full_set("A", P, 1000)
        autos = await rest("A", P, 1200, "22.00")
        assert autos[:3] == [[], [], []]
        assert autos[3][0]["replaced"] is True and autos[3][0]["billing_period_id"] == bp
        assert (await one("SELECT status FROM billing_periods WHERE id=:b", b=bp))["status"] == "cancelled"
        new = await one("SELECT id, usage_kwh FROM billing_periods WHERE replaces_billing_period_id=:b", b=bp)
        assert new["usage_kwh"] == D("1200")
        assert await charges(new["id"]) == (2, D("31.25"))
        q = await one("SELECT COUNT(*) n, MIN(decided_by) by_ FROM cancel_rebill_queue "
                      "WHERE target_billing_period_id=:b AND status='rebilled'", b=bp)
        assert q["n"] == 4 and q["by_"] == CR.AUTO_BY

        # B. only part of the set (no 810 rebill yet): waits in the bucket
        P = ("8/1/2026", "9/1/2026")
        bp = await full_set("B", P, 900)
        autos = await rest("B", P, 950, "21.00", until=3)
        assert autos == [[], [], []]
        assert (await one("SELECT status FROM billing_periods WHERE id=:b", b=bp))["status"] != "cancelled"

        # C. full set, but the period already has a bill: stays, shows as billed once posted
        P = ("9/1/2026", "10/1/2026")
        bp = await full_set("C", P, 800)
        await db.execute(text(
            "INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, "
            "invoice_date, total_amount, status) VALUES ('INVC', :b, :e, 'C100', :d, 60, 'draft')"),
            {"b": bp, "e": ESI, "d": date.today()})
        await db.commit()
        autos = await rest("C", P, 850, "23.00")
        assert autos == [[], [], [], []]
        unbilled = [x for x in await CR.list_queue(db, billed=False) if x["target_billing_period_id"] == bp]
        assert len(unbilled) == 4 and {x["bucket"] for x in unbilled} == {"unbilled"}
        await db.execute(text("UPDATE invoices SET status='posted' WHERE invoice_number='INVC'"))
        await db.commit()
        billed = [x for x in await CR.list_queue(db, billed=True) if x["target_billing_period_id"] == bp]
        assert len(billed) == 4 and {x["bucket"] for x in billed} == {"billed"}
        adj = {(x["edi_type"], x["kind"]): x["adjustment_amount"] for x in billed}
        assert adj[("810", "cancel")] == D("-29.25")     # old charges taken off
        assert adj[("810", "replace")] == D("3.00")      # 32.25 new - 29.25 old
        assert adj[("867", "cancel")] is None and adj[("867", "replace")] is None

    loop.run_until_complete(flow())


def test_second_replace_for_same_dates_is_refused_cleanly(db_session):
    """Two replaces for one original: the first rebills, the second is refused
    with a clear reason and changes nothing (no duplicate-key error)."""
    loop, db = db_session

    async def one(sql, **p):
        return (await db.execute(text(sql), p)).mappings().fetchone()

    async def flow():
        P = ("3/1/2027", "4/1/2027")
        r = await BE.ingest_867(f867("D1", [("ORIGINAL", "DU0", None, *P, 1000)]), "a", "t", db)
        assert "billing_period_id" in r["results"][0], r["results"][0]
        q = []
        for ic, trk, kwh in (("D2", "DU1", 1100), ("D3", "DU2", 1200)):
            r = await BE.ingest_867(f867(ic, [("REPLACE", trk, "DU0", *P, kwh)]), "a", "t", db)
            q.append(r["results"][0]["queue_id"])
        await db.commit()

        out = await CR.decide(db, q[0], "rebill", "t")
        await db.commit()
        assert out["new_billing_period_id"]

        counts = "SELECT (SELECT COUNT(*) FROM billing_periods WHERE esi_id=:e AND status<>'cancelled') bp, " \
                 "(SELECT COUNT(*) FROM edi_867_usage WHERE esi_id=:e AND status IN " \
                 "('unmatched','matched','no_contract')) u"
        before = dict(await one(counts, e=ESI))
        res = await CR.decide_many(db, [q[1]], "rebill", "t")
        await db.commit()
        assert res["succeeded"] == 0 and "already have live usage" in res["results"][0]["reason"]
        assert dict(await one(counts, e=ESI)) == before
        assert (await one("SELECT status FROM cancel_rebill_queue WHERE id=:q", q=q[1]))["status"] == "open"
        assert (await one("SELECT status FROM edi_867_usage WHERE document_tracking_number='DU2'"))["status"] == "held"

    loop.run_until_complete(flow())
