"""A REP with its own system: its file is read by an approved translation, kept
apart from our enrollments, audited by the same checks and known to the agent.
Made-up data only, in the throwaway database of test_enrollment_core."""
import io
import os
from datetime import timedelta

import openpyxl
import pytest

os.environ.setdefault("OPENAI_API_KEY", "not-a-key")

from controllers import enrollment_agent as G  # noqa: E402
from controllers import enrollment_audit as A  # noqa: E402
from controllers import enrollment_calls as K  # noqa: E402
from controllers import enrollment_outside as O  # noqa: E402
from controllers.enrollment_core import EnrollmentError  # noqa: E402
from tests.test_enrollment_core import E, TODAY, USER, env, us  # noqa: E402,F401

BOSS = {**USER, "role": 1}
D = timedelta
HEAD = ["Acct No", "Premise ID", "Acct Status", "Customer Name", "Email", "Rate", "Start Date", "End Date", "Sold Rate",
        "Date Sent", "Scheduled Date", "Reject Code", "Reject Reason", "Flow Date", "Drop Date", "First Bill From",
        "First Bill To", "Billed Rate"]
MAP = {"columns": {"customer_id": "Acct No", "esi_id": "Premise ID", "their_status": "Acct Status",
                   "company_name": "Customer Name", "customer_email": "Email", "contract_rate": "Rate",
                   "contract_start_date": "Start Date", "contract_end_date": "End Date", "confirmed_rate": "Sold Rate",
                   "sent_date": "Date Sent", "ercot_start_date": "Scheduled Date", "reason_code": "Reject Code",
                   "reason": "Reject Reason", "service_start": "Flow Date", "service_end": "Drop Date",
                   "bill_start": "First Bill From", "bill_end": "First Bill To", "billed_rate": "Billed Rate"},
       "statuses": {"live": "active", "sent": "submitted", "nope": "rejected", "test": "skip"}, "rate_unit": "CENTS"}


def line(cust, esi, status="LIVE", **kw):
    v = {"Acct No": cust, "Premise ID": esi, "Acct Status": status, "Customer Name": "Made Up Co", "Rate": "9.99",
         "Sold Rate": "9.99", "Start Date": us(TODAY - D(20)), "End Date": us(TODAY + D(300)), **kw}
    return [v.get(h, "") for h in HEAD]


def csv_file(*lines, head=HEAD):
    return "\n".join(",".join(str(c) for c in x) for x in [head, *lines]).encode()


def approve(env, m=MAP):
    r = env.run(O.approve(env.db, m, BOSS))
    env.run(env.db.commit())
    return r


def load(env, *lines):
    data = csv_file(*lines)
    r = env.run(O.check(env.db, "a.csv", data, None))["report"]
    out = env.run(O.load(env.db, "a.csv", data, r["new"] + r["changed"], USER))
    env.run(env.db.commit())
    return out


def found(env):
    r = env.run(A.find(env.db))["rows"]
    env.run(env.db.commit())
    return sorted((x["check"], x["what"]) for x in r)


def test_columns_and_words_are_suggested_and_a_manager_approves(env):
    data = csv_file(line("A-1", E[0], "Active"), line("A-2", E[1], "Enrolled"))
    r = env.run(O.check(env.db, "a.csv", data, None))
    assert {f: r["map"]["columns"][f] for f in MAP["columns"]} == MAP["columns"]
    assert r["map"]["statuses"] == {"active": "active", "enrolled": None}        # unclear: a person says it
    assert not r["approved"] and "dollars or cents" in r["problem"]
    with pytest.raises(EnrollmentError):
        env.run(O.load(env.db, "a.csv", data, 2, USER))                          # nothing approved yet
    with pytest.raises(PermissionError):
        env.run(O.approve(env.db, MAP, USER))
    for bad in ({**MAP, "rate_unit": None}, {**MAP, "columns": {"esi_id": "Premise ID"}},
                {**MAP, "columns": {**MAP["columns"], "reason": "acct no"}}):
        with pytest.raises(EnrollmentError):
            env.run(O.approve(env.db, bad, BOSS))
    approve(env)
    r = env.run(O.check(env.db, "a.csv", csv_file(line("A-1", E[0])), None))
    assert r["approved"] and r["report"]["new"] == 1
    r = env.run(O.check(env.db, "a.csv", data, None))
    assert not r["approved"] and r["report"]["problems"] == 1                    # a new word needs approval


