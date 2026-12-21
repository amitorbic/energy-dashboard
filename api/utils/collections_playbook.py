"""
Collections playbook engine — decides each open account's next step.

Pure rules, no database and no AI: the controller (controllers/collections_agent.py)
gathers the facts for an account and calls decide(). The result says what to do
next, through which channel, for whom, by when, and every reason behind it.
Nothing here sends anything; people work the queue and mark steps done.

Three layers, each meant to be read and changed by collections staff:

  STATE PROFILES  compliance per state (notice lead time, what Operations must
                  check before a disconnect). Texas ships first; another state
                  is one more entry in PROFILES. A state with no profile gets
                  FALLBACK, which never recommends a disconnect.
  PLAYBOOKS       the ordered protocol steps per track. Steps run in order and
                  are never skipped silently: a later step waits until the one
                  before it is done (or, if optional, skipped: by a person, or by
                  the daily run when it was not done in time, see lapsed()).
                  A promise to pay does not pause the steps or move the due
                  date. ACTIVE: it must fall before the DNP date. A later date
                  needs a payment plan with money now, or a manager's approval;
                  only those two can make the DNP wait (dnp_hold). INACTIVE:
                  any date, there is no DNP.
                  Billing disputes are not collections work: Operations handles
                  them. All collections knows is that a DNP waits meanwhile.
  RED FLAGS       what moves an account to the top. Residential: an autopay
                  bounce, or late without autopay.

Bump PLAYBOOK_VERSION whenever a rule changes, so stored decisions show which
rules made them.
"""

from __future__ import annotations

import re

from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Callable, Optional

PLAYBOOK_VERSION = "2026.12-12"

EMAIL, CALL, LETTER, HANDOFF, NONE = "EMAIL", "CALL", "LETTER", "HANDOFF", "NONE"
CUSTOMER, BROKER, OPERATIONS, MANAGER, NOBODY = (
    "CUSTOMER", "BROKER", "OPERATIONS", "MANAGER", "NONE",
)


# =============================================================================
# STATE PROFILES
# =============================================================================


@dataclass(frozen=True)
class StateProfile:
    code: str
    name: str
    regulator: str
    dnp_allowed: bool                 # may the playbook recommend a DNP review at all
    min_days_late_for_dnp: int        # earliest days late to send to DNP review
    dnp_notice_days: int              # notice → earliest disconnect
    dnp_min_balance: float            # below this, never recommend DNP
    contact_hours: str                # when calls to customers are allowed
    dnp_checklist: tuple[str, ...]    # Operations confirms these before disconnecting
    citations: tuple[str, ...]        # rule references, for the reviewer
    verified: bool = False            # True once compliance has signed off


PROFILES: dict[str, StateProfile] = {
    "TX": StateProfile(
        code="TX",
        name="Texas",
        regulator="PUCT",
        dnp_allowed=True,
        min_days_late_for_dnp=10,
        dnp_notice_days=10,
        dnp_min_balance=50.0,
        contact_hours="8 am – 9 pm customer local time",
        dnp_checklist=(
            "Disconnect notice was issued and the notice period has passed",
            "No critical-care or chronic-condition designation on the ESI ID",
            "No extreme-weather emergency in effect for the area",
            "Not a weekend, holiday, or the day before one",
            "No open billing review or active payment plan",
            "No payment received since the notice",
        ),
        citations=(
            "16 TAC §25.483 (disconnection of service)",
            "16 TAC §25.480 (bill payment and adjustments)",
            "Tex. Fin. Code ch. 392 (consumer debt collection, residential inactive)",
        ),
        verified=False,
    ),
}

FALLBACK = StateProfile(
    code="??",
    name="No compliance profile",
    regulator="—",
    dnp_allowed=False,
    min_days_late_for_dnp=10_000,
    dnp_notice_days=10_000,
    dnp_min_balance=float("inf"),
    contact_hours="8 am – 9 pm customer local time",
    dnp_checklist=("Compliance has not set up this state: disconnects are disabled",),
    citations=(),
)


def profile_for(state_code: Optional[str]) -> StateProfile:
    return PROFILES.get((state_code or "").strip().upper(), FALLBACK)


# =============================================================================
# FACTS — everything decide() looks at, gathered by the controller
# =============================================================================


