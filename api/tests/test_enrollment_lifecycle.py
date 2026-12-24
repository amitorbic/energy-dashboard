"""Enrollment after it is sent: start date per ESI ID, future holds, ERCOT's
answers, switch away, move-out, going final and closing. Uses the throwaway
database of test_enrollment_core."""
from datetime import timedelta

import pytest
from fastapi import HTTPException

from controllers import enrollment_core as C
from controllers import enrollment_lifecycle as L
from routers import enrollment_engine as R
from tests.test_enrollment_core import E, TODAY, USER, env, us  # noqa: F401

D = timedelta


def pending(env):
    r = env.run(R.get_pending(None, None, None, env.db, USER))
    env.run(env.db.commit())
    return r


def start(env, sid, esi, kind, day=None):
    return env.run(R.set_start_date(R.StartDateRequest(sid=sid, esi_id=esi, start_type=kind, start_date=day),
                                    env.db, USER))


def ercot(env, kind, esi, day=None, **kw):
    x = R.ErcotResponse(tran_type=kind, esi_id=esi, effective_date=us(day) if day else None, **kw)
    return env.run(R.record_ercot_responses(R.ErcotResponses(responses=[x]), env.db, USER))["results"][0]


def bill(env, home, s, e, status="posted", purpose="ORIGINAL"):
    u = env.x("INSERT INTO edi_867_usage (document_tracking_number, esi_id, purpose, service_start,"
              " service_end, status) VALUES (UUID(), :e, :p, :s, :d, 'matched')", e=home["esi_id"], p=purpose, s=s, d=e)
    if status is None:
        return
    p = env.x("INSERT INTO billing_periods (esi_id, edi_867_id, service_start, service_end, status)"
              " VALUES (:e, :u, :s, :d, 'invoiced')", e=home["esi_id"], u=u, s=s, d=e)
    env.x("INSERT INTO invoices (invoice_number, billing_period_id, esi_id, account_number, status, invoice_date)"
          " VALUES (:n, :p, :e, :c, :st, :d)", n=f"T{p}", p=p, e=home["esi_id"], c=home["customer_id"], st=status, d=e)


def close(env):
    return env.run(R.close_going_final(env.db, USER))


def test_start_date_per_esi_and_future_hold(env):
    sid = env.conf(f"{E[0]},{E[1]}", paper_bill=1)
    far = TODAY + D(60)
    start(env, sid, E[1], "date", us(far))
    p = pending(env)
    assert [r["esiid"] for r in p["records"]] == [E[0]]
    held = p["held_for_future_records"]
    assert [(h["esiid"], h["start_date"], h["sends_on"]) for h in held] == [
        (E[1], far.isoformat(), (far - D(30)).isoformat())]

    out = env.ercot(sid)      # only the one that is due goes; the other is held
    assert out["inserted"] == 1 and "held until" in out["skipped"][0]["reason"]
    assert env.checked(sid) == 0 and env.homes(E[0])[0]["bill_mode"] == "print"
    p = pending(env)          # the enrolled one is no longer offered
    assert p["records"] == [] and len(p["held_for_future_records"]) == 1
    with pytest.raises(HTTPException) as x:
        start(env, sid, E[0], "asap")
    assert x.value.status_code == 409

    start(env, sid, E[1], "asap")
    assert [r["esiid"] for r in pending(env)["records"]] == [E[1]]
    assert env.ercot(sid)["inserted"] == 1 and env.checked(sid) == 1
    assert env.homes(E[1])[0]["contract_start_date"] == TODAY


def test_held_ones_show_whatever_the_date_range(env):
    sid = env.conf(E[0], start=TODAY + D(60))
    ask = lambda: env.run(R.get_pending(us_iso(-7), us_iso(0), None, env.db, USER))  # noqa: E731
    us_iso = lambda n: (TODAY + D(n)).isoformat()  # noqa: E731
    p = ask()
    assert p["records"] == [] and [h["esiid"] for h in p["held_for_future_records"]] == [E[0]]
    env.conf(E[1], start=TODAY - D(3))
    env.conf(E[2], start=TODAY - D(20))
    env.conf(E[3], start_date=us_iso(-2))
    assert sorted(r["esiid"] for r in ask()["records"]) == [E[1], E[3]]    # both ways of writing the date
    env.x("UPDATE confirmation_log SET enroll_check = 1 WHERE sid <> :s", s=sid)
    start(env, sid, E[0], "asap")
    assert [r["esiid"] for r in ask()["records"]] == [E[0]]


