"""
Portfolio agent: what a question asks for. Words only; it never sees a number from the settlement.

The usual words are read here, by code. A word that can mean two things ("losses", "price", "load") is
decided by the other words of the question, then by the question before it; with neither, the person is asked.
"""
import re
from datetime import date

ZONES = ("Houston", "North", "South", "West")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
          r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")

# key -> what the person sees, and the words that always mean it. Longer words are tried first.
FIGURES: dict[str, tuple[str, tuple[str, ...]]] = {
    "buying_rate": ("Average buying rate, all-in", (
        "average buying rate", "average buying price", "average buying cost", "buying rate", "buying price", "all in rate",
        "all in price", "all in cost", "average cost", "pay per mwh", "paid per mwh", "cost per mwh")),
    "metered_load": ("Net metered load", (
        "net metered load", "metered load", "net load", "load before losses", "load without losses", "load at the meter")),
    "load_total": ("Load with losses and UFE", (
        "load with losses and ufe", "load with losses", "load after losses", "load including losses", "load total", "total load")),
    "energy_losses": ("Total losses (energy)", (
        "total losses (energy)", "total losses", "energy losses", "losses of energy", "line losses", "losses (energy)")),
    "excess": ("Excess", ("excess volume", "excess amount", "excess")),
    "deficiency": ("Deficiency", ("deficiency volume", "deficiency amount", "deficiency", "deficit")),
    "resettlement": ("Resettlement", ("resettlement volume", "resettlement amount", "resettlement")),
    "resettlement_charges": ("Resettlement with charges", ("resettlement with charges", "resettlement including charges")),
    "shared_charges": ("Shared charges", ("shared charges on our deals", "shared charges")),
    "credit_fee": ("Credit fee", ("credit fee", "credit fees")),
    "sleeve_fees": ("Sleeve fees", ("sleeve fees", "sleeve fee")),
    "day_ahead": ("Day-ahead trades with sleeve fees", (
        "day ahead trades with sleeve fees", "day ahead trades", "day ahead purchases", "day ahead deals", "day ahead price",
        "day ahead")),
    "blocks": ("Blocks", ("block deals", "block trades", "block price", "blocks", "block")),
    "total_cost": ("Total supply cost", (
        "total supply cost", "supply cost", "total cost", "cost of supply", "cost of power", "power cost")),
    "price_lz": ("Real-time price, load zones", ("real time lz price", "real time price lz", "lz price", "price lz", "real time price")),
    "price_hb": ("Real-time price, hubs", ("real time hub price", "real time price hub", "hub price", "price hub")),
}
BY_ZONE = ("excess", "deficiency", "price_lz", "price_hb")
ENERGY = {"metered_load", "load_total", "energy_losses"}
# formulas that already have a figure of their own above
COVERED = {"Net metered load": "metered_load", "Load before losses": "metered_load", "Load total": "load_total",
           "Total losses": "energy_losses", "Shared charges": "shared_charges", "Credit fee": "credit_fee",
           "Sleeve fees": "sleeve_fees"}

_SAME = (  # other spellings of the same word
    (r"\bmeterd\b|\bmetred\b|\bmeter\b", "metered"), (r"\bavg\b|\bavrage\b", "average"),
    (r"\bloss\b|\bloses\b|\blosess\b|\blost\b|\blose\b|\blosing\b", "losses"),
    (r"\bday[- ]?ahead\b|\bdam\b", "day ahead"), (r"\breal[- ]?time\b|\brtm\b|\brt\b", "real time"),
    (r"\bload zones?\b|\blz\b|\bzones?\b", "lz"), (r"\bhubs?\b|\bhb\b", "hub"), (r"\bprices\b", "price"), (r"\bloads\b", "load"),
    (r"\bunaccounted[- ]for[- ]energy\b", "ufe"), (r"\ball[- ]in\b", "all in"), (r"\bmwhs\b", "mwh"),
    (r"\bdeficien\w+\b|\bdeficent\b", "deficiency"), (r"\bre-?settlements?\b", "resettlement"))
_FILLER = set("""a about and also all amount at average be can could cost costs did do does energy for from get give got had has have
how i in is it itself many me month monthly much mwh number numbers of on our out over paid pay per percent percentage please rate
run show tell that the their then there these this those to total up us value volume was we were what whats which with you your
s ok so ercot settlement figure figures dollars hey hi agent know want need whole full ? % $""".split())
_ENERGY_WORDS = r"\bmwh\b|\bload\b|\bline\b|\bmetered\b|\benergy\b|\bdistribution\b|\btransmission\b|\bufe\b|\bpercent\w*|%"
_MONEY_WORDS = r"\bmoney\b|\bdollars?\b|\$|\bdeals?\b|\btrades?\b|\btrading\b|\bhedg\w+|\bfinancial\w*|\bcustomers?\b|\busd\b"
_PROFIT = r"\bprofit\w*(?: (?:or|and|&) losses)?|\bmargins?\b|\bp ?[&/]? ?l\b|\bpnl\b|\brevenues?\b|\bearn\w*|\bma[dk]e money\b"


