"""Read ICE Report Center PDFs (Futures Daily Market Report) into one CSV.

    python price_forecast/ice_pdf.py                 read every PDF, write the CSV, print checks
    python price_forecast/ice_pdf.py --folder PATH   read another folder
    python price_forecast/ice_pdf.py --file PDF --out CSV   read one PDF

A PDF may hold one contract (2026 downloads) or every contract (the 2016
all-in-one report). Contract months are written one way for both: May16 for
a month, May-06-16 for a day.

Values are placed by their position on the page, never by text order: plain
text extraction shifts settle prices onto the wrong contract month.
Nothing here touches a database.
"""
import argparse
import csv
import re
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

import fitz

FOLDER = Path(r"C:\Users\Amit\Desktop\NG_prices\ICE_ERCOT_PDFs")
OUT = Path(__file__).parent / "data" / "ice_settlements.csv"

# The eight contracts the heat rate workbook is built on.
HEAT_RATE_CODES = ["ERN", "NEB", "ERH", "HEB", "ERS", "SEB", "ERW", "WEB"]

COLS = ["open", "high", "low", "close", "price", "change", "volume", "oi",
        "oi_change", "efp", "efs", "block_volume", "spread_volume"]
HEADS = ["OPEN#", "HIGH", "LOW", "CLOSE#", "PRICE", "CHANGE", "TOTAL", "OI",
         "CHANGE", "EFP", "EFS", "BLOCK", "SPREAD"]
FIELDS = ["trade_date", "code", "contract_name", "contract", "delivery_start"] + COLS + ["file"]
CONTRACT = re.compile(r"^[A-Z][A-Za-z]{2}(-\d{1,2}-|-)?\d{2}$")


def number(text):
    t = text.replace(",", "")
    if t.startswith("(") and t.endswith(")"):
        t = "-" + t[1:-1]
    return float(t)


def month_name(text):
    """MAY-16 -> May16 and MAY-06-16 -> May-06-16, as the 2026 PDFs print them."""
    t = text[:3].capitalize() + text[3:]
    return t.replace("-", "") if t.count("-") == 1 else t


def delivery(text):
    fmt = "%b-%d-%y" if "-" in text else "%b%y"
    return datetime.strptime(text, fmt).date()


def lines(page):
    """Words grouped into printed rows, top to bottom, each left to right."""
    out = []
    for w in sorted(page.get_text("words"), key=lambda w: (w[1] + w[3]) / 2):
        y = (w[1] + w[3]) / 2
        if out and abs(out[-1][0] - y) < 3:
            out[-1][1].append(w)
        else:
            out.append((y, [w]))
    return [sorted(ws, key=lambda w: w[0]) for _, ws in out]


def column_starts(page):
    """Left edge of each of the 13 value headings, or None on a page without them."""
    words = page.get_text("words")
    top = min((w[1] for w in words if w[4] == "OPEN#"), default=None)
    if top is None:
        return None
    heads = sorted((w[0], w[4]) for w in words
                   if w[4] in HEADS and w[0] > 170 and abs(w[1] - top) < 8)
    return [x for x, _ in heads] if [t for _, t in heads] == HEADS else None


