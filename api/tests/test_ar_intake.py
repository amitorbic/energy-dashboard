"""AR sheet intake: shapes, header row, mapping proposal, drift (utils/ar_intake.py)."""
import datetime as dt

from utils import ar_intake as ai

HEADERS = ["CUST ID", "PREMISE ID", "FIRST NAME", "LAST NAME", "COMPANY NAME", "CUSTOMER STATUS",
           "TOTAL INV AMOUNT", "TOTAL DUE AMOUNT", "CURRENT DUE AMOUNT", "0_10 DAYS", "11_30 DAYS",
           "31_60 DAYS", "MORE THAN 180 DAYS", "DAYS PAST DUE", "Agent Name", "Due Date", "CSR",
           "CATEGORY", "REMARKS"]


def row(i, esiid_len=17):
    esiid = ("1" + str(i).zfill(esiid_len - 1))
    return [str(2100000000 + i), esiid, "", "", f"Business {chr(65 + i % 26)} LLC", "I",
            1200.55, 300.25, 0, 300.25, 0, 0, 0, 12 + i, "Broker Co", dt.date(2021, 6, 1),
            "Kamal", "No Response/LVM", "called"]


def sheet(n=30):
    return [row(i, 17 if i % 4 else 22) for i in range(n)]


def by_col(props):
    return {p.column: p.field for p in props}


def test_shapes():
    assert ai.shape("10443720001234567") == "esiid"
    assert ai.shape("1008901000140055001234") == "esiid"
    assert ai.shape("2104050001") == "id_numeric"
    assert ai.shape(1234.5) == "money"
    assert ai.shape("$1,234.50") == "money"
    assert ai.shape(dt.date(2021, 1, 1)) == "date"
    assert ai.shape("a@b.com") == "email"
    assert ai.shape("(713) 555-0100") == "phone"
    assert ai.shape("I") == "code"
    assert ai.shape(float("nan")) == "empty"


def test_finds_header_below_title_rows():
    rows = [["AR Report", None, None], [None, None, None], HEADERS] + sheet(5)
    assert ai.find_header_row(rows) == 2


def test_premise_id_is_esiid_and_cust_id_is_account():
    m = by_col(ai.propose_mapping(ai.profile(HEADERS, sheet())))
    assert m["PREMISE ID"] == "esiid"
    assert m["CUST ID"] == "account_number"
    assert m["COMPANY NAME"] == "customer_name"
    assert m["TOTAL DUE AMOUNT"] == "usage_balance"
    assert m["CURRENT DUE AMOUNT"] == "current_due"
    assert m["0_10 DAYS"] == "aging_0_10"
    assert m["MORE THAN 180 DAYS"] == "aging_180_plus"
    assert m["DAYS PAST DUE"] == "days_overdue"
    assert m["Agent Name"] == "broker_name"
    assert m["CUSTOMER STATUS"] == "customer_status"
    assert m["CATEGORY"] == "category"


def test_esiid_found_by_shape_even_with_odd_header():
    headers = ["Acct", "Svc Pt", "Name", "Balance", "Days Late"]
    data = [[str(5000000 + i), "1" + str(i).zfill(16), f"Shop {i} Inc", 10.5 + i, 30] for i in range(20)]
    m = by_col(ai.propose_mapping(ai.profile(headers, data)))
    assert m["Svc Pt"] == "esiid"


def test_header_alone_does_not_make_an_esiid():
    headers = ["ESIID", "Company Name", "Total Due", "Days Past Due"]
    data = [[str(2100000000 + i), f"Shop {i}", 10.5, 30] for i in range(20)]  # 10-digit ids
    props = ai.propose_mapping(ai.profile(headers, data))
    assert by_col(props)["ESIID"] != "esiid"
    assert any("ESIID" in w for w in ai.mapping_warnings(props, ai.profile(headers, data)))


def test_fingerprint_ignores_order_and_case():
    assert ai.fingerprint(["A", "b c"]) == ai.fingerprint(["B_C", "a"])
    assert ai.fingerprint(["A"]) != ai.fingerprint(["A", "B"])


def test_drift():
    profs = ai.profile(HEADERS, sheet())
    saved = by_col(ai.propose_mapping(profs))
    assert ai.drift(saved, profs).clean

    headers2 = [h for h in HEADERS if h != "DAYS PAST DUE"] + ["AUTOPAY"]
    data2 = [[v for h, v in zip(HEADERS, r) if h != "DAYS PAST DUE"] + ["Y"] for r in sheet()]
    d = ai.drift(saved, ai.profile(headers2, data2))
    assert d.missing == ["days past due"] and d.new == ["AUTOPAY"]


