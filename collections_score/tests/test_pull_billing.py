import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pull_billing as p  # noqa: E402


def test_subject_dates():
    assert p.subject_date("System Generated Billing Extract of  09/13/2018") == "2018-09-13"
    assert p.subject_date("FW: System Generated Billing Extract of  3-30-2021") == "2021-03-30"
    assert p.subject_date("System Generated Billing Extract of  2021-10-01") == "2021-10-01"
    assert p.subject_date("System Generated Billing Extract") == ""
    assert p.subject_date("Billing Extract of 31/31/2021") == ""


def test_unsafe_or_fake_files_are_refused(tmp_path):
    fake = tmp_path / "a.xls"
    fake.write_bytes(b"MZ not a sheet")
    assert p.problem(fake) == "not a spreadsheet"
    z = tmp_path / "b.xlsx"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("xl/vbaProject.bin", "x")
    assert p.problem(z) == "has active content"
    ok = tmp_path / "c.xlsx"
    with zipfile.ZipFile(ok, "w") as f:
        f.writestr("xl/workbook.xml", "x")
    assert p.problem(ok) == ""