@dataclass
class Facts:
    account_id: int
    track: str                         # ACTIVE | INACTIVE
    segment: str                       # from utils.customer_segment
    total_due: float
    days_late: int
    state_code: str = "TX"
    aging_61_plus: float = 0.0
    current_due: float = 0.0           # on the sheet but not late yet
    adjustments_due: float = 0.0       # debit minus credit adjustments on the sheet (late fees and the like)
    has_broker: bool = False
    has_email: bool = False
    has_phone: bool = False
    autopay: Optional[bool] = None     # None = no billing line, or an autopay code we don't know
    last_bounce_on: Optional[date] = None
    last_payment_on: Optional[date] = None
    is_disputed: bool = False          # Operations has the bill under review
    is_payment_plan: bool = False
    is_legal: bool = False
    is_dnp_active: bool = False
    dnp_notice_sent_on: Optional[date] = None
    dnp_eligible_after: Optional[date] = None
    pending_approval: Optional[str] = None   # action type waiting in the approval queue
    promise_to_pay_on: Optional[date] = None # latest promise made this episode
    promise_status: str = "OPEN"             # see PROMISE_* below
    promise_pay_now: float = 0.0             # first payment of a payment plan
    promise_made_on: Optional[date] = None
    steps_done: dict[str, date] = field(default_factory=dict)  # this episode only
    steps_skipped: tuple[str, ...] = ()      # the ones in steps_done that were skipped
    legal_claim: bool = False                # on a call or by email they mentioned a lawyer or bankruptcy; not checked yet
    no_calls: bool = False                   # asked us to stop calling
    no_written: bool = False                 # asked us to stop writing, from the email on record
    off_sheet: bool = False                  # on an earlier AR sheet but not on the latest one

    @property
    def residential(self) -> bool:
        return self.segment == "residential"


@dataclass
class Decision:
    step_key: str
    step_label: str
    channel: str
    recipient: str
    due_on: Optional[date]
    priority_score: int
    red_flag: bool
    reasons: list[str]
    holds: list[str]
    required: bool = True              # False = a person may skip it

    def as_dict(self) -> dict:
        return {
            "step_key": self.step_key,
            "step_label": self.step_label,
            "channel": self.channel,
            "recipient": self.recipient,
            "due_on": self.due_on.isoformat() if self.due_on else None,
            "priority_score": self.priority_score,
            "red_flag": self.red_flag,
            "reasons": self.reasons,
            "holds": self.holds,
            "required": self.required,
        }


# =============================================================================
# PLAYBOOKS
# =============================================================================


@dataclass(frozen=True)
class Step:
    key: str
    label: str
    channel: str
    recipient: str
    min_days_late: int                 # not before the account is this late
    gap_days: int                      # and not sooner than this after the previous step
    required: bool                     # required steps cannot be skipped
    applies: Callable[[Facts], bool] = lambda f: True
    why: str = ""
    last_day: Optional[int] = None     # optional steps only: not done by this many days late, it is passed over
    gap_from_written: bool = False     # count gap_days from the last email/letter done, not from a call in between


def _commercial_with_broker(f: Facts) -> bool:
    return f.has_broker and not f.residential


ACTIVE_STEPS: tuple[Step, ...] = (
    # Days are days past the bill's due date (company practice, 2026-12-18):
    # reminder in days 1-5, final reminder + broker on days 8-9, DNP from day 10.
    Step("A1_REMINDER", "Payment reminder email", EMAIL, CUSTOMER, 1, 0, True,
         why="First notice that the bill is past due (days 1-5)."),
    Step("A2_CALL", "Reminder call", CALL, CUSTOMER, 5, 3, False,
         why="Reach a person before the final reminder."),
    Step("A3_FINAL", "Final reminder before disconnect notice", EMAIL, CUSTOMER, 8, 2, True,
         why="Last warning before the account is eligible for a disconnect notice (days 8-9)."),
    Step("A4_BROKER", "Tell the broker the account is late", EMAIL, BROKER, 8, 0, False,
         applies=_commercial_with_broker,
         why="Goes with the final reminder (days 8-9); brokers often get the customer to pay."),
    Step("A5_DNP_REVIEW", "Send to DNP review (Operations)", HANDOFF, OPERATIONS, 10, 1, True,
         why="Day 10 and the protocol is done: eligible for the disconnect notice; Operations decides."),
)

