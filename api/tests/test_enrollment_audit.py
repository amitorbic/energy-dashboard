"""Enrollment audit: lists only what does not match, and keeps its own marks.
Uses the throwaway database of test_enrollment_core."""
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from controllers import enrollment as sheet
from controllers import enrollment_audit as A
from routers import enrollment as AR
from routers import enrollment_engine as R
from schemas.enrollment import AuditReviewRequest, AuditUndoRequest
from tests.test_enrollment_core import E, TODAY, USER, env, us  # noqa: F401
from tests.test_enrollment_lifecycle import ercot

D = timedelta


def look(env, **kw):
    r = env.run(A.mismatches(env.db, **kw))
    env.run(env.db.commit())
    return r


def refs(env):
    return sorted((r["check"], r["what"]) for r in look(env)["rows"])


def enrolled(env, esi, **kw):
    sid = env.conf(esi, **kw)
    env.ercot(sid)
    home = env.homes(esi)[-1]
    contract = [c for c in env.contracts(esi) if c["account_type"] != "default"][-1]
    return sid, home, contract


def serve(env, esi, day):
    home = env.homes(esi)[-1]
    env.run(R.submit_batch(home["batch_no"], env.db, USER))
    assert ercot(env, "complete", esi, day)["status"] == "applied"


def bill(env, home, s, e, rate="0.0999", fee="4.95", status="posted"):
    p = env.x("INSERT INTO billing_periods (esi_id, service_start, service_end, contract_rate, meter_fee, status)"
              " VALUES (:e, :s, :d, :r, :f, 'invoiced')", e=home["esi_id"], s=s, d=e, r=rate, f=fee)
    env.x("INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, status, invoice_date)"
          " VALUES (:n, :p, :e, :c, :st, :d)", n=f"T{p}", p=p, e=home["esi_id"], c=home["customer_id"], st=status, d=e)


FULL = dict(due_days=20, late_fee_pct=3, bundled=1, meter_fees="4.95", commission="0.5", mill="2", paper_bill=1)


def test_a_clean_enrollment_is_not_listed(env):
    enrolled(env, E[0], **FULL)
    assert refs(env) == []
    serve(env, E[0], TODAY)
    assert refs(env) == []
    env.contract(E[1], TODAY - D(330), TODAY + D(20), cust_id="C1")
    env.contract(E[1], TODAY - D(330), TODAY + D(9000), cust_id="C1", account_type="default")
    env.run(R.create_internal_batch(R.InternalBatchRequest(
        record_sids=[env.conf(E[1], "Renewal", TODAY + D(20))]), env.db, USER))
    assert len(env.homes(E[1])) == 1 and refs(env) == []


def test_terms_that_differ(env):
    _, home, c = enrolled(env, E[0], **FULL)
    env.x("UPDATE contract_renewal SET contract_rate='0.0899', broker_code='B2', other_charge='0', due_days=16,"
          " contract_start_date=:s, contract_end_date=:e WHERE serial=:n",
          s=TODAY + D(1), e=us(TODAY + D(90)), n=c["serial"])
    rows = look(env)["rows"]
    terms = {r["what"]: (r["expected"], r["found"]) for r in rows if r["check"] == "terms"}
    assert terms["Rate"] == ("9.99¢", "8.99¢") and terms["Broker"] == ("B1", "B2")
    assert terms["Meter fee"] == ("$4.95", "$0.00") and terms["Due days"] == ("20", "16")
    assert set(terms) == {"Rate", "Broker", "Meter fee", "Due days", "Contract start", "Contract end"}
    assert {r["what"] for r in rows if r["check"] == "home_contract"} == {"Rate", "Contract start"}
    assert all(r["customer_id"] == home["customer_id"] and r["esi_id"] == E[0] for r in rows)


