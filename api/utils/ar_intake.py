"""AR sheet intake: profile an upload, propose a mapping, detect drift.

Pure functions, no database. The router saves an approved mapping per
tenant + layout fingerprint; next upload with the same fingerprint applies
it without asking, and a changed layout only asks about what changed.

A mapping proposal is evidence-based: header words AND the shape of the
values have to agree. Identity fields (ESIID, customer id) are decided by
shape first, because a wrong key is the one mistake that corrupts data
(duplicates, merged accounts) rather than just leaving a field blank.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Canonical AR fields
# ---------------------------------------------------------------------------

# field -> (label, header patterns, value shapes that fit)
AR_FIELDS: dict[str, tuple[str, list[str], set[str]]] = {
    "esiid": ("ESIID / premise id", [r"premise", r"esi ?id", r"esiid", r"service point", r"meter id"], {"esiid"}),
    "account_number": ("Billing customer / account id",
                       [r"cust(omer)? ?(id|no|number|#)", r"acc(oun)?t ?(id|no|number|#)?$", r"account"],
                       {"id_numeric", "id_alnum"}),
    "customer_name": ("Company / customer name",
                      [r"company", r"business name", r"customer name", r"cust name", r"^name$", r"account name"],
                      {"text"}),
    "first_name": ("First name", [r"first ?name", r"^first$", r"fname"], {"text", "empty"}),
    "last_name": ("Last name", [r"last ?name", r"^last$", r"lname", r"surname"], {"text", "empty"}),
    "customer_status": ("Customer status (active/inactive)", [r"(customer|cust|account|acct) ?status", r"^status$"],
                        {"code", "text"}),
    "invoice_total": ("Total invoiced", [r"total inv", r"inv(oice)? amount", r"total billed"], {"money"}),
    "last_payment_amount": ("Last payment amount", [r"last pay(ment)? amount", r"last pay amt"], {"money"}),
    "last_payment_date": ("Last payment date", [r"last pay(ment)? date"], {"date"}),
    "debit_adj": ("Debit adjustments", [r"debit adj"], {"money"}),
    "credit_adj": ("Credit adjustments", [r"credit adj"], {"money"}),
    "pay_term": ("Payment terms (days)", [r"pay ?term", r"terms?$"], {"int"}),
    "usage_balance": ("Total due", [r"total due", r"balance due", r"amount due", r"total balance", r"^balance$",
                                     r"outstanding"], {"money"}),
    "current_due": ("Current (not yet late)", [r"current due", r"^current$"], {"money"}),
    "aging_0_10": ("Aging 0–10 days", [r"^0.?10", r"0.?10 ?days"], {"money"}),
    "aging_11_30": ("Aging 11–30", [r"11.?30"], {"money"}),
    "aging_1_30": ("Aging 1–30", [r"^1.?30", r"^0.?30", r"1.?30 ?days"], {"money"}),
    "aging_31_60": ("Aging 31–60", [r"31.?60"], {"money"}),
    "aging_61_90": ("Aging 61–90", [r"61.?90"], {"money"}),
    "aging_91_120": ("Aging 91–120", [r"91.?120"], {"money"}),
    "aging_90_plus": ("Aging 90+", [r"(over|more than|>|\+) ?9[01]\b", r"9[01] ?\+", r"9[01] ?(plus|(and|&) ?(over|above|older))"], {"money"}),
    "aging_121_150": ("Aging 121–150", [r"121.?150"], {"money"}),
    "aging_151_180": ("Aging 151–180", [r"151.?180"], {"money"}),
    "aging_180_plus": ("Aging 180+", [r"(over|more than|>|\+) ?18[01]\b", r"18[01] ?\+", r"18[01] ?(plus|(and|&) ?(over|above|older))"], {"money"}),
    "days_overdue": ("Days past due", [r"days? (past|over) ?due", r"\bdpd\b", r"days late", r"past due days",
                                       r"days overdue"], {"int"}),
    "due_date": ("Due date", [r"due date"], {"date"}),
    "broker_name": ("Broker / agent", [r"agent", r"broker", r"channel partner"], {"text", "code"}),
    "csr": ("Assigned CSR / collector", [r"^csr", r"collector", r"assigned to", r"owner"], {"text", "code"}),
    "risk_flag": ("Risk flag", [r"risk", r"^flag"], {"text", "code", "empty"}),
    "category": ("Collections category", [r"categor", r"bucket", r"disposition"], {"text", "code"}),
    "remarks": ("Remarks / notes", [r"remark", r"notes?$", r"comment"], {"text", "empty"}),
    "autopay": ("On autopay", [r"auto ?pay", r"ach (enrolled|flag)", r"recurring"], {"code", "text"}),
    "customer_email": ("Email", [r"e-?mail"], {"email"}),
    "customer_phone": ("Phone", [r"phone", r"mobile", r"cell", r"tel"], {"phone"}),
    "premise_address": ("Service address", [r"address", r"addr", r"street"], {"text"}),
    "etf_amount": ("ETF amount", [r"\betf\b", r"early term"], {"money"}),
    "track": ("Track (active/inactive)", [r"^track$"], {"code", "text"}),
    "stage": ("Stage", [r"^stage$"], {"code", "text"}),
}

AGING_FIELDS = [f for f in AR_FIELDS if f.startswith("aging_")]
OPEN_ENDED_AGING = {"aging_90_plus", "aging_180_plus"}
IDENTITY_FIELDS = ("esiid", "account_number")
UNIQUE_FIELDS = {f for f in AR_FIELDS if f not in ("customer_name", "remarks")}

# ---------------------------------------------------------------------------
# Value shapes
# ---------------------------------------------------------------------------

_DATE_RX = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}( \d{1,2}:\d{2}(:\d{2})?)?$")
_MONEY_RX = re.compile(r"^\(?-?\$?\s*-?[\d,]*\.\d{1,2}\)?$|^\(?-?\$\s*[\d,]+\)?$")
_EMAIL_RX = re.compile(r"^[\w.+'-]+@[\w-]+(\.[\w-]+)+$")
_PHONE_RX = re.compile(r"^(\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}$")


def _blank(v) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and v != v:
        return True
    return str(v).strip().lower() in ("", "nan", "nat", "none", "null", "-")


def shape(v) -> str:
    """Coarse shape of one cell. Never returns the value itself."""
    if _blank(v):
        return "empty"
    if isinstance(v, (dt.date, dt.datetime)):
        return "date"
    if isinstance(v, bool):
        return "code"
    if isinstance(v, int):
        v = str(v)
    if isinstance(v, float):
        if v.is_integer():
            v = str(int(v))
        else:
            return "money"
    s = str(v).strip()
    digits = re.sub(r"\D", "", s)
    if re.fullmatch(r"\d+", s):
        if len(s) in (17, 22) or (len(s) >= 15 and s.startswith("1")):
            return "esiid"
        if len(s) >= 7:
            return "id_numeric"
        return "int"
    if _EMAIL_RX.match(s):
        return "email"
    if _PHONE_RX.match(s) and len(digits) in (10, 11):
        return "phone"
    if _DATE_RX.match(s):
        return "date"
    if _MONEY_RX.match(s.replace(" ", "")):
        return "money"
    if re.fullmatch(r"-?\d+\.\d+", s):
        return "money"
    if re.fullmatch(r"[A-Za-z]{1,4}\d{4,}|\d{4,}[A-Za-z]{1,4}", s):
        return "id_alnum"
    if len(s) <= 4 and re.fullmatch(r"[A-Za-z]+", s):
        return "code"
    return "text"


# A column whose values are all whole numbers fits money too (0, 125, ...).
_COMPATIBLE = {
    "money": {"money", "int"},
    "int": {"int"},
    "id_numeric": {"id_numeric", "int"},
    "esiid": {"esiid"},
    "text": {"text", "code", "id_alnum"},
    "code": {"code", "text"},
}


# ---------------------------------------------------------------------------
# Profiling
# ---------------------------------------------------------------------------

@dataclass
class ColumnProfile:
    name: str
    index: int
    shapes: dict[str, float]          # shape -> share of non-empty cells
    filled: float                     # share of rows not empty
    distinct: int
    top_codes: list[tuple[str, int]] = field(default_factory=list)  # short enum values only

    @property
    def main_shape(self) -> str:
        return max(self.shapes, key=self.shapes.get) if self.shapes else "empty"

    def fits(self, wanted: set[str]) -> float:
        """Share of non-empty cells whose shape fits one of `wanted`."""
        if not self.shapes:
            return 1.0 if "empty" in wanted else 0.0
        ok = set()
        for w in wanted:
            ok |= _COMPATIBLE.get(w, {w})
        return sum(v for k, v in self.shapes.items() if k in ok)


def norm_header(h) -> str:
    s = "" if _blank(h) else str(h)
    s = re.sub(r"[_\s]+", " ", s.replace("\n", " ")).strip().lower()
    return s


def find_header_row(rows: list[list], scan: int = 25) -> int | None:
    """Index of the first row that looks like column headers."""
    for i, row in enumerate(rows[:scan]):
        cells = [c for c in row if not _blank(c)]
        if len(cells) < 4:
            continue
        texty = sum(1 for c in cells if shape(c) in ("text", "code"))
        if texty / len(cells) < 0.8:
            continue
        below = rows[i + 1:i + 6]
        if any(sum(1 for c in r if not _blank(c)) >= len(cells) // 2 for r in below):
            return i
    return None


_ENUM_SAFE = re.compile(r"^[A-Za-z][A-Za-z /&\-]{0,29}$")


def profile(headers: list, data: list[list]) -> list[ColumnProfile]:
    out = []
    n = max(len(data), 1)
    for ci, h in enumerate(headers):
        vals = [r[ci] if ci < len(r) else None for r in data]
        shapes = Counter(shape(v) for v in vals)
        empty = shapes.pop("empty", 0)
        nonempty = sum(shapes.values())
        texts = Counter(str(v).strip() for v in vals if not _blank(v))
        top = []
        # Enum-like columns (category, status): few distinct short values.
        if nonempty and len(texts) <= 25 and all(_ENUM_SAFE.match(t) for t in texts):
            top = texts.most_common(25)
        out.append(ColumnProfile(
            name=str(h).strip() if not _blank(h) else f"(column {ci + 1})",
            index=ci,
            shapes={k: v / nonempty for k, v in shapes.items()} if nonempty else {},
            filled=(n - empty) / n,
            distinct=len(texts),
            top_codes=top,
        ))
    return out


def fingerprint(headers: list) -> str:
    """Stable id of a layout: the set of normalized header names."""
    names = sorted(norm_header(h) for h in headers if not _blank(h))
    return hashlib.sha1("|".join(names).encode()).hexdigest()[:16]


def match_layout(headers: list, known: dict[str, list]) -> tuple[str | None, float]:
    """Closest saved layout by header overlap (Jaccard of normalized names).

    Weekly sheets often gain a stray hand-typed column ("please call", "DNP
    fee") or lose one; that is the same layout with drift, not a new one.
    Returns (fingerprint, similarity); callers treat >= 0.8 as a match.
    """
    cur = {norm_header(h) for h in headers if not _blank(h)}
    best, score = None, 0.0
    for fp, hs in known.items():
        other = {norm_header(h) for h in hs if not _blank(h)}
        if not cur or not other:
            continue
        s = len(cur & other) / len(cur | other)
        if s > score:
            best, score = fp, s
    return best, round(score, 3)


# ---------------------------------------------------------------------------
# Mapping proposal
# ---------------------------------------------------------------------------

@dataclass
class Proposal:
    column: str
    field: str            # "skip" when nothing fits
    confidence: float     # 0..1
    evidence: str


def _header_score(header: str, patterns: list[str]) -> float:
    for i, p in enumerate(patterns):
        if re.search(p, header):
            return 1.0 if i == 0 else 0.85
    return 0.0


def propose_mapping(profiles: list[ColumnProfile]) -> list[Proposal]:
    """One proposal per column. Each unique field goes to its best column."""
    cands: list[tuple[float, int, str, str]] = []
    for p in profiles:
        h = norm_header(p.name)
        for f, (_label, pats, shapes) in AR_FIELDS.items():
            hs = _header_score(h, pats)
            fit = p.fits(shapes) if p.filled > 0 else (0.5 if "empty" in shapes else 0.3)
            if f in IDENTITY_FIELDS or f == "customer_email" or f == "customer_phone":
                # Identity: shape decides. A header alone is not enough.
                if fit < 0.6:
                    continue
                score = 0.55 * fit + 0.45 * hs if hs else (0.6 * fit if f == "esiid" else 0.0)
            else:
                if not hs:
                    continue
                score = 0.6 * hs + 0.4 * fit
            if score < 0.45:
                continue
            ev = []
            if hs:
                ev.append("header matches")
            ev.append(f"{int(fit * 100)}% of values look like {'/'.join(sorted(shapes))}")
            cands.append((score, p.index, f, "; ".join(ev)))

    cands.sort(key=lambda c: -c[0])
    taken_col: dict[int, Proposal] = {}
    taken_field: set[str] = set()
    for score, ci, f, ev in cands:
        if ci in taken_col:
            continue
        if f in UNIQUE_FIELDS and f in taken_field:
            continue
        taken_col[ci] = Proposal(profiles[ci].name, f, round(min(score, 1.0), 2), ev)
        taken_field.add(f)

    out = []
    for p in profiles:
        out.append(taken_col.get(p.index) or Proposal(p.name, "skip", 0.0, "no field fits"))
    return out


def mapping_warnings(proposals: list[Proposal], profiles: list[ColumnProfile]) -> list[str]:
    """Things a person must look at before approving."""
    w = []
    fields = {p.field for p in proposals}
    if "esiid" not in fields:
        w.append("No column looks like an ESIID (17 or 22 digits). Accounts can't be keyed reliably.")
    if "usage_balance" not in fields and not any(f in fields for f in AGING_FIELDS):
        w.append("No total-due or aging columns found.")
    if "days_overdue" not in fields and not any(f in fields for f in AGING_FIELDS):
        w.append("No days-past-due or aging columns: delinquency can't be measured.")
    by_name = {p.name: p for p in profiles}
    for pr in proposals:
        if pr.field == "skip":
            prof = by_name.get(pr.column)
            if prof and prof.main_shape == "esiid" and prof.filled > 0.5:
                w.append(f"Column '{pr.column}' looks like ESIIDs but is not mapped.")
        elif pr.confidence < 0.7:
            w.append(f"Low confidence: '{pr.column}' → {pr.field} ({pr.evidence}).")
    return w


def sheet_kind(proposals: list[Proposal]) -> str:
    """'ar' = keyable and measurable; 'partial' = usable with gaps;
    'not_ar' = no account key and no balance (e.g. a pricing sheet sent by mistake)."""
    f = {p.field for p in proposals if p.field != "skip"}
    has_key = bool(f & set(IDENTITY_FIELDS))
    has_money = "usage_balance" in f or bool(f & set(AGING_FIELDS))
    if not has_key and not has_money:
        return "not_ar"
    has_dpd = "days_overdue" in f or bool(f & set(AGING_FIELDS))
    return "ar" if ("esiid" in f and has_money and has_dpd) else "partial"


# ---------------------------------------------------------------------------
# Drift against a saved mapping
# ---------------------------------------------------------------------------

@dataclass
class Drift:
    missing: list[str]       # mapped columns no longer present
    new: list[str]           # columns not seen when the mapping was approved
    shape_changed: list[str] # mapped columns whose values no longer fit their field

    @property
    def clean(self) -> bool:
        return not (self.missing or self.new or self.shape_changed)


def drift(saved: dict[str, str], profiles: list[ColumnProfile]) -> Drift:
    """saved: {column header: field} as approved earlier (skips included)."""
    now = {norm_header(p.name): p for p in profiles}
    saved_n = {norm_header(k): v for k, v in saved.items()}
    missing = [k for k, v in saved_n.items() if v != "skip" and k not in now]
    new = [p.name for k, p in now.items() if k not in saved_n and p.filled > 0]
    changed = []
    for k, f in saved_n.items():
        if f in ("skip", None) or k not in now or f not in AR_FIELDS:
            continue
        p = now[k]
        if p.filled > 0.05 and p.fits(AR_FIELDS[f][2]) < 0.6:
            changed.append(p.name)
    return Drift(missing, new, changed)


# ---------------------------------------------------------------------------
# Reconciliation (dry run)
# ---------------------------------------------------------------------------

def _num(v) -> float | None:
    if _blank(v):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace("$", "").replace(",", "").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        x = float(s)
    except ValueError:
        return None
    return -x if neg else x


def reconcile(rows: list[dict]) -> dict:
    """rows: mapped rows {field: value}. Aggregate checks only."""
    keys = Counter(str(r.get("esiid") or "").strip() for r in rows)
    keys.pop("", None)
    dups = {k: c for k, c in keys.items() if c > 1}
    total = 0.0
    bucket_mismatch = 0
    unbucketed_rows = 0
    unbucketed_amount = 0.0
    for r in rows:
        t = _num(r.get("usage_balance"))
        total += t or 0.0
        parts = [_num(r.get(f)) for f in AGING_FIELDS + ["current_due"] if f in r]
        parts = [p for p in parts if p is not None]
        if t is None or not parts:
            continue
        gap = t - sum(parts)
        if abs(gap) <= 1.0:
            continue
        # Some layouts stop at e.g. 31-60 with no open-ended bucket: anything
        # older has no column. That is the layout, not bad data.
        if gap > 0 and not (OPEN_ENDED_AGING & r.keys()):
            unbucketed_rows += 1
            unbucketed_amount += gap
        else:
            bucket_mismatch += 1
    return {
        "rows": len(rows),
        "rows_without_esiid": sum(1 for r in rows if not str(r.get("esiid") or "").strip()),
        "distinct_esiids": len(keys),
        "duplicate_esiids": len(dups),
        "duplicate_rows": sum(dups.values()) - len(dups),
        "total_due": round(total, 2),
        "rows_where_buckets_dont_add_up": bucket_mismatch,
        "rows_older_than_last_bucket": unbucketed_rows,
        "amount_older_than_last_bucket": round(unbucketed_amount, 2),
    }


class UnsafeFile(ValueError):
    """Spreadsheet carries macros or embedded objects; never parse it."""


_OLE_MARKERS = (b"_VBA_PROJECT", b"Equation.3", b"Ole10Native")


def active_content(path: str) -> str | None:
    """Why a spreadsheet is unsafe (macros / embedded objects), or None.

    AR sheets are plain data. Malware in this channel ships as Office files
    with macros or Equation Editor objects, so anything carrying them is refused.
    """
    import zipfile

    if zipfile.is_zipfile(path):
        try:
            names = zipfile.ZipFile(path).namelist()
        except zipfile.BadZipFile:
            return "corrupt zip container"
        for n in names:
            if "vbaProject" in n or "activeX" in n or "oleObject" in n:
                return f"embedded part {n}"
        return None
    with open(path, "rb") as fh:
        blob = fh.read()
    for m in _OLE_MARKERS:
        if m in blob:
            return f"OLE marker {m.decode()}"
    return None


def read_sheet(path: str) -> tuple[list, list[list]] | None:
    """Headers and data rows of the first sheet that has a header row.

    Raises UnsafeFile for files with macros or embedded objects.
    """
    import pandas as pd

    if not path.lower().endswith(".csv"):
        why = active_content(path)
        if why:
            raise UnsafeFile(why)

    sheets = pd.read_excel(path, sheet_name=None, header=None, dtype=object) \
        if not path.lower().endswith(".csv") else {"csv": pd.read_csv(path, header=None, dtype=object)}
    for df in sheets.values():
        rows = df.values.tolist()
        hi = find_header_row(rows)
        if hi is None:
            continue
        headers = rows[hi]
        data = [r for r in rows[hi + 1:] if sum(1 for c in r if not _blank(c)) >= 3]
        return headers, data
    return None


# ---------------------------------------------------------------------------
# Track from a status column
# ---------------------------------------------------------------------------

# iSigma CUSTOMER STATUS codes seen in 2015-2021 weekly AR:
#   A  active (18,683 rows)   I  inactive (1,719)
#   G  in between: 57 A->G, 16 G->I, 2 G->A; avg 25 DPD and 53% still carry
#      current charges, so service is still on -> collected as ACTIVE.
_ACTIVE = {"A", "ACTIVE", "ACT", "G", "Y", "YES", "ON"}
_INACTIVE = {"I", "INACTIVE", "INACT", "IN", "D", "DROPPED", "DROP", "N", "NO", "OFF", "CLOSED", "FINAL"}


def status_to_track(value) -> str | None:
    """'ACTIVE' / 'INACTIVE' from a status or track cell; None if unknown."""
    if _blank(value):
        return None
    v = re.sub(r"[^A-Z]", "", str(value).upper())
    if v in _ACTIVE:
        return "ACTIVE"
    if v in _INACTIVE:
        return "INACTIVE"
    return None


def key_column_problem(mapping: dict[str, str], profiles: list[ColumnProfile]) -> str | None:
    """Why a saved mapping's key columns don't fit this file, or None.

    The live importer once had CUST ID saved as the ESIID: every account
    keyed on the wrong number. A saved mapping is only reused if the column
    it calls the ESIID actually holds ESIIDs.
    """
    by_name = {p.name: p for p in profiles}
    esiid_cols = [c for c, f in mapping.items() if f == "esiid"]
    if not esiid_cols:
        return "no column is mapped to the ESIID"
    for c in esiid_cols:
        p = by_name.get(c)
        if p is None:
            return f"saved ESIID column '{c}' is not in this file"
        if p.filled > 0 and p.fits({"esiid"}) < 0.6:
            return f"saved ESIID column '{c}' does not hold ESIIDs"
    return None


# ---------------------------------------------------------------------------
# Week of a sheet, from its file name
# ---------------------------------------------------------------------------

_MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def sheet_date(filename: str, today: dt.date | None = None) -> dt.date | None:
    """The date a weekly AR file describes, guessed from its name.

    Real names: 'Jul 18.xls', 'Juy 13.xls' (typo), 'May 1.xls',
    'AR 03-01-2021.xlsx'. Without a year, the year that puts the date
    nearest to `today` (the upload day) wins. None if nothing date-like.
    """
    import difflib

    today = today or dt.date.today()
    stem = re.sub(r"\.[a-z0-9]+$", "", (filename or "").lower())
    m = re.search(r"(20\d\d)[-_. ](\d{1,2})[-_. ](\d{1,2})", stem)
    if m:
        y, mo, d = map(int, m.groups())
        try:
            return dt.date(y, mo, d)
        except ValueError:
            pass
    m = re.search(r"(?<!\d)(\d{1,2})[-_. /](\d{1,2})[-_. /](\d{2,4})(?!\d)", stem)
    if m:
        mo, d, y = map(int, m.groups())
        y = y + 2000 if y < 100 else y
        try:
            return dt.date(y, mo, d)
        except ValueError:
            pass
    # A typo'd month ('Juy') can be close to two months: try each, and keep
    # the date nearest the upload day (weekly files arrive within days).
    best = None
    for word, num in re.findall(r"([a-z]{3,9})\.?\s*(\d{1,2})(?!\d)", stem):
        hits = difflib.get_close_matches(word[:3], _MONTHS, n=3, cutoff=0.6)
        for h in hits:
            for y in (today.year - 1, today.year, today.year + 1):
                try:
                    c = dt.date(y, _MONTHS.index(h) + 1, int(num))
                except ValueError:
                    continue
                if best is None or abs((c - today).days) < abs((best - today).days):
                    best = c
        if hits:
            break
    return best


# ---------------------------------------------------------------------------
# One normalized snapshot line per mapped row
# ---------------------------------------------------------------------------

_B0_30 = ("aging_0_10", "aging_11_30", "aging_1_30")
_B31_60 = ("aging_31_60",)
_B61_90 = ("aging_61_90",)
_B90P = ("aging_91_120", "aging_90_plus", "aging_121_150", "aging_151_180", "aging_180_plus")


def _bucket(row: dict, fields: tuple) -> float | None:
    present = [f for f in fields if f in row]
    if not present:
        return None   # layout has no such column: unknown, not zero
    return round(sum(_num(row[f]) or 0 for f in present), 2)


def _to_date(v) -> dt.date | None:
    if _blank(v):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y"):
        try:
            return dt.datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


def _text(v, limit: int) -> str | None:
    if _blank(v):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)   # ids read from old .xls come back as 20031.0
    return str(v).strip()[:limit]


def snapshot_line(row: dict) -> dict | None:
    """Normalize one mapped row ({field: raw value}) to a snapshot line.

    Aging columns of any layout fold into 0-30 / 31-60 / 61-90 / 90+.
    A bucket the layout has no column for stays None, never 0: iSigma
    sheets without a 61-90 column put everything over 30 days in 31-60,
    so there aging_31_60 means "31+" (aging_61_90 IS NULL tells them
    apart). total_due = current_due + the buckets on 99% of 2015-2021 lines.
    Status comes from 'customer_status' or 'track'. None without an ESIID.
    """
    from utils.customer_segment import classify

    esiid = _text(row.get("esiid"), 30)
    if not esiid:
        return None
    acct = _text(row.get("account_number"), 100) or esiid
    status_raw = row.get("customer_status", row.get("track"))
    name = _text(row.get("customer_name"), 255)
    first, last = row.get("first_name"), row.get("last_name")
    if not name:
        name = " ".join(str(x).strip() for x in (first, last) if not _blank(x))[:255] or None
    seg = classify(row.get("customer_name"), first, last)
    dpd = _num(row.get("days_overdue"))
    return {
        "account_number": acct,
        "esiid": esiid,
        "customer_name": name,
        "segment": seg.segment,
        "segment_confidence": seg.confidence,
        "status": _text(status_raw, 12),
        "track": status_to_track(status_raw),
        "total_due": _num(row.get("usage_balance")),
        "current_due": _num(row.get("current_due")),
        "aging_0_30": _bucket(row, _B0_30),
        "aging_31_60": _bucket(row, _B31_60),
        "aging_61_90": _bucket(row, _B61_90),
        "aging_90_plus": _bucket(row, _B90P),
        "days_overdue": int(dpd) if dpd is not None else None,
        "last_payment_date": _to_date(row.get("last_payment_date")),
        "last_payment_amount": _num(row.get("last_payment_amount")),
        "debit_adj": _num(row.get("debit_adj")),
        "credit_adj": _num(row.get("credit_adj")),
        "broker_name": _text(row.get("broker_name"), 255),
        "category": _text(row.get("category"), 60),
    }


def dedupe_lines(lines: list[dict]) -> list[dict]:
    """One line per (account, ESIID): a sheet that repeats a key keeps the
    row with the larger balance."""
    out: dict[tuple, dict] = {}
    for ln in lines:
        k = (ln["account_number"], ln["esiid"])
        if k not in out or (ln["total_due"] or 0) > (out[k]["total_due"] or 0):
            out[k] = ln
    return list(out.values())