def test_start_date_checks(env):
    sid = env.conf(E[0])
    for args, code in (((sid, E[5], "asap"), 404), ((sid, E[0], "date"), 400),
                       ((sid, E[0], "date", us(TODAY - D(1))), 400)):
        with pytest.raises(HTTPException) as x:
            start(env, *args)
        assert x.value.status_code == code
    start(env, sid, E[0], "date", us(TODAY + D(90)))
    start(env, sid, E[0], "confirmation")
    assert env.q("SELECT COUNT(*) n FROM enrollment_start_dates")[0]["n"] == 0


def test_accept_then_complete(env):
    env.ercot(env.conf(E[0]))
    assert ercot(env, "accept", E[0], TODAY + D(2), tracking_no="A1")["status"] == "applied"
    h = env.homes(E[0])[0]
    assert (h["status"], h["ercot_status"], h["ercot_start_date"]) == ("pending", "accepted", TODAY + D(2))
    assert ercot(env, "accept", E[0], tracking_no="A1")["status"] == "duplicate"
    r = ercot(env, "complete", E[0], TODAY + D(2))
    assert r["status"] == "needs_review" and "future" in r["note"]
    # A person corrects the date and tries again.
    r = env.run(R.retry_ercot_response(r["id"], R.RetryRequest(effective_date=us(TODAY - D(1))), env.db, USER))
    h = env.homes(E[0])[0]
    assert r["status"] == "applied" and (h["status"], h["service_start"]) == ("active", TODAY - D(1))
    assert {c["status"] for c in env.contracts(E[0])} == {"active"}
    assert "contract starts" in r["note"]


def test_reject_goes_back_to_pending(env):
    sid = env.conf(f"{E[0]},{E[1]}")
    env.ercot(sid)
    r = ercot(env, "reject", E[0], reason_code="A76", reason="Invalid ESI ID")
    assert r["status"] == "applied"
    assert env.homes(E[0])[0]["status"] == "rejected" and env.checked(sid) == 0
    assert {c["status"] for c in env.contracts(E[0])} == {"cancelled"}
    assert {c["status"] for c in env.contracts(E[1])} == {"pending"}
    assert [x["esiid"] for x in pending(env)["records"]] == [E[0]]
    assert env.ercot(sid)["inserted"] == 1 and env.checked(sid) == 1
    assert [h["status"] for h in env.homes(E[0])] == ["rejected", "pending"]


def test_answers_that_do_not_fit_wait_for_a_person(env):
    for kind in L.TYPES:
        r = ercot(env, kind, E[3], TODAY)
        assert r["status"] == "needs_review", kind
    x = R.ErcotResponse(tran_type="move_out", esi_id=E[3], effective_date="soon")
    bad = env.run(R.record_ercot_responses(R.ErcotResponses(responses=[x]), env.db, USER))["results"][0]
    assert "not a date" in bad["note"]
    with pytest.raises(HTTPException):
        env.run(R.dismiss_ercot_response(bad["id"], R.DismissRequest(note=" "), env.db, USER))
    env.run(R.dismiss_ercot_response(bad["id"], R.DismissRequest(note="Test"), env.db, USER))
    with pytest.raises(HTTPException) as e:
        env.run(R.retry_ercot_response(bad["id"], R.RetryRequest(), env.db, USER))
    assert e.value.status_code == 409
    lst = env.run(R.list_ercot_responses(None, 200, env.db, USER))
    assert lst["needs_review"] == len(L.TYPES) and env.homes(E[3]) == []