def test_drift_catches_shape_change():
    profs = ai.profile(HEADERS, sheet())
    saved = by_col(ai.propose_mapping(profs))
    data = sheet()
    for r in data:
        r[1] = r[0]  # premise id column now holds 10-digit customer ids
    assert ai.drift(saved, ai.profile(HEADERS, data)).shape_changed == ["PREMISE ID"]


def test_reconcile_counts_duplicates_and_bucket_gaps():
    rows = [
        {"esiid": "1", "usage_balance": 100, "aging_0_10": 60, "aging_11_30": 40},
        {"esiid": "1", "usage_balance": 5, "aging_0_10": 10},
        {"esiid": "", "usage_balance": "$1,000.00"},
    ]
    r = ai.reconcile(rows)
    assert r["duplicate_esiids"] == 1 and r["duplicate_rows"] == 1
    assert r["rows_without_esiid"] == 1
    assert r["rows_where_buckets_dont_add_up"] == 1
    assert r["total_due"] == 1105.0


def test_reconcile_separates_balance_older_than_last_bucket():
    # Layout stops at 31-60: the rest is older, not an error.
    rows = [{"esiid": "1", "usage_balance": 500, "current_due": 0, "aging_0_10": 0, "aging_31_60": 100}]
    r = ai.reconcile(rows)
    assert r["rows_where_buckets_dont_add_up"] == 0
    assert r["rows_older_than_last_bucket"] == 1 and r["amount_older_than_last_bucket"] == 400.0
    # With an open-ended bucket present the same gap is a real mismatch.
    rows[0]["aging_180_plus"] = 0
    assert ai.reconcile(rows)["rows_where_buckets_dont_add_up"] == 1


def test_match_layout_tolerates_a_stray_column():
    base = ["CUST ID", "PREMISE ID", "COMPANY NAME", "TOTAL DUE AMOUNT", "0_10 DAYS", "11_30 DAYS",
            "31_60 DAYS", "61_90 DAYS", "DAYS PAST DUE", "Agent Name"]
    known = {"std": base, "other": ["Name", "HE01", "HE02"]}
    fp, s = ai.match_layout(base + ["please call"], known)
    assert fp == "std" and s >= 0.8
    fp, s = ai.match_layout(["LZ_HOUSTON", "LZ_NORTH"], known)
    assert s < 0.8


def test_sheet_kind():
    P = ai.Proposal
    assert ai.sheet_kind([P("Name", "customer_name", 0.9, "")]) == "not_ar"
    assert ai.sheet_kind([P("A", "account_number", 1, ""), P("B", "usage_balance", 1, "")]) == "partial"
    assert ai.sheet_kind([P("A", "esiid", 1, ""), P("B", "usage_balance", 1, ""),
                          P("C", "days_overdue", 1, "")]) == "ar"


def test_files_with_macros_are_refused(tmp_path):
    import zipfile
    import pytest
    bad = tmp_path / "proforma invoice.xlsm"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/vbaProject.bin", b"\x00")
    assert "vbaProject" in ai.active_content(str(bad))
    with pytest.raises(ai.UnsafeFile):
        ai.read_sheet(str(bad))
    legacy = tmp_path / "890158.xls"
    legacy.write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64 + b"_VBA_PROJECT")
    assert ai.active_content(str(legacy))
    clean = tmp_path / "ok.xlsx"
    with zipfile.ZipFile(clean, "w") as z:
        z.writestr("xl/workbook.xml", "<x/>")
    assert ai.active_content(str(clean)) is None


def test_status_to_track():
    from utils.ar_intake import status_to_track
    assert status_to_track("A") == "ACTIVE"
    assert status_to_track(" active ") == "ACTIVE"
    assert status_to_track("G") == "ACTIVE"      # between active and dropped; still billed
    assert status_to_track("I") == "INACTIVE"
    assert status_to_track("Inactive") == "INACTIVE"
    assert status_to_track("") is None
    assert status_to_track(None) is None
    assert status_to_track(float("nan")) is None
    assert status_to_track("PENDING REVIEW") is None


def test_saved_mapping_with_wrong_esiid_column_is_rejected():
    from utils.ar_intake import key_column_problem, profile
    headers = ["CUST ID", "PREMISE ID", "TOTAL DUE AMOUNT"]
    data = [["10234", "10443720001234567", "12.50"],
            ["10235", "1008901023800000000001", "40.00"]]
    profs = profile(headers, data)
    # The mapping live had saved: customer id used as the ESIID.
    bad = {"CUST ID": "esiid", "PREMISE ID": "skip", "TOTAL DUE AMOUNT": "usage_balance"}
    assert "does not hold ESIIDs" in key_column_problem(bad, profs)
    good = {"CUST ID": "account_number", "PREMISE ID": "esiid", "TOTAL DUE AMOUNT": "usage_balance"}
    assert key_column_problem(good, profs) is None
    assert "not in this file" in key_column_problem({"ESI": "esiid"}, profs)
    assert key_column_problem({"CUST ID": "account_number"}, profs) == "no column is mapped to the ESIID"


