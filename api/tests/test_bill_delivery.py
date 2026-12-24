"""Bill delivery: print (ZIP of PDFs), mark mailed, email, by the home's bill mode.

The database test builds a throwaway database (delivery_test_tmp) with the
structure of the tables it touches and drops it afterwards. The bill PDF is
stubbed: this tests delivery, not the bill layout.
"""
import asyncio
import io
import zipfile

import pytest
from sqlalchemy import text

from controllers import bill_delivery as BD
from controllers import bill_pdf

TMP_DB = "delivery_test_tmp"
TABLES = ["enrollment_masterroll", "invoices"]


# ── pure ─────────────────────────────────────────────────────────────────────

def test_normalize_mode():
    assert BD.normalize_mode(None) == "email"
    assert BD.normalize_mode("  ") == "email"
    assert BD.normalize_mode("Email") == "email"
    assert BD.normalize_mode("PRINT") == "print"
    assert BD.normalize_mode("PrintEmail") == "printemail"
    assert BD.normalize_mode("Print & Email") == "printemail"
    assert BD.normalize_mode("email+print") == "printemail"
    with pytest.raises(BD.DeliveryError, match="unknown bill mode 'Fax'"):
        BD.normalize_mode("Fax")


def test_email_target(monkeypatch):
    monkeypatch.delenv("BILL_EMAIL_SEND", raising=False)
    monkeypatch.setenv("BILL_EMAIL_TEST_TO", "test@example.com")
    assert BD.email_target("cust@example.com") == "test@example.com"      # test mode: never the customer
    with pytest.raises(BD.DeliveryError, match="no customer email"):
        BD.email_target("")
    monkeypatch.delenv("BILL_EMAIL_TEST_TO")
    with pytest.raises(BD.DeliveryError, match="BILL_EMAIL_TEST_TO is not set"):
        BD.email_target("cust@example.com")
    monkeypatch.setenv("BILL_EMAIL_SEND", "live")
    assert BD.email_target(" cust@example.com ") == "cust@example.com"


# ── database ─────────────────────────────────────────────────────────────────

@pytest.fixture
def db_session():
    from utils.database import get_engine_for_db, _DEFAULT_DB
    from sqlalchemy.ext.asyncio import AsyncSession

    loop = asyncio.new_event_loop()
    admin = get_engine_for_db(_DEFAULT_DB)

    async def setup():
        async with admin.begin() as c:
            await c.execute(text(f"DROP DATABASE IF EXISTS {TMP_DB}"))
            await c.execute(text(f"CREATE DATABASE {TMP_DB}"))
            for t in TABLES:
                await c.execute(text(f"CREATE TABLE {TMP_DB}.{t} LIKE {_DEFAULT_DB}.{t}"))
        eng = get_engine_for_db(TMP_DB)
        async with eng.begin() as c:
            await c.execute(text("SELECT printed_at, print_batch, mailed_at, emailed_at, emailed_to, "
                                 "delivery_error, bill_mode FROM invoices LIMIT 0"))
        return eng

    try:
        eng = loop.run_until_complete(setup())
    except Exception as e:
        loop.close()
        pytest.skip(f"local database not ready (needs 086 applied): {e}")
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