# Inactive accounts: the customer has left and owes on the final bill. Days are days
# past the final bill's due date. Company timeline (2020 plan, adopted 2026-12-21):
# weeks 1-5 three calls a week on alternate days; a soft reminder in weeks 1 and 2;
# the broker in week 3; collection letters 1-3 at the end of weeks 3, 4 and 5, by
# email and by post; then the manager takes the account for the demand letter and the
# agent stops calling and writing. Final notice in week 7; 10 days later the manager
# decides on a collection agency or a write-off.
INACTIVE_CALL_DAYS = (3, 5, 7, 9, 11, 13, 15, 17, 19, 22, 24, 26, 29, 31, 33)
# Once this step is done (the third letter) the manager has the account: the agent no
# longer calls or writes to the customer, and does not draft answers to their emails.
INACTIVE_MANAGER_AFTER = "I4B_FINAL"


def _call_key(n: int) -> str:
    return "I2_CALL" if n == 1 else f"I2_CALL_{n:02d}"


def _inactive_calls(first: int, last: int) -> tuple[Step, ...]:
    out = []
    for n in range(first, last + 1):
        day = INACTIVE_CALL_DAYS[n - 1]
        week = (day - 1) // 7 + 1
        out.append(Step(_call_key(n), f"Collection call {n} of {len(INACTIVE_CALL_DAYS)} (week {week})",
                        CALL, CUSTOMER, day, 0, False, last_day=day + 1,
                        why="Three calls a week, every other day, until the third letter."))
    return tuple(out)


_POSTED = " Email it, and post a printed copy to the billing address."

INACTIVE_STEPS: tuple[Step, ...] = (
    Step("I1_NOTICE", "Soft reminder email", EMAIL, CUSTOMER, 2, 0, True,
         why="The final bill is past due: a soft reminder (days 2-15)."),
    *_inactive_calls(1, 3),
    Step("I1_AGAIN", "Soft reminder email again", EMAIL, CUSTOMER, 9, 5, False, last_day=14, gap_from_written=True,
         why="Week 2: no payment yet, so the soft reminder goes again. Skip it if the customer replied."),
    *_inactive_calls(4, 6),
    Step("I3_BROKER", "Ask the broker to get the customer to pay", EMAIL, BROKER, 15, 0, False,
         applies=_commercial_with_broker,
         why="Week 3: the broker may still be in touch with the customer."),
    *_inactive_calls(7, 9),
    Step("I4_SECOND", "Collection letter 1", EMAIL, CUSTOMER, 21, 0, True,
         why="End of week 3: first collection letter." + _POSTED),
    *_inactive_calls(10, 12),
    Step("I4_THIRD", "Collection letter 2", EMAIL, CUSTOMER, 28, 5, True, gap_from_written=True,
         why="End of week 4: second collection letter." + _POSTED),
    *_inactive_calls(13, 15),
    # The last letter comes before the demand letter, not after it (decided 2026-12-21).
    Step("I4B_FINAL", "Collection letter 3 (final reminder)", EMAIL, CUSTOMER, 35, 5, True, gap_from_written=True,
         why="End of week 5: the last letter before the demand letter." + _POSTED),
    Step("I5_DEMAND", "Demand letter (manager)", HANDOFF, MANAGER, 36, 1, True,
         why="Three letters went unpaid: the manager takes the account and sends the demand letter. "
             "From now on the agent does not call or write to this customer."),
    Step("I6_FINAL_NOTICE", "Final notice before a collection agency (manager)", EMAIL, CUSTOMER, 43, 7, True,
         why="Week 7, the demand letter went unanswered: the manager sends the final notice with the "
             "amount and a firm date to pay in full or agree a plan."),
    Step("I6_FINAL_REVIEW", "Collection agency or write-off (manager)", HANDOFF, MANAGER, 53, 10, True,
         why="10 days after the final notice with no payment and no plan: the manager decides."),
)

BOUNCE_STEP = Step(
    "RED_BOUNCE_CALL", "Call: payment bounced", CALL, CUSTOMER, 0, 0, True,
    why="A bounced payment needs a person on the phone the same day.",
)
FIND_CONTACT = Step(
    "FIND_CONTACT", "Find a contact (email or phone)", NONE, NOBODY, 0, 0, True,
    why="There is no email or phone for this customer; check the billing sheet or broker.",
)

STALE_ACTIVE_DAYS = 365   # an ACTIVE account this late is almost always bad data


def with_manager(f: Facts) -> bool:
    """An inactive account past its third letter: only the manager works it now."""
    if f.track != "INACTIVE":
        return False
    keys = [s.key for s in INACTIVE_STEPS]
    return any(k in f.steps_done for k in keys[keys.index(INACTIVE_MANAGER_AFTER):])