def test_move_out_final_bill_close(env):
    begin, last = TODAY - D(100), TODAY - D(5)
    now = env.contract(E[0], begin, TODAY + D(200), bill_mode="PrintEMail")
    later = env.contract(E[0], TODAY + D(200), TODAY + D(500))
    old = env.contracts(E[0])
    r = ercot(env, "move_out", E[0], last)
    h = env.homes(E[0])[0]
    assert r["status"] == "applied" and (h["status"], h["service_end"], h["bill_mode"]) == (
        "going_final", last, "printemail")
    cs = {c["serial"]: c for c in env.contracts(E[0])}
    # Billing reads only 'active' contracts, so the one being billed stays active.
    assert (cs[now]["status"], cs[now]["contract_end_date"]) == ("active", us(last))
    assert cs[later]["status"] == "cancelled"
    assert all(c["contract_end_date"] == us(last) for c in cs.values() if c["account_type"] == "default")

    # Cancelled: everything as before. Then it happens after all.
    assert ercot(env, "leave_cancelled", E[0])["status"] == "applied"
    back = {c["serial"]: c for c in env.contracts(E[0])}
    assert all((back[c["serial"]]["status"], back[c["serial"]]["contract_end_date"])
               == (c["status"], c["contract_end_date"]) for c in old)
    assert env.homes(E[0])[0]["status"] == "active" and env.homes(E[0])[0]["service_end"] is None
    assert ercot(env, "switch_away", E[0], last)["status"] == "applied"
    assert "nothing changed" in ercot(env, "switch_away", E[0], last)["note"]
    assert ercot(env, "switch_away", E[0], last - D(1))["status"] == "needs_review"

    # No new contract and no new enrollment until it is closed.
    assert "going final" in env.internal(env.conf(E[0], "Renewal"))["skipped"][0]["reason"]
    with pytest.raises(HTTPException) as x:
        env.ercot(env.conf(E[0]))
    assert "going final" in x.value.detail["skipped"][0]["reason"]

    assert close(env)["closed"] == 0
    bill(env, h, begin, TODAY - D(35))
    assert close(env)["closed"] == 0                       # an earlier bill is not the final one
    bill(env, h, TODAY - D(35), last, "draft", "ORIGINAL_FINAL")
    assert close(env)["closed"] == 0                       # a draft is not a bill yet
    env.x("UPDATE invoices SET status = 'posted'")
    bill(env, h, begin, begin + D(1), None)
    row = env.run(R.list_going_final(env.db, USER))["customers"][0]
    assert not row["can_close"] and "not billed yet" in row["waiting_for"]
    env.x("UPDATE edi_867_usage SET status = 'cancelled' WHERE id = (SELECT * FROM (SELECT MAX(id) FROM edi_867_usage) t)")
    assert env.run(L.close_finished(env.db, USER, dry_run=True)) == {"going_final": 1, "ready": 1, "closed": 0}
    assert close(env)["closed"] == 1
    h = env.homes(E[0])[0]
    assert h["status"] == "closed" and h["closed_at"] and h["service_end"] == last
    assert {c["status"] for c in env.contracts(E[0])} == {"closed", "cancelled"}
    # The meter is free again and gets a new customer ID.
    env.ercot(env.conf(E[0]))
    assert env.homes(E[0])[1]["customer_id"] != h["customer_id"]


def test_leave_date_and_changed_contract(env):
    c = env.contract(E[0], TODAY - D(30), TODAY + D(300))
    assert "not after the first day" in ercot(env, "move_out", E[0], TODAY - D(30))["note"]
    assert env.homes(E[0]) == []      # nothing half done
    assert ercot(env, "move_out", E[0], TODAY + D(10))["status"] == "applied"
    assert env.run(R.list_going_final(env.db, USER))["customers"][0]["waiting_for"].startswith("Service ends")
    env.x("UPDATE contract_renewal SET contract_end_date = '01/01/2031' WHERE serial = :s", s=c)
    assert "was changed" in ercot(env, "leave_cancelled", E[0])["note"]


def test_assignment_keeps_service_dates_and_renews_the_new_customer(env):
    env.contract(E[0], TODAY - D(300), TODAY + D(60), city_tax_exempt=1)
    env.internal(env.conf(E[0], "Assignment", term="1"))
    homes = {h["status"]: h for h in env.homes(E[0])}
    assert homes["going_final"]["service_end"] == TODAY and homes["active"]["service_start"] == TODAY
    assert ercot(env, "move_out", E[0], TODAY + D(20))["status"] == "needs_review"
    r = env.internal(env.conf(E[0], "Renewal", start=C.add_months(TODAY, 1)))
    assert r["inserted"] == 1, r["skipped"]
    mine = [c for c in env.contracts(E[0]) if c["cust_id"] == homes["active"]["customer_id"]]
    assert len(mine) == 3 and not any(int(c["city_tax_exempt"] or 0) for c in mine)


def test_bill_mode_names():
    assert [C.bill_mode(v) for v in (None, "Email", "Paper", "PrintEMail", "Print & Email")] == [
        "email", "email", "print", "printemail", "printemail"]
    assert C.bill_mode("PrintEmailXls") not in C.BILL_MODES