def test_delivery_flow(db_session, monkeypatch):
    loop, db = db_session
    sent = []

    async def fake_pdf(db_, inv_id):
        return f"C{inv_id}_INV{inv_id}_20261201.pdf", b"%PDF-" + str(inv_id).encode()

    async def fake_data(db_, inv_id):
        return {"contract": {"cust_email": "" if inv_id == 6 else f"c{inv_id}@example.com"}}

    monkeypatch.setattr(bill_pdf, "bill_pdf", fake_pdf)
    monkeypatch.setattr(bill_pdf, "bill_data", fake_data)
    monkeypatch.setattr(bill_pdf, "render_bill", lambda data: b"%PDF-mail")
    monkeypatch.setattr(BD, "send", lambda to, subject, html, purpose, pdf, name: sent.append((to, purpose, name)))
    monkeypatch.delenv("BILL_EMAIL_SEND", raising=False)
    monkeypatch.setenv("BILL_EMAIL_TEST_TO", "test@example.com")

    # bills 1..7: customer IDs C1..C7. C7 has no home. Bill 5 is still a draft.
    modes = {1: "Email", 2: "Print", 3: "PrintEmail", 4: None, 5: "Print", 6: "Email"}

    async def flow():
        # a home table without the bill_mode column (before migration 087): refused, nothing guessed.
        # The throwaway copy has the column once 087 is on the local DB, so take it out here.
        has_col = (await db.execute(text("SELECT COUNT(*) FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() "
                                         "AND TABLE_NAME = 'enrollment_masterroll' AND COLUMN_NAME = 'bill_mode'"))).scalar()
        if has_col:
            await db.execute(text("ALTER TABLE enrollment_masterroll DROP COLUMN bill_mode"))
        await db.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status) "
                              "VALUES ('T', 'E1', 'C1', 'active')"))
        await db.execute(text("INSERT INTO invoices (id, invoice_number, billing_period_id, esi_id, account_number, "
                              "invoice_date, due_date, total_amount, amount_due, status) VALUES "
                              "(1, 'INV1', 1, 'E1', 'C1', '2026-12-01', '2026-12-17', 10, 10, 'posted')"))
        await db.commit()
        with pytest.raises(BD.DeliveryError, match="no bill mode yet"):
            await BD.queue(db)

        await db.execute(text("ALTER TABLE enrollment_masterroll ADD COLUMN bill_mode VARCHAR(50) NULL"))
        await db.execute(text("DELETE FROM enrollment_masterroll"))
        await db.execute(text("DELETE FROM invoices"))
        for i in range(1, 8):
            if i in modes:
                await db.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, bill_mode) "
                                      "VALUES ('T', :e, :c, 'active', :m)"), {"e": f"E{i}", "c": f"C{i}", "m": modes[i]})
            await db.execute(text(
                "INSERT INTO invoices (id, invoice_number, billing_period_id, esi_id, account_number, invoice_date, "
                "due_date, total_amount, amount_due, status) VALUES (:i, :n, :i, :e, :c, '2026-12-01', '2026-12-17', "
                "10, 10, :s)"), {"i": i, "n": f"INV{i}", "e": f"E{i}", "c": f"C{i}", "s": "draft" if i == 5 else "posted"})
        await db.commit()

        q = {i["id"]: i for i in await BD.queue(db)}
        assert 5 not in q                                           # drafts never go out
        assert q[7]["mode_error"] == "no customer home for this bill's customer ID"
        assert {k: q[k]["todo"] for k in (1, 2, 3, 4, 6)} == {
            1: ["email"], 2: ["print", "mail"], 3: ["print", "mail", "email"], 4: ["email"], 6: ["email"]}
        assert sorted(i["id"] for i in await BD.queue(db, "print")) == [2, 3, 7]

        # print: 2 and 3 go in the ZIP; 1 (email only), 5 (draft), 7 (no home) skipped
        name, data, s = await BD.print_batch(db, [1, 2, 3, 5, 7])
        await db.commit()
        assert (s["succeeded"], s["skipped"]) == (2, 3)
        assert name == s["batch"] + ".zip"
        assert sorted(zipfile.ZipFile(io.BytesIO(data)).namelist()) == ["C2_INV2_20261201.pdf", "C3_INV3_20261201.pdf"]
        reasons = {r["id"]: r["reason"] for r in s["results"] if not r["success"]}
        assert reasons[1] == "bill mode is email: no print"
        assert reasons[5] == "bill is 'draft', only posted bills go out"
        _, _, again = await BD.print_batch(db, [2])
        assert again["results"][0]["reason"].startswith("already printed on ")
        _, none, _ = await BD.print_batch(db, [1])
        assert none is None                                         # nothing printable: no ZIP

        # mail: by batch. 2 (print only) is now sent; 3 still needs email
        m = await BD.mark_mailed(db, await BD.batch_ids(db, s["batch"]))
        await db.commit()
        assert [(r["id"], r["sent"]) for r in m["results"]] == [(2, True), (3, False)]
        assert (await BD.mark_mailed(db, [1]))["results"][0]["reason"] == "bill mode is email: no mail"

        # email: test mode sends everything to the test address
        e = await BD.email_bills(db, [1, 2, 3, 4, 6])
        assert e["succeeded"] == 3
        assert {r["id"]: r.get("reason") for r in e["results"] if not r["success"]} == {
            2: "bill is 'sent', only posted bills go out", 6: "no customer email on the contract"}
        assert [t for t, _, _ in sent] == ["test@example.com"] * 3
        assert {p for _, p, _ in sent} == {"billing"}

        rows = {r[0]: r[1:] for r in (await db.execute(text(
            "SELECT id, status, bill_mode, emailed_to, delivery_error, sent_at IS NOT NULL FROM invoices"))).all()}
        assert rows[1][:2] == ("sent", "email") and rows[1][2] == "test@example.com"
        assert rows[3][:2] == ("sent", "printemail")
        assert rows[4][:2] == ("sent", "email")                   # blank bill mode = email
        assert rows[6][0] == "posted" and rows[6][3] == "no customer email on the contract"
        assert rows[5][0] == "draft"
        assert all(rows[i][4] for i in (1, 2, 3, 4))

        # a failed send is recorded, not marked emailed
        def boom(*a):
            raise ConnectionError("smtp down")
        monkeypatch.setattr(BD, "send", boom)
        await db.execute(text("UPDATE enrollment_masterroll SET bill_mode='Email' WHERE customer_id='C7'"))
        await db.execute(text("INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, bill_mode) "
                              "VALUES ('T', 'E7', 'C7', 'active', 'Email')"))
        await db.commit()
        f = await BD.email_bills(db, [7])
        assert f["results"][0]["reason"] == "email not sent: ConnectionError"
        st = (await db.execute(text("SELECT status, emailed_at, delivery_error FROM invoices WHERE id=7"))).one()
        assert st == ("posted", None, "email not sent: ConnectionError")

    loop.run_until_complete(flow())