def playbook_for(track: str) -> tuple[Step, ...]:
    return INACTIVE_STEPS if track == "INACTIVE" else ACTIVE_STEPS


def step_by_key(key: str) -> Optional[Step]:
    for s in (*ACTIVE_STEPS, *INACTIVE_STEPS, BOUNCE_STEP, FIND_CONTACT):
        if s.key == key:
            return s
    return None


# =============================================================================
# RED FLAGS AND PRIORITY
# =============================================================================


def red_flags(f: Facts, today: date) -> list[str]:
    out = []
    recent_bounce = f.last_bounce_on and (today - f.last_bounce_on).days <= 60
    if recent_bounce:
        out.append(f"Payment bounced on {f.last_bounce_on:%b %d, %Y}")
    if f.residential and f.days_late >= 1 and f.autopay is False:
        out.append("Residential, not on autopay, and late")
    if f.promise_to_pay_on and f.promise_to_pay_on < today and f.days_late >= 1:
        out.append(f"Promised to pay by {f.promise_to_pay_on:%b %d} and has not")
    elif (f.promise_status == PROMISE_PLAN_OFFERED and f.promise_made_on
          and f.promise_made_on < today and f.days_late >= 1):
        out.append(f"Payment plan agreed {f.promise_made_on:%b %d}: first payment not received")
    if not f.residential and f.aging_61_plus > 0:
        out.append(f"${f.aging_61_plus:,.0f} is more than 60 days old")
    return out


def priority(f: Facts, flagged: bool, due_on: Optional[date], today: date) -> int:
    score = min(40, f.total_due / 50) + min(30, f.days_late / 3)
    if flagged:
        score += 30
    if due_on and due_on < today:
        score += min(20, (today - due_on).days * 2)
    return int(round(score))


# =============================================================================
# DECIDE
# =============================================================================


def _decision(step: Step, f: Facts, today: date, due_on: Optional[date],
              reasons: list[str], holds: list[str], flags: list[str]) -> Decision:
    return Decision(
        step_key=step.key,
        step_label=step.label,
        channel=step.channel,
        recipient=step.recipient,
        due_on=due_on,
        priority_score=priority(f, bool(flags), due_on, today),
        red_flag=bool(flags),
        reasons=flags + reasons + ([step.why] if step.why else []),
        holds=holds,
        required=step.required,
    )


def _wait(key: str, label: str, f: Facts, today: date, until: Optional[date],
          reasons: list[str], flags: list[str], holds: Optional[list[str]] = None,
          recipient: str = NOBODY) -> Decision:
    return Decision(
        step_key=key, step_label=label, channel=NONE, recipient=recipient,
        due_on=until, priority_score=priority(f, bool(flags), None, today) // 2,
        red_flag=bool(flags), reasons=flags + reasons, holds=holds or [],
    )


# A promise to pay. Only the two in PROMISE_HOLDS_DNP can make a DNP wait.
PROMISE_OPEN = "OPEN"                      # before the DNP date, or an inactive account
PROMISE_PLAN_OFFERED = "PLAN_OFFERED"      # payment plan, first payment not received
PROMISE_PLAN_PAID = "PLAN_PAID"            # payment plan, first payment received
PROMISE_NEEDS_APPROVAL = "NEEDS_APPROVAL"  # after the DNP date, waiting for a manager
PROMISE_APPROVED = "APPROVED"
PROMISE_NOT_APPROVED = "NOT_APPROVED"      # denied, or nobody approved it in time
PROMISE_HOLDS_DNP = (PROMISE_PLAN_PAID, PROMISE_APPROVED)


def dnp_date(track: str, state_code: Optional[str], days_late: int, as_of: date, today: date,
             notice_sent_on: Optional[date] = None, eligible_after: Optional[date] = None) -> Optional[date]:
    """The date a promise on an ACTIVE account has to beat: the first day the DNP notice
    can go out or, once it has, the first day of the disconnect. None = no DNP applies.
    days_late is as of as_of."""
    prof = profile_for(state_code)
    if track != "ACTIVE" or not prof.dnp_allowed:
        return None
    if notice_sent_on:
        on = eligible_after or (notice_sent_on + timedelta(days=prof.dnp_notice_days))
    else:
        on = as_of + timedelta(days=prof.min_days_late_for_dnp - days_late)
    return max(on, today)


