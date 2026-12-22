"""Read the pulled daily billing extracts into one table of bills.

    python load_bills.py [--workers 2]

Writes Desktop/Customer_csr/billing_extracts/bills.sqlite: table `bill` (one row
per extract line) and `file` (one row per extract: rows read, stated range, error).
Street addresses, phones and emails are not copied. Safe to rerun: files already
read are skipped.
"""
import argparse
import datetime as dt
import re
import sqlite3
from multiprocessing import Pool
from pathlib import Path

SRC = Path.home() / "Desktop/Customer_csr/billing_extracts"
WANT = {
    "bill_to": "Bill to ID", "cust_type": "Cust Type", "cust_id": "Cust ID", "company": "Company Name",
    "first_name": "Cust First Name", "last_name": "Cust Last Name", "bill_no": "Bill No.",
    "bill_date": "Bill Date", "due_date": "Due Date", "plan_group": "Plan Group",
    "bal_fwd": "Bal Fwd Amount", "curr": "Curr Amount", "tax": "Tax Amount", "adj": "Adj Amount",
    "pay": "Pay Amount", "due": "Due Amount", "penalty": "Penalty Amount", "deposit": "Deposit Charge",
    "usage": "Metered Usage", "last_paid": "Last Paid Date", "service_start": "Service Start",
    "service_end": "Service End", "autopay": "Auto Pay Type", "bill_mode": "Bill Mode",
    "master_bill": "Cons Master Bill No.", "contract_id": "Contract ID", "contract_type": "Contract Type",
    "premise_id": "Premise ID", "city": "Cust City", "state": "Cust State", "zip": "Cust Zip",
    "agent": "Agent Code", "load_profile": "Load Profile", "credit_rating": "Credit Rating",
    "cust_status": "Current Customer Status",
}
DATES = {"bill_date", "due_date", "last_paid", "service_start", "service_end"}
MONEY = {"bal_fwd", "curr", "tax", "adj", "pay", "due", "penalty", "deposit", "usage"}


def norm(h):
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


def as_date(v):
    if v in ("", None):
        return None
    if isinstance(v, dt.datetime):
        return v.date().isoformat()
    s = str(v).strip().lstrip("'")
    if re.fullmatch(r"\d{5}(\.\d+)?", s):
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(float(s)))).isoformat()
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)", s) or re.fullmatch(r"(20\d\d)(\d\d)(\d\d)(?:\.0)?", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", s)
        if not m:
            return None
        mo, d, y = map(int, m.groups())
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def as_money(v):
    s = str(v if v is not None else "").strip().lstrip("'").replace(",", "").replace("$", "")
    if s.startswith("(") and s.endswith(")"):
        s = "-" + s[1:-1]
    try:
        return float(s)
    except ValueError:
        return None


def as_text(v):
    s = str(v if v is not None else "").strip().lstrip("'")
    return re.sub(r"^(\d+)\.0$", r"\1", s) or None


def sheets(path):
    """(rows) for each sheet; the file's own signature decides how it is read."""
    if path.read_bytes()[:4] == b"PK\x03\x04":
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        for ws in wb.worksheets:
            yield [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
    else:
        import os
        import xlrd
        with open(os.devnull, "w") as null, xlrd.open_workbook(str(path), on_demand=True, logfile=null) as wb:
            for n in wb.sheet_names():
                s = wb.sheet_by_name(n)
                yield [s.row_values(i) for i in range(s.nrows)]
                wb.unload_sheet(n)


def read(path):
    """(bill rows, stated range, error) of one extract."""
    out, rng, err, found = [], "", "", False
    try:
        for rows in sheets(Path(path)):
            for r in rows[:3]:
                m = re.search(r"Between\s+(\d{8})\s+and\s+(\d{8})", " ".join(map(str, r)))
                if m:
                    rng = "-".join(m.groups())
            head = next((i for i, r in enumerate(rows[:15]) if "billno" in {norm(c) for c in r}), None)
            if head is None:
                continue
            found = True
            pos = {}
            for i, h in enumerate(rows[head]):
                pos.setdefault(norm(h), i)
            idx = {k: pos.get(norm(h)) for k, h in WANT.items()}
            if idx["service_end"] is None:
                idx["service_end"] = pos.get("serviceends")
            for r in rows[head + 1:]:
                rec = []
                for k in WANT:
                    v = r[idx[k]] if idx[k] is not None and idx[k] < len(r) else None
                    rec.append(as_date(v) if k in DATES else as_money(v) if k in MONEY else as_text(v))
                if rec[6]:  # bill number
                    out.append(rec)
        if not found:
            err = "no bill table found"
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:200]
    return out, rng, err


def job(path):
    return (path, *read(path))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=2)
    a = ap.parse_args()
    db = sqlite3.connect(SRC / "bills.sqlite")
    db.execute("create table if not exists file(name text primary key, sent_day text, rows int, stated text, error text)")
    db.execute(f"create table if not exists bill(file text, {', '.join(k + (' real' if k in MONEY else ' text') for k in WANT)})")
    done = {r[0] for r in db.execute("select name from file where error = ''")}
    files = [p for p in sorted(SRC.glob("20*/*")) if re.search(r"billing[ _]extract", p.name, re.I)
             and p.suffix.lower() in (".xls", ".xlsx")]
    todo = [p for p in files if p.name not in done]
    print(len(files), "extracts,", len(todo), "to read", flush=True)
    q = ",".join("?" * (len(WANT) + 1))
    # Pool, not ProcessPoolExecutor: that one hung when its workers were due to restart.
    with Pool(a.workers, maxtasksperchild=50) as pool:
        for n, (path, rows, rng, err) in enumerate(pool.imap_unordered(job, map(str, todo)), 1):
            p = Path(path)
            with db:
                db.execute("delete from bill where file = ?", (p.name,))
                db.executemany(f"insert into bill values ({q})", [[p.name, *r] for r in rows])
                db.execute("insert or replace into file values (?,?,?,?,?)", (p.name, p.name[:10], len(rows), rng, err))
            if n % 200 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
    db.execute("create index if not exists bill_no on bill(bill_no)")
    db.execute("create index if not exists bill_cust on bill(cust_id, bill_date)")
    db.commit()
    print("done", db.execute("select count(*), sum(rows), sum(error <> '') from file").fetchone())


if __name__ == "__main__":
    main()
