import csv
import io
import zipfile

import load_ercot_price_history as load


def make_zip(tmp_path, name, header, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(header)
    w.writerows(rows)
    path = tmp_path / f"rpt.1.2.{name}.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("data.csv", out.getvalue())
    return str(path)


def test_repeated_autumn_hour_is_loaded_after_the_first_one(tmp_path):
    head = ["Delivery Date", "Hour Ending", "Repeated Hour Flag", "Settlement Point", "Settlement Point Price"]
    path = make_zip(tmp_path, "DAMLZHBSPP_2023", head, [
        ["11/05/2023", "02:00", "Y", "HB_NORTH", "9"],
        ["11/05/2023", "02:00", "N", "HB_NORTH", "5"],
        ["11/05/2023", "03:00", "N", "NODE_X", "7"],
    ])
    assert load.dam_rows(path) == [("2023-11-05", 2, "HB_NORTH", 5.0), ("2023-11-05", 2, "HB_NORTH", 9.0)]


def test_real_time_skips_energy_weighted_copy_and_footnote(tmp_path):
    head = ["Delivery Date", "Delivery Hour", "Delivery Interval", "Repeated Hour Flag",
            "Settlement Point Name", "Settlement Point Type", "Settlement Point Price"]
    path = make_zip(tmp_path, "RTMLZHBSPP_2023", head, [
        ["01/01/2023", "1", "1", "N", "LZ_NORTH", "LZ", "3"],
        ["01/01/2023", "1", "1", "N", "LZ_NORTH", "LZEW", "4"],
        ["01/01/2023", "24", "4", "N", "LZ_NORTH", "LZ", "5"],
        ["01/01/2023", "", "", "N", "", "", ""],
    ])
    assert load.rtm_rows(path) == [("2023-01-01", "00:15:00", "LZ_NORTH", 3.0),
                                   ("2023-01-01", "24:00:00", "LZ_NORTH", 5.0)]


def test_ancillary_names_and_blank_ecrs(tmp_path):
    head = ["Delivery Date", "Hour Ending", "Repeated Hour Flag", "REGDN", "REGUP ", "RRS", "NSPIN", "ECRS"]
    path = make_zip(tmp_path, "DAMASMCPC_2023", head, [["01/01/2023", "01:00", "N", "1", "2", "3", "4", ""]])
    assert sorted(load.mcpc_rows(path)) == [
        ("2023-01-01", 1, "NON-SPIN", 4.0), ("2023-01-01", 1, "REG-DOWN", 1.0),
        ("2023-01-01", 1, "REG-UP", 2.0), ("2023-01-01", 1, "RRS", 3.0)]