def test_contracts_missing_overlapping_or_of_another_customer(env):
    _, home, c = enrolled(env, E[0])
    serve(env, E[0], TODAY)
    env.x("DELETE FROM contract_renewal WHERE account_type='default'")
    env.contract(E[0], TODAY + D(30), TODAY + D(60), cust_id=home["customer_id"])
    env.contract(E[0], TODAY + D(30), TODAY + D(60), cust_id="OTHER")
    env.contract(E[1], TODAY, TODAY + D(60), cust_id="NOHOME")
    assert refs(env) == [("contract_missing", "Default contract"), ("contract_overlap", "Contracts on the same days"),
                         ("home_contract", "Customer ID")]
    assert look(env)["contracts_without_enrollment"] == 1
    env.x("UPDATE contract_renewal SET status='pending' WHERE serial=:s", s=c["serial"])
    assert ("home_contract", "Status") in refs(env)


def test_confirmed_but_not_enrolled(env):
    old, soon = env.conf(f"{E[0]},{E[1]}", start=TODAY - D(10)), env.conf(E[2], start=TODAY + D(5))
    env.contract(E[1], TODAY - D(5), TODAY + D(60), cust_id="C1", broker_code="B1")
    res = look(env)
    assert [(r["check"], r["esi_id"], r["confirmation_sid"]) for r in res["rows"]] == [
        ("not_enrolled", E[0], old), ("not_enrolled", E[1], old)]
    assert "no active contract" in res["rows"][0]["found"] and "another contract" in res["rows"][1]["found"]
    assert soon


def test_ercot(env):
    for e in E[:4]:
        enrolled(env, e)
    env.run(R.submit_batch(env.homes(E[0])[0]["batch_no"], env.db, USER))
    env.x("UPDATE enrollment_history SET done_at = NOW() - INTERVAL 10 DAY WHERE event='submitted'")
    env.x("UPDATE enrollment_masterroll SET contract_start_date=:d WHERE esi_id=:e", d=TODAY - D(8), e=E[1])
    env.x("UPDATE contract_renewal SET contract_start_date=:d WHERE premise_id=:e", d=TODAY - D(8), e=E[1])
    env.x("UPDATE confirmation_log SET start_date=:d, term='' WHERE esiid=:e", d=us(TODAY - D(8)), e=E[1])
    serve(env, E[2], TODAY - D(1))
    assert ercot(env, "complete", E[9], TODAY)["status"] == "needs_review"
    got = {(r["check"], r["esi_id"]) for r in look(env)["rows"]}
    assert got == {("no_answer", E[0]), ("not_sent", E[1]), ("start_differs", E[2]), ("answer_review", E[9])}


def test_first_bill(env):
    for e in E[:3]:
        enrolled(env, e, meter_fees="4.95", start=TODAY)
        serve(env, e, TODAY)
    s = TODAY - D(60)
    env.x("UPDATE enrollment_masterroll SET service_start=:s, contract_start_date=:s", s=s)
    env.x("UPDATE contract_renewal SET contract_start_date=:s", s=s)
    env.x("UPDATE confirmation_log SET start_date=:s, term=''", s=us(s))
    bill(env, env.homes(E[0])[0], s, s + D(30))
    bill(env, env.homes(E[0])[0], s + D(30), s + D(60), rate="0.2")       # later bills are not this audit's
    bill(env, env.homes(E[1])[0], s, s + D(30), rate="0.2", status="draft")
    bill(env, env.homes(E[2])[0], s + D(2), s + D(30), rate="0.11", fee="0")
    got = [(r["check"], r["esi_id"], r["what"]) for r in look(env)["rows"]]
    assert sorted(got) == [("first_bill", E[2], "Billed meter fee"), ("first_bill", E[2], "Billed rate"),
                           ("first_bill", E[2], "First day billed"), ("no_first_bill", E[1], "First bill")]