def promise_is_late(promise_on: date, dnp_on: Optional[date], today: date) -> bool:
    """True when the promise needs a payment plan or approval. Paying today never does."""
    return dnp_on is not None and promise_on > today and promise_on >= dnp_on


def _promise_reason(f: Facts) -> str:
    by = f"{f.promise_to_pay_on:%b %d}"
    now = f"${f.promise_pay_now:,.2f}"
    return {
        PROMISE_PLAN_OFFERED: f"Payment plan: {now} now, the rest by {by}. First payment not "
                              "received yet, so the steps and the DNP continue",
        PROMISE_PLAN_PAID: f"Payment plan: {now} received, the rest is due by {by}",
        PROMISE_NEEDS_APPROVAL: f"Promised to pay by {by}, after the DNP date: waiting for a manager's "
                                "approval. The steps and the DNP continue",
        PROMISE_APPROVED: f"Promised to pay by {by}, after the DNP date: approved by a manager",
        PROMISE_NOT_APPROVED: f"Promised to pay by {by}, after the DNP date: not approved. "
                              "The steps and the DNP continue",
    }.get(f.promise_status, f"Promised to pay by {by}: the steps continue")


def dnp_hold(is_disputed: bool, promise_on: Optional[date], today: date,
             promise_status: str = PROMISE_OPEN) -> Optional[str]:
    """Why a disconnect has to wait, or None."""
    if is_disputed:
        return "Billing review open with Operations: the DNP waits until it is finished"
    if promise_on and promise_on >= today and promise_status in PROMISE_HOLDS_DNP:
        what = "Payment plan, rest due by" if promise_status == PROMISE_PLAN_PAID else "Approved promise to pay by"
        return f"{what} {promise_on:%b %d}: the DNP waits until that date has passed"
    return None


def _dnp_wait(f: Facts, today: date, hold: str, reasons: list[str], flags: list[str]) -> Decision:
    if f.is_disputed:
        return _wait("WAIT_BILLING", "DNP waits: billing review with Operations", f, today, None,
                     reasons, flags, [hold], OPERATIONS)
    what = "payment plan, rest due by" if f.promise_status == PROMISE_PLAN_PAID else "approved promise to pay by"
    return _wait("WAIT_PROMISE", f"DNP waits: {what} {f.promise_to_pay_on:%b %d}", f, today,
                 f.promise_to_pay_on + timedelta(days=1), reasons, flags, [hold])


NO_CALLS = "The customer asked us to stop calling: email or write instead, and skip the call"
NO_WRITING = "The customer asked us to stop writing (from the email on record): call instead; nothing is sent"
NO_CONTACT = "The customer asked us to stop calling and to stop writing: a person decides what happens next"


ADJ_TOLERANCE = 1.00   # a main bill short by less than this counts as paid


# =============================================================================
# SETTINGS A COMPANY'S RULES MAY CHANGE
# =============================================================================
# The company teaches the agent in plain words (the rulebook). A rule either
# guides how the agent reads emails, or sets one of these values. Each value
# has a locked range: no rule moves it past what the law or the playbook allows.

@dataclass(frozen=True)
class Knob:
    key: str
    label: str
    kind: str                      # "bool" or "money"
    default: object                # None: the state's own value
    low: Optional[float] = None    # money only; None: the state's own value
    high: Optional[float] = None
    help: str = ""
    on: str = ""                   # bool only: what On and Off do, in plain words
    off: str = ""


KNOBS: dict[str, Knob] = {k.key: k for k in (
    Knob("adjustments_skip_dnp", "Skip the disconnect notice when only fees or adjustments are open", "bool", True,
         help="On: when the bill is paid and only fees or adjustments (DEBIT ADJ) are open, the customer keeps "
              "getting reminders but no disconnect notice. Off: those count like any unpaid balance.",
         on="A customer who paid the bill and left only fees or adjustments (DEBIT ADJ) unpaid keeps getting "
            "reminders but gets NO disconnect notice.",
         off="A customer who paid the bill and left only fees or adjustments (DEBIT ADJ) unpaid DOES get a "
             "disconnect notice, like any unpaid balance."),
    Knob("adjustments_tolerance", "A bill short by less than this counts as paid", "money", ADJ_TOLERANCE, 0, 25,
         help="Pennies of rounding should not count as an unpaid bill."),
    Knob("dnp_min_balance", "No disconnect notice below this balance", "money", None, None, 500,
         help="Can only be raised above the state's own floor, never lowered."),
)}


