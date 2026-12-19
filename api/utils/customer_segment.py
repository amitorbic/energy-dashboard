"""Customer segment from the name on the account.

Rules only: cheap, explainable, the same answer every time. Each result
says which rule matched so a person can check it. Names no rule covers come
back as "other" with confidence 0; an LLM pass can handle those later and
its answer should be cached per normalized name.

Residential is detected from the shape of the name (a person, no business
words) or from first/last name columns with no company name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Most specific first: the first segment with a hit wins.
SEGMENT_RULES: list[tuple[str, list[str]]] = [
    ("church_nonprofit", [
        r"church", r"ministr(y|ies)", r"temple", r"mosque", r"synagogue", r"chapel",
        r"baptist", r"methodist", r"lutheran", r"presbyterian", r"catholic", r"parish",
        r"gurdwara", r"fellowship", r"tabernacle", r"foundation", r"charit(y|ies|able)",
        r"non.?profit", r"vfw", r"american legion", r"masonic", r"lodge #?\d*",
    ]),
    ("school_daycare", [
        r"school", r"academy", r"daycare", r"day care", r"child ?care", r"learning cent(er|re)",
        r"montessori", r"preschool", r"kinder", r"tutoring", r"college", r"university", r"isd",
    ]),
    ("government", [
        r"city of", r"county", r"municipal", r"utility district", r"\bmud\b", r"water district",
        r"state of", r"police", r"fire (dept|department|station)", r"library",
    ]),
    ("medical", [
        r"medical", r"clinic", r"dental", r"dentist", r"orthodont[a-z]*", r"pediatric", r"physician",
        r"hospital", r"health ?care", r"pharmacy", r"rx\b", r"chiropract[a-z]*", r"therapy",
        r"rehab[a-z]*", r"urgent care", r"\bmd\b", r"\bdds\b", r"\bpa\b", r"veterinar[a-z]*", r"animal hospital",
        r"optometr[a-z]*", r"vision", r"dialysis", r"hospice", r"home health", r"nursing", r"assisted living",
        r"senior living", r"imaging", r"radiology", r"laborator(y|ies)", r"surgery", r"surgical",
    ]),
    ("restaurant_food", [
        r"restaurant", r"grill", r"cafe", r"café", r"diner", r"bistro", r"kitchen", r"pizza",
        r"pizzeria", r"taco", r"taqueria", r"burger", r"bbq", r"bar.?b.?q", r"barbe?cue", r"wings?",
        r"sushi", r"buffet", r"bakery", r"donuts?", r"doughnut", r"coffee", r"tea house", r"boba",
        r"cantina", r"tavern", r"\bpub\b", r"saloon", r"sports bar", r"bar & grill", r"bar and grill",
        r"brewery", r"brewing", r"winery", r"ice cream", r"yogurt", r"smoothie", r"juice",
        r"catering", r"deli", r"noodle", r"pho\b", r"chinese", r"mexican", r"thai", r"indian cuisine",
        r"cuisine", r"seafood", r"crawfish", r"steak ?house", r"chicken", r"subway", r"sonic",
        r"food", r"eatery", r"panaderia", r"tortiller[a-z]*", r"meat market", r"bakers",
    ]),
    ("apartments_property", [
        r"apartments?", r"\bapts?\b", r"villas?", r"condo(minium)?s?", r"townhomes?", r"lofts?",
        r"residences", r"property management", r"properties", r"property", r"realty",
        r"real estate", r"\bhoa\b", r"homeowners", r"owners assoc", r"association", r"manor",
        r"estates", r"housing", r"mobile home", r"rv park", r"\bmhp\b", r"duplex", r"fourplex",
        r"rentals?", r"leasing", r"landlord",
    ]),
    ("hospitality", [
        r"hotel", r"motel", r"\binn\b", r"suites", r"lodging", r"resort", r"bed and breakfast",
        r"b&b", r"event (hall|center|venue)", r"banquet", r"ballroom",
    ]),
    ("salon_spa_fitness", [
        r"salon", r"spa\b", r"barber", r"beauty", r"nails?", r"lash", r"brow", r"hair",
        r"tanning", r"\btan\b", r"massage", r"wax", r"tattoo", r"fitness", r"gym", r"yoga",
        r"pilates", r"crossfit", r"martial arts", r"karate", r"taekwondo", r"dance", r"cosmetolog[a-z]*",
    ]),
    ("auto", [
        r"auto", r"automotive", r"car wash", r"tire", r"collision", r"body shop", r"motors?",
        r"transmission", r"muffler", r"lube", r"oil change", r"mechanic", r"towing", r"wrecker",
        r"truck", r"trucking", r"dealership", r"garage",
    ]),
    ("retail", [
        r"store", r"shop", r"boutique", r"mart", r"market", r"grocery", r"supermarket",
        r"convenience", r"food mart", r"gas station", r"liquor", r"wine & spirits", r"smoke",
        r"vape", r"tobacco", r"jewel[a-z]*", r"florist", r"flowers", r"pawn", r"furniture",
        r"hardware", r"outlet", r"thrift", r"resale", r"dollar", r"cleaners", r"laundr(y|omat)",
        r"pet", r"feed", r"nursery", r"phones?", r"wireless", r"cellular", r"optical", r"mall",
    ]),
    ("industrial", [
        r"manufactur[a-z]*", r"mechanical", r"industr(y|ies|ial)", r"fabricat[a-z]*", r"machin(e|ing)", r"welding",
        r"steel", r"metal", r"plastics?", r"warehouse", r"storage", r"self storage",
        r"mini storage", r"distribution", r"logistics", r"freight", r"oil ?field", r"oil & gas",
        r"energy services", r"drilling", r"pipe", r"construction", r"contractors?",
        r"plumbing", r"electric(al)? (co|contractor|services)", r"hvac", r"roofing", r"concrete",
        r"paving", r"landscap[a-z]*", r"pool", r"farms?", r"ranch", r"irrigation", r"pump", r"well service",
        r"printing", r"sign(s|age)", r"lumber", r"supply", r"supplies", r"equipment",
    ]),
    ("office_professional", [
        r"law (firm|office)", r"attorneys?", r"legal", r"\bcpa\b", r"accounting", r"tax",
        r"insurance", r"agency", r"consult[a-z]*", r"engineering", r"architect[a-z]*", r"financial",
        r"bank", r"credit union", r"mortgage", r"title", r"staffing", r"marketing",
        r"technolog[a-z]*", r"software", r"solutions", r"services", r"office", r"group", r"partners",
        r"associates", r"enterprises?", r"investments?", r"holdings", r"company", r"\bco\b", r"\binc\b", r"\bllc\b", r"\bltd\b",
        r"\bcorp", r"\blp\b", r"\bpllc\b", r"\bpc\b", r"\bdba\b",
    ]),
]

# Words that mean "this is a business" even when no segment matched.
_BUSINESS_HINTS = re.compile(
    r"\b(inc|llc|ltd|corp|co|lp|llp|pllc|pc|dba|company|group|enterprises?|services|"
    r"&|and sons|trust|partners|holdings)\b",
    re.I,
)
_PERSON = re.compile(r"^[A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z]\.?)?(?:\s+[A-Za-z][A-Za-z'\-]+){1,2}$")
_PERSON_COMMA = re.compile(r"^[A-Za-z][A-Za-z'\-]+,\s*[A-Za-z][A-Za-z'\-]+(?:\s+[A-Za-z]\.?)?$")

_COMPILED = [(seg, re.compile(r"(?<![a-z])(?:" + "|".join(p) + r")(?:s|es)?(?![a-z])", re.I)) for seg, p in SEGMENT_RULES]

SEGMENTS = [s for s, _ in SEGMENT_RULES] + ["residential", "other"]

# Words generic enough to say "business" but not which kind.
_GENERIC = {"office_professional"}


@dataclass(frozen=True)
class Segment:
    segment: str
    confidence: float  # 0..1
    rule: str          # what matched, for a person to check


def normalize(name) -> str:
    if name is None or (isinstance(name, float) and name != name):
        return ""
    s = re.sub(r"\s+", " ", str(name).replace(" ", " ")).strip()
    return "" if s.lower() in ("nan", "none", "null", "-", ".") else s


def classify(company_name: str | None, first_name: str | None = None,
             last_name: str | None = None) -> Segment:
    name = normalize(company_name)
    first, last = normalize(first_name), normalize(last_name)

    if not name and (first or last):
        return Segment("residential", 0.9, "first/last name only, no company")
    if not name:
        return Segment("other", 0.0, "no name")

    generic_hit: Segment | None = None
    for seg, rx in _COMPILED:
        m = rx.search(name)
        if m:
            hit = Segment(seg, 0.85 if seg not in _GENERIC else 0.5, f"keyword '{m.group(0).strip()}'")
            if seg in _GENERIC:
                generic_hit = generic_hit or hit
                continue
            return hit
    if generic_hit:
        return generic_hit

    if not _BUSINESS_HINTS.search(name) and (_PERSON.match(name) or _PERSON_COMMA.match(name)):
        # Same name in the person columns is near-certain; otherwise a guess.
        same = first and last and first.lower() in name.lower() and last.lower() in name.lower()
        return Segment("residential", 0.85 if same else 0.6, "name looks like a person")

    return Segment("other", 0.0, "no rule matched")
