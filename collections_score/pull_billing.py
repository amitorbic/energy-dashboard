"""Save the daily billing extract attachments from Outlook, one file per day sent.

    python pull_billing.py <mail index.sqlite> [--limit N]

Reads Outlook only: no message is changed, moved, marked or sent. Files go to
Desktop/Customer_csr/billing_extracts/<year>/<date>__<name>, outside the repo
(they hold names, phones, emails and addresses). Files with macros are refused,
identical copies are kept once. Emails after 2022 are left out: they are not from the
billing staff and look like tests. A rerun carries on where it stopped.
"""
import argparse
import csv
import datetime as dt
import hashlib
import re
import sqlite3
import tempfile
from pathlib import Path

OUT = Path.home() / "Desktop/Customer_csr/billing_extracts"
SUBJECT = re.compile(r"system generated billing extract", re.I)
FILE = re.compile(r"\.(xls|xlsx|csv|zip)$", re.I)
OLE, ZIP = b"\xd0\xcf\x11\xe0", b"PK\x03\x04"
COLS = ["eid", "att", "received", "subject_date", "store", "saved", "bytes", "sha256", "status"]


def subject_date(s):
    """The date written in the subject: month first until early 2021, then year first."""
    m = re.search(r"\b(20\d{2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{1,2})\b", s or "")
    if m:
        try:
            return dt.date(*map(int, m.groups())).isoformat()
        except ValueError:
            return ""
    m = re.search(r"(\d{1,2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{4}|\d{2})\b", s or "")
    if not m:
        return ""
    a, b, y = map(int, m.groups())
    try:
        return dt.date(y + 2000 if y < 100 else y, a, b).isoformat()
    except ValueError:
        return ""


def problem(path):
    """Why a saved file must not be kept, or ''. Opens nothing as a workbook."""
    head = path.read_bytes()[:4]
    if head == OLE:
        import olefile
        with olefile.OleFileIO(str(path)) as o:
            if any("vba" in x.lower() or "macros" in x.lower() for e in o.listdir() for x in e):
                return "has macros"
    elif head == ZIP:
        import zipfile
        with zipfile.ZipFile(path) as z:
            if any(re.search(r"vbaproject|\.(exe|js|vbs|scr|bat|cmd|lnk|xlsm)$", n, re.I) for n in z.namelist()):
                return "has active content"
    elif path.suffix.lower() != ".csv":
        return "not a spreadsheet"
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("index")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{Path(a.index).as_posix()}?mode=ro", uri=True)
    mails = [r for r in con.execute("select eid, at, subject, store from m where at < '2023' order by at") if SUBJECT.search(r[2] or "")]
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = OUT / "manifest.csv"
    old = list(csv.DictReader(manifest.open(encoding="utf-8"))) if manifest.exists() else []
    done = {r["eid"] for r in old if r["status"] != "error"}
    hashes = {r["sha256"] for r in old if r["status"] == "saved"}
    todo = [m for m in mails if m[0] not in done]
    todo = todo[:a.limit] if a.limit else todo
    print(f"{len(mails)} extract emails, {len(mails) - len(todo)} already done or left for later", flush=True)

    import win32com.client
    ns = win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")
    stores = {s.FilePath: s.StoreID for s in ns.Stores}
    count = {}
    with manifest.open("a", newline="", encoding="utf-8") as fh, tempfile.TemporaryDirectory() as tmp:
        w = csv.DictWriter(fh, COLS)
        if not old and manifest.stat().st_size == 0:
            w.writeheader()
        for n, (eid, at, subj, store) in enumerate(todo, 1):
            row = dict(eid=eid, received=at, subject_date=subject_date(subj), store=Path(store).name,
                       att="", saved="", bytes="", sha256="")
            got = []
            try:
                item = ns.GetItemFromID(eid, stores[store])
                for att in item.Attachments:
                    name = re.sub(r"[^\w.() -]", "_", att.FileName)
                    if not FILE.search(name):
                        continue
                    t = Path(tmp) / f"x{Path(name).suffix.lower()}"
                    att.SaveAsFile(str(t))
                    h, why = hashlib.sha256(t.read_bytes()).hexdigest(), problem(t)
                    r = row | dict(att=name, bytes=t.stat().st_size, sha256=h)
                    if why:
                        r["status"] = why
                    elif h in hashes:
                        r["status"] = "duplicate"
                    else:
                        day = row["subject_date"] or at[:10]
                        dest = OUT / day[:4] / f"{day}__{name}"
                        if dest.exists():
                            dest = dest.with_name(f"{dest.stem}_{h[:8]}{dest.suffix}")
                        dest.parent.mkdir(exist_ok=True)
                        dest.write_bytes(t.read_bytes())
                        hashes.add(h)
                        r |= dict(status="saved", saved=str(dest.relative_to(OUT)))
                    t.unlink()
                    got.append(r)
                got = got or [row | dict(status="no spreadsheet attached")]
            except Exception as e:
                got = [row | dict(status="error")]
                print("  error:", type(e).__name__, str(e)[:120], flush=True)
            for r in got:
                w.writerow(r)
                count[r["status"]] = count.get(r["status"], 0) + 1
            fh.flush()
            if n % 200 == 0:
                print(f"  {n}/{len(todo)} (up to {at[:10]})", count, flush=True)
    print("finished", count)


if __name__ == "__main__":
    main()