@dataclass(frozen=True)
class Tuning:
    """Values set by the company's approved rules, and which rule set each."""
    values: dict = field(default_factory=dict)
    rules: dict = field(default_factory=dict)

    def get(self, key: str, default):
        v = self.values.get(key)
        return default if v is None else v

    def why(self, key: str) -> str:
        return f" (company rule #{self.rules[key]})" if key in self.rules else ""


NO_TUNING = Tuning()


def knob_range(key: str, state_code: Optional[str] = None) -> tuple[Optional[float], Optional[float]]:
    k = KNOBS[key]
    low = k.low
    if key == "dnp_min_balance":
        low = profile_for(state_code or "TX").dnp_min_balance
    return low, k.high


class OutOfRange(ValueError):
    """The value is clear, but no rule may set it."""


def effect(key: str, value) -> str:
    """What approving this value does, in plain words written by the code, not the AI."""
    k = KNOBS[key]
    if k.kind == "bool":
        return k.on if value else k.off
    return f"{k.label}: ${value:,.2f}."


def amounts_in(words: str) -> set[float]:
    """Every dollar amount written in the rule."""
    found = set()
    for m in re.findall(r"\d[\d,]*(?:\.\d+)?", words or ""):
        try:
            found.add(round(float(m.replace(",", "")), 2))
        except ValueError:
            pass
    return found


def check_knob(key: str, value, state_code: Optional[str] = None):
    """The value as stored, or ValueError saying why it is not allowed."""
    if key not in KNOBS:
        raise ValueError("The agent has no setting by that name")
    k = KNOBS[key]
    if k.kind == "bool":
        v = str(value).strip().lower()
        if v in ("1", "true", "on", "yes"):
            return True
        if v in ("0", "false", "off", "no"):
            return False
        raise ValueError("This setting is on or off")
    try:
        v = round(float(str(value).replace("$", "").replace(",", "")), 2)
    except ValueError:
        raise ValueError("This setting is a dollar amount") from None
    low, high = knob_range(key, state_code)
    if (low is not None and v < low) or (high is not None and v > high):
        raise OutOfRange(f"allowed range is ${low or 0:,.2f} to ${high:,.2f}")
    return v


def only_adjustments_unpaid(f: Facts, tolerance: float = ADJ_TOLERANCE) -> bool:
    """The bill itself is paid and what is late is only adjustments or fees.

    Customers often pay the bill and leave a late fee or an adjustment: that is
    reminded, never a reason for a disconnect notice (decided 2026-12-21).
    """
    past_due = f.total_due - max(0.0, f.current_due)
    return f.adjustments_due > 0 and past_due - f.adjustments_due < tolerance


def _skip_for_adjustments(f: Facts, t: Tuning) -> bool:
    return bool(t.get("adjustments_skip_dnp", True)) and only_adjustments_unpaid(
        f, float(t.get("adjustments_tolerance", ADJ_TOLERANCE)))


def _adjustments_wait(f: Facts, today: date, reasons: list[str], flags: list[str], t: Tuning = NO_TUNING) -> "Decision":
    return _wait("WATCH_ADJUSTMENTS", "Only fees or adjustments unpaid: keep reminding, no disconnect notice",
                 f, today, None, reasons + [f"The bill is paid; ${f.adjustments_due:,.2f} of adjustments or fees "
                                            f"is still open{t.why('adjustments_skip_dnp')}"], flags)