def test_bad_rows_are_left_out_with_the_reason(env):
    approve(env)
    env.ercot(env.conf(E[9]))
    data = csv_file(line("A-1", E[0]), line("A-2", "123"), line("A-3", E[2], "Odd"), line("A-4", E[3], Rate="abc"),
                    line("a-5", E[4]), line("A-5", E[4]), line("A-6", E[9]), line("A-7", E[5], "test"),
                    line("", E[6]), line("A-8", E[7], **{"Flow Date": "13/45/2026"}))
    r = env.run(O.check(env.db, "a.csv", data, None))["report"]
    assert (r["new"], r["left_out"], r["problems"]) == (1, 1, 8)
    wb = openpyxl.Workbook()
    wb.active.append(["Account list"])
    wb.active.append(HEAD)
    wb.active.append(line("A-1", E[0]))
    wb.active.append(line("A-2", int(E[1])))
    out = io.BytesIO()
    wb.save(out)
    r = env.run(O.check(env.db, "a.xlsx", out.getvalue(), None))["report"]
    assert r["new"] == 1 and r["problem_list"][0]["line"] == 4 and "lost its last digits" in r["problem_list"][0]["reason"]


def test_loading_again_updates_and_keeps_our_own_tables_untouched(env):
    approve(env)
    assert load(env, line("A-1", E[0]), line("A-2", E[1]))["new"] == 2
    assert float(env.q("SELECT contract_rate r FROM enrollment_outside_accounts WHERE customer_id='A-1'")[0]["r"]) == 0.0999
    r = env.run(O.check(env.db, "a.csv", csv_file(line("A-1", E[0], Rate="8.5")), None))["report"]
    assert (r["new"], r["changed"], r["not_in_file"]) == (0, 1, 1)
    with pytest.raises(EnrollmentError):
        env.run(O.load(env.db, "a.csv", csv_file(line("A-1", E[0], Rate="8.5")), 5, USER))
    assert load(env, line("A-1", E[0], Rate="8.5"))["changed"] == 1
    assert load(env, line("A-1", E[0], Rate="8.5"))["same"] == 1
    assert env.q("SELECT COUNT(*) n FROM enrollment_outside_accounts")[0]["n"] == 2
    for t in ("enrollment_masterroll", "contract_renewal", "enrollment_batches"):
        assert env.q(f"SELECT COUNT(*) n FROM {t}")[0]["n"] == 0