def test_reviewed_stays_away_until_the_values_change(env):
    _, _, c = enrolled(env, E[0])
    env.x("UPDATE contract_renewal SET broker_code='B2' WHERE serial=:s", s=c["serial"])
    row, = look(env)["rows"]

    def review(note="Broker moved", fingerprint=row["fingerprint"], ref=row["ref"]):
        return env.run(AR.review_mismatch(AuditReviewRequest(ref=ref, fingerprint=fingerprint, note=note), env.db, USER))
    for bad, code in (({"note": " "}, 409), ({"fingerprint": "x"}, 409), ({"ref": "terms:broker:0"}, 404)):
        with pytest.raises(HTTPException) as e:
            review(**bad)
        assert e.value.status_code == code
    review()
    res = look(env)
    assert res["rows"] == [] and (res["all"], res["reviewed"]) == (0, 1)
    done, = look(env, reviewed=True)["rows"]
    assert done["reviewed"]["note"] == "Broker moved" and done["reviewed"]["done_by"] == "tester"
    env.x("UPDATE contract_renewal SET broker_code='B3' WHERE serial=:s", s=c["serial"])
    assert [r["found"] for r in look(env)["rows"]] == ["B3"]
    env.x("UPDATE contract_renewal SET broker_code='B2' WHERE serial=:s", s=c["serial"])
    env.run(AR.undo_review(AuditUndoRequest(ref=row["ref"]), env.db, USER))
    assert len(look(env)["rows"]) == 1
    assert look(env, check="first_bill")["rows"] == [] and look(env, search="nobody")["total"] == 0


def test_audit_done_does_not_touch_the_engine(env):
    now = str(1900000000)
    a, b = env.conf(E[0], date_modified=now), env.conf(E[1], date_modified=now)

    def waiting():
        r = env.run(R.get_pending(None, None, None, env.db, USER))
        env.run(env.db.commit())
        return {x["sid"] for x in r["records"]}
    assert waiting() == {a, b}
    assert env.run(sheet.get_stats(env.db))["confirmations_unchecked"] == 2
    env.run(AR.dismiss_confirmation(a, env.db, USER))
    env.x("INSERT INTO enrollment (esid) VALUES (:e)", e=E[1])
    env.run(sheet.approve_enrollment(E[1], SimpleNamespace(type="confirmation", sid=b), env.db, "tester"))
    env.run(sheet.approve_enrollment(E[1], SimpleNamespace(type="confirmation", sid=b), env.db, "tester"))  # twice is fine
    assert waiting() == {a, b} and env.checked(a) == env.checked(b) == 0
    assert env.run(sheet.get_stats(env.db))["confirmations_unchecked"] == 0
    env.run(sheet.get_pending_confirmations(None, env.db))
    env.run(sheet.download_pending(env.db))


def test_tax_choice_against_the_contract(env):
    sids = [env.conf(E[0], tax_exempt="residential"), env.conf(E[1], tax_exempt="none"), env.conf(E[2])]
    env.ercot(*sids)
    tax = lambda: [(m["esi_id"], m["expected"]) for m in env.run(A.mismatches(env.db))["rows"]   # noqa: E731
                   if m["what"] == "Tax exemption"]
    assert not tax()
    env.x("UPDATE contract_renewal SET grt_tax_exempt = 100 WHERE premise_id = :e", e=E[0])
    env.x("UPDATE contract_renewal SET city_tax_exempt = 100 WHERE premise_id IN (:a, :b)", a=E[1], b=E[2])
    assert sorted(tax()) == sorted([(E[0], "Residential: all except GRT and PUC"), (E[1], "Not exempt")])


def test_a_certificate_is_always_listed_until_checked(env):
    sid = env.conf(E[0], tax_exempt="certificate")
    env.ercot(sid)
    find = lambda: [m for m in env.run(A.mismatches(env.db))["rows"] if m["what"] == "Tax exemption"]   # noqa: E731
    assert len(find()) == 1     # listed even with nothing set
    env.x("UPDATE contract_renewal SET city_tax_exempt = 100 WHERE premise_id = :e", e=E[0])
    [row] = find()
    assert row["expected"].startswith("Certificate") and "CITY" in row["found"]
    env.run(A.review(env.db, row["ref"], row["fingerprint"], "Checked", USER))
    assert not find()
    env.x("UPDATE contract_renewal SET county_tax_exempt = 100 WHERE premise_id = :e", e=E[0])
    assert len(find()) == 1     # a later change lists it again