def read_pdf(path):
    rows, totals, names, problems = [], {}, {}, []
    trade, starts = None, None
    with fitz.open(path) as doc:
        for number_, page in enumerate(doc, 1):
            starts = column_starts(page) or starts
            for ws in lines(page):
                text = " ".join(w[4] for w in ws)
                if re.fullmatch(r"\d{1,2}-[A-Za-z]{3}-\d{4}", text):
                    day = datetime.strptime(text, "%d-%b-%Y").date()
                    if trade not in (None, day):
                        problems.append(f"page {number_}: a second report date, {day}")
                    trade = trade or day
                    continue
                m = re.match(r"^([A-Z0-9]{1,3})-(\D.*)", text)
                if m:
                    names.setdefault(m[1], m[2])
                    continue
                is_total = text.startswith("Totals for")
                is_row = len(ws) > 1 and re.fullmatch(r"[A-Z0-9]{1,3}", ws[0][4]) and CONTRACT.match(ws[1][4])
                if not (is_total or is_row):
                    if ws[0][4] in names:
                        problems.append(f"page {number_}: row not understood: {text[:80]}")
                    continue
                if not starts:
                    problems.append(f"page {number_}: column headings not found")
                    continue
                values = {}
                # The totals label ends with a colon: "Totals for ERN:"
                first = next((k + 1 for k, w in enumerate(ws) if w[4].endswith(":")), 3) if is_total else 2
                for w in ws[first:]:
                    # Volumes are right-aligned: a value belongs to the last
                    # heading that starts before the value ends.
                    i = sum(x < w[2] for x in starts) - 1
                    try:
                        v = number(w[4])
                    except ValueError:
                        problems.append(f"page {number_}: '{w[4]}' is not a number: {text[:80]}")
                        continue
                    if i < 0 or COLS[i] in values:
                        problems.append(f"page {number_}: unclear column for {w[4]}: {text[:80]}")
                        continue
                    values[COLS[i]] = v
                if is_total:
                    totals[" ".join(w[4] for w in ws[2:first]).rstrip(":")] = values
                else:
                    c = month_name(ws[1][4])
                    rows.append({"code": ws[0][4], "contract": c, "delivery_start": delivery(c), **values})
    if not (trade and names and rows):
        problems.append("date, contract name or prices not found")
    for r in rows:
        r.update(trade_date=trade, contract_name=names.get(r["code"]), file=Path(path).name)
    by_code = defaultdict(list)
    for r in rows:
        by_code[r["code"]].append(r)
    # Is every row there? ICE prints its own totals for each contract.
    for code in sorted(by_code.keys() | totals.keys()):
        mine = by_code[code]
        if code not in names:
            problems.append(f"{code}: contract name not found")
        if code not in totals:
            problems.append(f"{code}: ICE totals line not found")
        for c in COLS[6:]:
            got = sum(r.get(c, 0) for r in mine)
            if c in totals.get(code, {}) and abs(got - totals[code][c]) > 0.5:
                problems.append(f"{code}: {c} adds to {got:,.0f}, ICE prints {totals[code][c]:,.0f}")
        if len({r["contract"] for r in mine}) != len(mine):
            problems.append(f"{code}: a contract month appears twice")
    m = re.match(r"(\d{4}-\d\d-\d\d)_([A-Z0-9]{3})-", Path(path).name)
    if m and (m[1] != str(trade) or {m[2]} != set(by_code)):
        problems.append(f"file name says {m[1]} {m[2]}, the page says {trade} {', '.join(by_code)}")
    return rows, problems


def read_safely(path):
    try:
        return read_pdf(path)
    except Exception as e:  # one bad file must not stop the rest
        return [], [f"could not be read: {e}"]


def change_check(rows):
    """Price minus the previous report's price must equal the printed change."""
    price = {(r["code"], r["contract"], r["trade_date"]): r["price"] for r in rows if "price" in r}
    days = sorted({r["trade_date"] for r in rows})
    before = dict(zip(days[1:], days))
    good, bad = 0, []
    for r in rows:
        if "price" not in r or "change" not in r or r["trade_date"] not in before:
            continue
        old = price.get((r["code"], r["contract"], before[r["trade_date"]]))
        if old is None:
            continue
        if abs(r["price"] - old - r["change"]) < 0.011:
            good += 1
        else:
            bad.append((r["code"], r["contract"], r["trade_date"], old, r["price"], r["change"]))
    return good, bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--folder", type=Path, default=FOLDER)
    ap.add_argument("--file", type=Path, help="read this one PDF; needs --out")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    if a.file and not a.out:
        sys.exit("--file needs --out, so the main CSV is not replaced by one report")
    a.out = a.out or OUT
    files = [a.file] if a.file else sorted(a.folder.glob("*.pdf"))
    if not files:
        sys.exit(f"No PDFs in {a.folder}")
    rows, faults = [], 0
    with ProcessPoolExecutor(min(3, len(files))) as pool:
        results = list(pool.map(read_safely, files, chunksize=5))
    for f, (got, problems) in zip(files, results):
        rows += got
        for p in problems:
            faults += 1
            print(f"CHECK {f.name}: {p}")
    a.out.parent.mkdir(exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as h:
        w = csv.DictWriter(h, FIELDS)
        w.writeheader()
        w.writerows(rows)

    have = defaultdict(set)
    for r in rows:
        have[r["trade_date"]].add(r["code"])
    codes = set().union(*have.values())
    good, bad = change_check(rows)
    print(f"\n{len(files)} PDFs, {len(rows):,} rows, {len(codes)} contracts, {len(have)} dates -> {a.out}")
    print(f"Problems found while reading: {faults}")
    print(f"Price against the day before: {good:,} match ICE's printed change, {len(bad)} do not")
    for b in bad[:20]:
        print("  ", *b)
    for d in sorted(have):
        gaps = sorted(codes - have[d])
        print(f"{d}: {len(have[d])} contracts" + (f", missing {', '.join(gaps)}" if gaps else ""))
    gone = [c for c in HEAT_RATE_CODES if c not in codes]
    if gone:
        print("Heat rate contracts not in the folder at all:", ", ".join(gone))


if __name__ == "__main__":
    main()