def test_the_same_audit_runs_on_their_accounts(env):
    approve(env)
    s, e = us(TODAY - D(20)), us(TODAY - D(1))
    good = {"Flow Date": s, "First Bill From": s, "First Bill To": e, "Billed Rate": "9.99"}
    load(env, line("A-1", E[0], **good))
    assert found(env) == []
    old = us(TODAY - D(60))
    load(env,
         line("A-1", E[0], **{**good, "Sold Rate": "9.5", "Billed Rate": "11"}),
         line("A-2", E[1], "sent", **{"Date Sent": us(TODAY - D(10)), "Start Date": us(TODAY + D(9))}),
         line("A-3", E[2], **{"Start Date": old, "Flow Date": old}),
         line("A-4", E[3], "sent", **{"Scheduled Date": us(TODAY - D(8)), "Start Date": us(TODAY - D(8))}),
         line("A-5", E[4], "nope", Rate=""),
         line("A-6", E[5], **{**good, "End Date": ""}),
         line("A-7", E[6], **good), line("A-8", E[6], **good))
    assert found(env) == sorted([
        ("terms", "Rate"), ("first_bill", "Billed rate"), ("no_answer", "ERCOT's answer"),
        ("no_first_bill", "First bill"), ("not_sent", "Service start"), ("contract_missing", "Contract"),
        ("contract_overlap", "Active customers on one ESI ID")])
    rows = env.run(A.mismatches(env.db))
    assert all(r["outside"] for r in rows["rows"]) and sum(c["outside"] for c in rows["checks"]) == 7
    r = next(r for r in rows["rows"] if r["check"] == "no_answer")
    env.run(A.review(env.db, r["ref"], r["fingerprint"], "asked them", USER))
    assert len(env.run(A.open_rows(env.db))) == 6
    # An old file is judged as of its own day, not as of today.
    env.x("UPDATE enrollment_outside_accounts SET loaded_at = :d", d=TODAY - D(30))
    assert ("not_sent", "Service start") not in found(env) and ("no_answer", "ERCOT's answer") not in found(env)


def test_checks_need_their_column(env):
    approve(env, {**MAP, "columns": {k: v for k, v in MAP["columns"].items()
                                     if k in ("customer_id", "esi_id", "their_status", "service_start")}})
    load(env, line("A-1", E[0], **{"Flow Date": us(TODAY - D(90))}), line("A-2", E[1], "sent"))
    assert found(env) == []


def test_the_agent_knows_their_accounts(env):
    approve(env)
    load(env, line("AB-77001", E[0], **{"Flow Date": us(TODAY - D(20))}),
         line("DEMO-X1", E[1], "nope", **{"Reject Code": "A13", "Reject Reason": "=bad zip", "Email": "x@example.com"}))
    none = {"records": [], "held_for_future_records": []}
    r = env.run(G.ask(env.db, "What is going on with AB-77001?", none))
    said = " ".join(r["stories"][0]["lines"])
    assert "their system says 'LIVE'" in said and "No enrollment" not in said and r["by"] == "code"
    assert env.run(G._find(env.db, "where is AB-99999"))[2]                      # never goes to the AI
    q = env.run(G.queue(env.db, {**none, "count": 0, "held_for_future": 0}))
    env.run(env.db.commit())
    assert "outside_rejected" in str(q)
    m = env.run(G.draft_email(env.db, "rejected", E[1], USER))
    env.run(env.db.commit())
    d = env.q("SELECT * FROM enrollment_agent_emails")[0]
    assert m and d["to_address"] == "x@example.com" and "bad zip" in d["body"]
    f = env.run(K._facts(env.db, "DEMO-X1", next(iter(K.cartesia.AGENTS)), TODAY))
    assert f.status == "rejected" and f.reject_code == "A13"
    assert any(c["customer_id"] == "DEMO-X1" for c in env.run(K.page(env.db))["customers"])


def test_the_sheet_uses_their_names(env):
    with pytest.raises(EnrollmentError):
        env.run(O.sheet(env.db, [], []))
    approve(env)
    load(env, line("DEMO-X1", E[1], "nope", **{"Reject Code": "A13", "Reject Reason": "=bad zip"}),
         line("A-2", E[2], **{"Sold Rate": "9.5"}))
    data = env.run(O.sheet(env.db, env.run(A.open_rows(env.db)),
                           [{"customer_id": "DEMO-X1", "label": "New start date", "details": "=1+1"}]))
    rows = list(openpyxl.load_workbook(io.BytesIO(data)).active.iter_rows())
    assert [c.value for c in rows[0]][:4] == ["Acct No", "Premise ID", "Acct Status", "Customer Name"]
    assert len(rows) == 4 and rows[1][1].value == E[1] and rows[1][2].value == "nope"
    assert all(c.data_type != "f" for r in rows for c in r)