def decide(f: Facts, today: date, tune: Optional[Tuning] = None) -> Optional[Decision]:
    """The next step for one account, or None when nothing is owed."""
    t = tune or NO_TUNING
    if f.total_due <= 0:
        return None

    prof = profile_for(f.state_code)
    flags = red_flags(f, today)
    reasons: list[str] = []
    if prof is FALLBACK:
        reasons.append(f"No compliance profile for state '{f.state_code}': disconnect steps are off")
    if f.residential and f.autopay is None:
        reasons.append("Autopay unknown: the billing sheet has no line for this customer")
    elif f.autopay:
        reasons.append("On autopay")
    if f.promise_to_pay_on and f.promise_to_pay_on >= today:
        reasons.append(_promise_reason(f))
    hold = dnp_hold(f.is_disputed, f.promise_to_pay_on, today, f.promise_status)

    # ---- holds: a person has to clear these first -------------------------
    if f.is_legal:
        return _wait("HOLD_LEGAL", "With legal: no outreach", f, today, None, reasons, flags,
                     ["Account is with legal"], MANAGER)
    if f.legal_claim:
        return _wait("HOLD_LAWYER", "Customer mentioned a lawyer or bankruptcy: check first", f, today, today,
                     reasons, flags, ["No letters, calls or DNP until a person has checked it on the Calls or Replies page"], MANAGER)
    if f.off_sheet:
        return _wait("HOLD_SHEET", "Not on the latest AR sheet: paid or closed?", f, today, None, reasons,
                     flags, ["The balance is from an older sheet, so no letters, calls or DNP until it is "
                             "back on a sheet or closed"], MANAGER)
    if f.track == "ACTIVE" and f.days_late > STALE_ACTIVE_DAYS:
        return _wait("HOLD_DATA", "Check this account's data", f, today, today, reasons, flags,
                     [f"Active account shown {f.days_late} days late: probably should be inactive "
                      "or the date is wrong"], MANAGER)
    if f.is_payment_plan:
        return _wait("WAIT_PLAN", "On a payment plan: watch installments", f, today, None,
                     reasons, flags)
    if f.pending_approval:
        return _wait("WAIT_APPROVAL", f"Waiting in the approval queue ({f.pending_approval})",
                     f, today, None, reasons, flags, recipient=OPERATIONS)

    # ---- disconnect already in motion (ACTIVE) ----------------------------
    if f.track == "ACTIVE" and f.is_dnp_active:
        return _wait("AFTER_DNP", "Disconnected: collect, then reconnect or move to inactive",
                     f, today, today, reasons, flags, recipient=OPERATIONS)
    if f.track == "ACTIVE" and f.dnp_notice_sent_on:
        eligible = f.dnp_eligible_after or (f.dnp_notice_sent_on + timedelta(days=prof.dnp_notice_days))
        if today < eligible:
            return _wait("WAIT_NOTICE", f"Disconnect notice given; disconnect allowed after {eligible:%b %d}",
                         f, today, eligible, reasons, flags, [hold] if hold else [], OPERATIONS)
        if hold:
            return _dnp_wait(f, today, hold, reasons, flags)
        if _skip_for_adjustments(f, t):
            return _adjustments_wait(f, today, reasons, flags, t)
        return Decision(
            step_key="A6_DISCONNECT_REVIEW",
            step_label="Disconnect review (Operations)",
            channel=HANDOFF, recipient=OPERATIONS, due_on=today,
            priority_score=priority(f, bool(flags), today, today), red_flag=bool(flags),
            reasons=flags + reasons + ["Notice period is over. Operations checks: "
                                       + "; ".join(prof.dnp_checklist)],
            holds=[],
        )

    # ---- a bounce jumps the queue -----------------------------------------
    if f.last_bounce_on and (today - f.last_bounce_on).days <= 60:
        done = f.steps_done.get(BOUNCE_STEP.key)
        if not done or done < f.last_bounce_on:
            holds = [NO_CALLS] if f.no_calls else \
                [] if f.has_phone else ["No phone on file: find one, or email instead"]
            return _decision(BOUNCE_STEP, f, today, today, reasons, holds, flags)

    # ---- walk the protocol --------------------------------------------------
    prev_done: Optional[date] = None
    prev_written: Optional[date] = None     # last done step that was not a call
    seq = playbook_for(f.track)
    for i, step in enumerate(seq):
        if not step.applies(f):
            continue
        done_on = f.steps_done.get(step.key)
        if not done_on and any(s.key in f.steps_done for s in seq[i + 1:]):
            continue        # a later step is already done (e.g. a step added since): never go back
        if done_on:
            if step.key not in f.steps_skipped:   # a skipped step does not push the next one back
                prev_done = done_on
                if step.channel != CALL:
                    prev_written = done_on
            continue
        if not step.required and step.last_day is not None and f.days_late > step.last_day:
            continue        # its day has passed (an account that came in late): no catching up

        due = today + timedelta(days=max(0, step.min_days_late - f.days_late))
        since = prev_written if step.gap_from_written else prev_done
        if since:
            due = max(due, since + timedelta(days=step.gap_days))

        holds: list[str] = []
        if step.key == "A5_DNP_REVIEW":
            if not prof.dnp_allowed:
                return _wait("HOLD_STATE", "Disconnect not available for this state", f, today, None,
                             reasons, flags, ["No compliance profile allows a disconnect here"], MANAGER)
            floor = max(prof.dnp_min_balance, float(t.get("dnp_min_balance", prof.dnp_min_balance)))
            if f.total_due < floor:
                return _wait("WATCH_SMALL", "Small balance: keep reminding, no disconnect",
                             f, today, None,
                             reasons + [f"Below the ${floor:,.0f} disconnect threshold"
                                        f"{t.why('dnp_min_balance') if floor > prof.dnp_min_balance else ''}"],
                             flags)
            if _skip_for_adjustments(f, t):
                return _adjustments_wait(f, today, reasons, flags, t)
            due = max(due, today + timedelta(days=max(0, prof.min_days_late_for_dnp - f.days_late)))
            if hold and due <= today:
                return _dnp_wait(f, today, hold, reasons, flags)
            if hold:
                holds.append(hold)
        if f.no_calls and step.channel == CALL:
            holds.append(NO_CALLS)
        if f.no_written and step.recipient == CUSTOMER and step.channel in (EMAIL, LETTER):
            holds.append(NO_CONTACT if f.no_calls else NO_WRITING)
        if f.no_written and step.key == "A5_DNP_REVIEW":
            reasons = reasons + ["Asked us to stop writing; the disconnect notice is still required by rule"]
        if step.recipient == CUSTOMER:
            reach = f.has_email if step.channel == EMAIL else f.has_phone
            if not reach and not (f.has_email or f.has_phone):
                return _decision(FIND_CONTACT, f, today, due, reasons + [f"Needed for: {step.label}"],
                                 [], flags)
            if not reach:
                holds.append(f"No {'email' if step.channel == EMAIL else 'phone'} on file: "
                             f"use the {'phone' if step.channel == EMAIL else 'email'} instead")
        return _decision(step, f, today, due, reasons, holds, flags)

    return _wait("DONE_PROTOCOL", "All protocol steps done: waiting for payment or review",
                 f, today, None, reasons, flags, recipient=MANAGER)