def test_live_layout_proposal_keys_and_status():
    """The header set of the sheet uploaded to live, with realistic values."""
    from utils.ar_intake import profile, propose_mapping
    headers = ["CUST ID", "PREMISE ID", "FIRST NAME", "LAST NAME", "COMPANY NAME",
               "CUSTOMER STATUS", "LAST PAY AMOUNT", "LAST PAYMENT DATE",
               "TOTAL DUE AMOUNT", "DAYS PAST DUE", "Corp Cust Id", "Agent Name"]
    data = [[str(20000 + i), f"104437200{i:08d}", "", "", f"Shop {i} LLC",
             "A" if i % 3 else "I", "120.00", "2021-03-0%d" % (i % 9 + 1),
             f"{i * 3}.25", str(i), str(20000 + i), "Broker X"] for i in range(1, 30)]
    m = {p.column: p.field for p in propose_mapping(profile(headers, data))}
    assert m["PREMISE ID"] == "esiid"
    assert m["CUST ID"] == "account_number"
    assert m["CUSTOMER STATUS"] == "customer_status"
    assert m["TOTAL DUE AMOUNT"] == "usage_balance"
    assert m["Corp Cust Id"] != "account_number"   # one key column only


def test_sheet_date_from_real_file_names():
    import datetime as dt
    from utils.ar_intake import sheet_date
    up = dt.date(2020, 7, 14)
    assert sheet_date("Juy 13.xls", up) == dt.date(2020, 7, 13)     # typo in month
    assert sheet_date("Jul 18.xls", dt.date(2016, 7, 18)) == dt.date(2016, 7, 18)
    assert sheet_date("Dec 30.xls", dt.date(2021, 1, 2)) == dt.date(2020, 12, 30)  # year rolls back
    assert sheet_date("AR 03-01-2021.xlsx") == dt.date(2021, 3, 1)
    assert sheet_date("ar_2021-03-01.csv") == dt.date(2021, 3, 1)
    assert sheet_date("weekly AR.xlsx") is None


def test_snapshot_line_folds_aging_and_keeps_unknown_as_none():
    import datetime as dt
    from utils.ar_intake import snapshot_line, dedupe_lines
    row = {"esiid": "10443720001234567", "account_number": "20031", "customer_status": "A",
           "customer_name": "", "first_name": "Maria", "last_name": "Lopez",
           "usage_balance": "1,250.00", "current_due": "200", "aging_0_10": "100", "aging_11_30": "50",
           "aging_31_60": "", "aging_91_120": "300", "aging_180_plus": "600",
           "days_overdue": "95.0", "last_payment_date": "2021-03-01 00:00:00"}
    ln = snapshot_line(row)
    assert ln["customer_name"] == "Maria Lopez" and ln["segment"] == "residential"
    assert ln["track"] == "ACTIVE" and ln["status"] == "A"
    assert ln["total_due"] == 1250.0
    assert ln["aging_0_30"] == 150.0 and ln["aging_31_60"] == 0.0
    assert ln["aging_61_90"] is None            # no 61-90 column in this layout
    assert ln["aging_90_plus"] == 900.0
    assert ln["days_overdue"] == 95 and ln["last_payment_date"] == dt.date(2021, 3, 1)
    assert snapshot_line({"account_number": "1"}) is None
    assert snapshot_line({"esiid": "10443720001234567"})["account_number"] == "10443720001234567"
    a = dict(ln, total_due=10.0); b = dict(ln, total_due=99.0)
    assert dedupe_lines([a, b]) == [b]


def test_open_ended_aging_headers():
    from utils.ar_intake import AR_FIELDS, norm_header
    import re
    def hits(field, h):
        return any(re.search(p, norm_header(h)) for p in AR_FIELDS[field][1])
    for h in ("91+", "90+", "Over 90", "91 & Over", "90 and over", "> 90 days"):
        assert hits("aging_90_plus", h), h
    for h in ("181+", "Over 180", "180 and above"):
        assert hits("aging_180_plus", h), h
    assert not hits("aging_90_plus", "91-120")
    assert not hits("aging_90_plus", "900")


def test_snapshot_line_numeric_ids_from_xls():
    from utils.ar_intake import snapshot_line
    ln = snapshot_line({"esiid": "10443720001234567", "account_number": 20031.0, "usage_balance": 5})
    assert ln["account_number"] == "20031"