def _plain(question: str) -> str:
    q = question.lower().replace("’", "'").replace("‘", "'")
    for pattern, word in _SAME:
        q = re.sub(pattern, word, q)
    return " ".join(q.split())


def read_time(question: str, today: date) -> dict:
    """Month, year and anything shorter or longer than one month -> {months, year, part_of_month, rest}."""
    q = " ".join(question.lower().replace("’", "'").replace("‘", "'").split())
    found: list[tuple[int | None, int]] = []
    part = False

    def take(pattern: str, use) -> None:
        nonlocal q
        q = re.sub(pattern, lambda m: use(m) or " ", q)

    def named(m) -> str | None:
        nonlocal part
        month, mark, n = MONTHS.index(m[1][:3]) + 1, m[2] or "", m[3]
        before = q[:m.start()].split()[-1:] or [""]
        if m[1] in ("may", "mar") and not n and before[0] not in ("in", "for", "of", "and", "during", "about", "to"):
            return m[0]  # "may I ask"
        year = None
        if n and len(n) == 4:
            year = int(n)
        elif n and ("'" in mark or (20 <= int(n) <= today.year % 100 and before[0] != "on")):
            year = 2000 + int(n)  # Jul'21, July 21
        elif n:
            part = True  # July 5
        found.append((year, month))
        return None

    def iso(m) -> None:
        found.append((int(m["y"]), int(m["m"])))

    def day(m) -> None:
        nonlocal part
        part = True

    take(r"\b20\d\d-\d\d-\d\d\b|\b\d{1,2}/\d{1,2}(?:/\d{2,4})\b", day)
    take(r"\b(?P<y>20\d\d)-(?P<m>0[1-9]|1[0-2])\b", iso)
    take(r"\b(?P<m>0?[1-9]|1[0-2])/(?P<y>20\d\d)\b", iso)

    def with_day(m) -> str:
        day(m)
        return f" {m['a'] or m['b']} {m['y'] or ''} "
    take(rf"\b{_MONTH.replace('(', '(?P<a>', 1)} \d{{1,2}}(?:st|nd|rd|th)\b,?(?P<y> 20\d\d)?|"
         rf"\b\d{{1,2}}(?:st|nd|rd|th)? (?:of )?{_MONTH.replace('(', '(?P<b>', 1)}\b(?! ?\d{{1,2}}\b)",
         with_day)
    take(rf"\b{_MONTH}\b(?:([\s'.,-]*)(20\d\d|\d\d?)\b(?!\s*(?:mwh|mw|deals)))?", named)
    for words, back in ((r"\blast month\b|\bprevious month\b", 1), (r"\bthis month\b|\bcurrent month\b", 0)):
        def relative(m, back=back) -> None:
            n = today.year * 12 + today.month - 1 - back
            found.append((n // 12, n % 12 + 1))
        take(words, relative)
    years: list[int] = []
    take(r"\b(20\d\d)\b", lambda m: years.append(int(m[1])))
    if re.search(r"\b(today|yesterday|tomorrow|weeks?|weekly|daily|hours?|hourly|interval)\b|\bday\b(?![- ]?ahead)|\bdays\b", q):
        part = True
    if len(found) == 1 and found[0][0] is None and len(years) == 1:
        found = [(years[0], found[0][1])]  # "July of 2021"
    return {"months": list(dict.fromkeys(found)), "year": years[0] if years and not found else None,
            "part_of_month": part, "rest": q}


def _ask(text: str, *options: tuple[str, str]) -> dict:
    return {"text": text, "options": [{"label": a, "word": b} for a, b in options]}


def read_figures(rest: str, formulas: list[str], before: dict | None = None) -> dict:
    """The question without its month and run -> {figures, profit, ask, unknown}.

    `ask` holds the word that can mean two things and the choices; `unknown` the words nobody taught us."""
    before = before or {}
    earlier: list[str] = before.get("figures") or []
    q = _plain(rest)
    whole = q
    out: list[str] = []
    profit = False

    def cut(pattern: str) -> bool:
        nonlocal q
        q, n = re.subn(pattern, " | ", q)
        return bool(n)

    if cut(_PROFIT):
        profit = True
    phrases = [(w, key) for key, (_, words) in FIGURES.items() for w in words]
    phrases += [(_plain(n), COVERED.get(n, f"formula:{n}")) for n in formulas]
    q = re.sub(r"\b(?:of|on|to) (?:our |the |total )?load\b", " mwh ", q) if "losses" in q else q  # "losses as % of load"
    place: dict[str, int] = {}  # so the answer follows the order of the question
    for words, key in sorted(dict(phrases).items(), key=lambda p: -len(p[0])):
        if cut(rf"(?<!\w){re.escape(words)}(?!\w)") and key not in out:
            out.append(key)
            place[key] = whole.find(words)

    zones = [z for z in ZONES if cut(rf"\b{z.lower()}\b")]
    has = lambda w: re.search(rf"\b{w}\b", q) is not None  # noqa: E731
    ask = None

    if has("losses"):
        energy, money = re.search(_ENERGY_WORDS, whole), re.search(_MONEY_WORDS, whole)
        if not energy and not money and not profit:
            energy = bool(ENERGY & set(earlier))  # an earlier profit question settles nothing: ask
        if profit or (money and not energy):
            profit = True
            cut(r"\blosses\b")
        elif energy and not money:
            out.append("energy_losses")
            cut(r"\blosses\b")
        else:
            ask = {"word": "losses", **_ask("Which losses do you mean", ("Energy losses (MWh)", "energy losses"),
                                             ("Profit or loss ($)", "profit"))}
    if has("price"):
        if {"day_ahead", "blocks", "buying_rate", "price_lz", "price_hb"} & set(out):
            cut(r"\bprice\b")
        elif has("hub"):
            out.append("price_hb")
            cut(r"\bprice\b|\bhub\b")
        elif has("lz") or has("real time"):
            out.append("price_lz")
            cut(r"\bprice\b|\blz\b|\breal time\b")
        elif zones:
            ask = ask or {"word": "price", **_ask("Which price do you mean", ("Real-time price, load zone", "real time lz price"),
                                                   ("Real-time price, hub", "real time hub price"))}
        else:
            ask = ask or {"word": "price", **_ask("Which price do you mean", ("Average buying rate, all-in", "average buying rate"),
                                                   ("Real-time price", "real time price"))}
    if "price_lz" in out and has("hub"):  # "real-time price at the Houston hub"
        out[out.index("price_lz")] = "price_hb"
    if has("load"):
        if zones and not out:
            out.append("load_total")
            cut(r"\bload\b")
        elif out and not ENERGY & set(out) - {"energy_losses"} and set(out) != {"energy_losses"}:
            cut(r"\bload\b")  # "how much load was in excess"
        else:
            ask = ask or {"word": "load", **_ask("Which load do you mean", ("Before losses (net metered load)", "net metered load"),
                                                  ("With losses and UFE", "total load"))}
    if not out and not ask and not profit and earlier:  # "and June?", "and Houston?"
        bases = [k.split("@")[0] for k in earlier]
        leftover = set(re.findall(r"[a-z]+|[%$?]", q)) - _FILLER - {"lz", "hub"}
        if not leftover and not zones:
            out = list(earlier)
        elif not leftover and any(k in BY_ZONE or k == "load_total" for k in bases):
            out = list(dict.fromkeys(k for k in bases if k in BY_ZONE or k == "load_total"))
    place.setdefault("energy_losses", whole.find("losses"))
    for k in ("price_lz", "price_hb"):
        place.setdefault(k, whole.find("price"))
    out.sort(key=lambda k: place.get(k, len(whole)))
    if zones and any(k in BY_ZONE or k == "load_total" for k in out):
        out = [x for k in out for x in ([f"{k}@{z}" for z in zones] if k in BY_ZONE or k == "load_total" else [k])]
        zones = []
    if ask:
        cut(rf"\b{ask['word']}\b")
    unknown = [w for w in re.findall(r"[a-z][a-z'-]*", q) if w not in _FILLER | {"lz", "hub", "real", "time"}]
    return {"figures": list(dict.fromkeys(out)), "profit": profit, "ask": ask,
            "unknown": list(dict.fromkeys([*(z.lower() for z in zones), *unknown]))}


def with_word(question: str, word: str, meant: str) -> str:
    """The same question with the unclear word replaced by the one picked."""
    spellings = {"losses": r"losses|losess|loses|losing|loss|lost|lose", "price": r"prices?", "load": r"loads?"}[word]
    # the bare word, not the one inside a figure's own name
    names = "|".join(re.escape(w) for _, words in FIGURES.values() for w in sorted(words, key=len, reverse=True) if word in w and w != word)
    return re.sub(rf"\b(?:{names})\b|\b({spellings})\b", lambda m: meant if m[1] else m[0], question, flags=re.I)