def lapsed(step_key: str, f: Facts, today: date) -> bool:
    """
    True when an optional step (a call, a broker notice) was not done in time: it
    was on the list for at least one working day and the next step is already due.
    The daily run then skips it, so the account keeps moving.
    """
    step = step_by_key(step_key)
    if step is None or step.required:
        return False
    due = today - timedelta(days=max(0, f.days_late - step.min_days_late))
    earlier = [f.steps_done[s.key] for s in playbook_for(f.track)
               if s.key in f.steps_done and s.key not in f.steps_skipped
               and not (step.gap_from_written and s.channel == CALL)]
    if earlier:
        due = max(due, max(earlier) + timedelta(days=step.gap_days))
    if not any((due + timedelta(days=n)).weekday() < 5 for n in range((today - due).days)):
        return False
    after = replace(f, steps_done={**f.steps_done, step_key: today},
                    steps_skipped=(*f.steps_skipped, step_key))
    nxt = decide(after, today)
    return nxt is not None and nxt.channel != NONE and nxt.due_on is not None and nxt.due_on <= today


# =============================================================================
# FOR PEOPLE: the playbook in plain words
# =============================================================================


def describe() -> dict:
    def steps(seq):
        return [
            {"key": s.key, "label": s.label, "channel": s.channel, "recipient": s.recipient,
             "min_days_late": s.min_days_late, "gap_days": s.gap_days,
             "required": s.required, "why": s.why}
            for s in seq
        ]

    return {
        "version": PLAYBOOK_VERSION,
        "active": steps(ACTIVE_STEPS),
        "inactive": steps(INACTIVE_STEPS),
        "red_flags": [
            "Any bounced payment in the last 60 days (call the same day)",
            "Residential, not on autopay, and late",
            "A promise to pay that passed without payment, or a payment plan with no first payment",
            "Commercial balance more than 60 days old",
        ],
        "profiles": [
            {"code": p.code, "name": p.name, "regulator": p.regulator,
             "dnp_notice_days": p.dnp_notice_days, "min_days_late_for_dnp": p.min_days_late_for_dnp,
             "dnp_min_balance": p.dnp_min_balance, "contact_hours": p.contact_hours,
             "dnp_checklist": list(p.dnp_checklist), "citations": list(p.citations),
             "verified": p.verified}
            for p in PROFILES.values()
        ],
    }
