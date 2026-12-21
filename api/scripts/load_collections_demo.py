"""Load a made-up week of AR data so the collections flow can be tried end to end.

For the local database, or a test server with --server. One account per situation the playbook handles, each
placed where the playbook should pick a known step; the script checks that it
does. Rows go through the same code as a weekly AR upload.

    cd api
    python scripts/load_collections_demo.py            # (re)load for today
    python scripts/load_collections_demo.py --remove   # take it all out again
    python3 scripts/load_collections_demo.py --server                  # on the test server
    python3 scripts/load_collections_demo.py --server --clear-others   # first delete every other account

--server asks you to type the database name first. --clear-others also deletes every
collections account and AR sheet that is not demo; testers are shut out while any is
there. Test calls and replies are saved to api/demo_results/ before they are deleted.

Days late count from the day it is loaded, so re-run it to start a fresh week.
Everything is marked DEMO. Every email address is EMAIL below and every phone
number is a fictional 555 number, so nothing can reach a real customer.
"""
import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402

import models.payment  # noqa: E402,F401  (CollectionsAccount refers to Payment)
from controllers.collections import PROMISE_APPROVAL, process_ar_import, record_ar_snapshot  # noqa: E402
from controllers.collections_agent import run_playbook  # noqa: E402
from utils import collections_playbook as pb  # noqa: E402
from utils.database import _tenant_factory, engine  # noqa: E402

EMAIL = "amit@enertsol.com"
BROKER = "DEMO Broker Group"
BROKER_CODE = "DEMO-BROKER"
FILENAME = "DEMO_AR_SHEET"
ACTOR = "demo loader"
RESULTS = Path(__file__).resolve().parents[1] / "demo_results"
LIVE_DBS = {"energyapp"}

# name, track, days late, balance, expected step, then options:
#   done     {step: days ago}         playbook steps already taken
#   promise  days from today          promise to pay made on the last call
#   late     PLAN | APPROVED | ASK    the promise is after the DNP date: a payment plan (pay_now,
#                                     and paid=True once it came in), or a manager's approval
#   autopay  ACH | CARD | NONE        from the billing sheet (None = unknown)
#   bounce   days ago                 a returned payment
#   set      columns on the account   billing review, plan, legal, DNP state
DEMO = [
    # ---- ACTIVE
    ("Maria Testwell", "A", 2, 184.20, "A1_REMINDER", dict(autopay="NONE")),
    ("DEMO Sunrise Bakery LLC", "A", 3, 912.45, "A1_REMINDER", dict(autopay="CARD")),
    ("DEMO Oak Street Auto Repair", "A", 5, 640.10, "A2_CALL", dict(autopay="NONE", done={"A1_REMINDER": 4})),
    ("DEMO Lakeside Dental Clinic", "A", 8, 1480.00, "A3_FINAL",
     dict(autopay="NONE", done={"A1_REMINDER": 7, "A2_CALL": 3})),
    ("DEMO Bluebonnet Grill Inc", "A", 9, 2310.75, "A4_BROKER",
     dict(autopay="NONE", broker=True, done={"A1_REMINDER": 8, "A2_CALL": 4, "A3_FINAL": 1})),
    ("DEMO Cedar Park Motel", "A", 11, 5240.30, "A5_DNP_REVIEW",
     dict(autopay="NONE", broker=True, done={"A1_REMINDER": 10, "A2_CALL": 6, "A3_FINAL": 3, "A4_BROKER": 3})),
    ("James Sampleton", "A", 12, 31.60, "WATCH_SMALL",
     dict(autopay="NONE", done={"A1_REMINDER": 10, "A2_CALL": 7, "A3_FINAL": 4})),
    ("Linda Mockford", "A", 4, 226.90, "RED_BOUNCE_CALL", dict(autopay="ACH", bounce=1)),
    ("DEMO Pecan Grove Daycare", "A", 7, 780.00, "A3_FINAL",
     dict(autopay="NONE", done={"A1_REMINDER": 6, "A2_CALL": 1}, promise=2)),
    ("Robert Trialson", "A", 9, 342.15, "A3_FINAL",
     dict(autopay="NONE", done={"A1_REMINDER": 8, "A2_CALL": 4}, promise=-2)),
    ("DEMO Hilltop Apartments", "A", 9, 3975.00, "A1_REMINDER",
     dict(autopay="NONE", broker=True, set={"is_disputed": 1})),
    ("DEMO Riverbend Church", "A", 14, 1125.00, "WAIT_PLAN",
     dict(autopay="ACH", set={"is_payment_plan": 1})),
    ("DEMO Quick Stop Food Mart", "A", 3, 505.25, "FIND_CONTACT", dict(contact=False)),
    ("DEMO Westside Laundry", "A", 15, 1890.40, "WAIT_NOTICE",
     dict(autopay="NONE", done={"A1_REMINDER": 14, "A2_CALL": 10, "A3_FINAL": 7}, dnp_notice=4)),
    ("DEMO Prairie Fitness Gym", "A", 23, 2760.00, "A6_DISCONNECT_REVIEW",
     dict(autopay="NONE", done={"A1_REMINDER": 22, "A2_CALL": 18, "A3_FINAL": 15}, dnp_notice=12)),
    ("DEMO Ranch Road Feed Store", "A", 28, 3120.55, "AFTER_DNP",
     dict(autopay="NONE", dnp_notice=17, set={"is_dnp_active": 1})),
    # ---- INACTIVE (final bill)
    ("DEMO Main Street Books", "I", 1, 410.00, "I1_NOTICE", {}),     # not due until day 2
    ("Susan Placeholder", "I", 11, 298.75, "I1_NOTICE", {}),
    ("DEMO Gulf Coast Seafood", "I", 6, 1675.20, "I2_CALL_02", dict(done={"I1_NOTICE": 4})),
    ("DEMO Northgate Office Suites", "I", 16, 4480.00, "I3_BROKER",
     dict(broker=True, done={"I1_NOTICE": 14, "I1_AGAIN": 7, "I2_CALL_06": 3})),
    ("DEMO Lone Star Nail Salon", "I", 21, 865.90, "I4_SECOND",
     dict(done={"I1_NOTICE": 19, "I1_AGAIN": 12, "I2_CALL_09": 2})),
    ("DEMO Mesquite Pizza Co", "I", 29, 2240.00, "I4_THIRD",
     dict(done={"I1_NOTICE": 27, "I4_SECOND": 8, "I2_CALL_12": 3})),
    ("DEMO Galleria Boutique LLC", "I", 36, 3105.60, "I5_DEMAND",
     dict(etf=1250.00, done={"I1_NOTICE": 34, "I4_SECOND": 15, "I4_THIRD": 8, "I4B_FINAL": 1})),
    ("DEMO Old Mill Warehouse", "I", 43, 7950.00, "I6_FINAL_NOTICE",
     dict(done={"I1_NOTICE": 41, "I4_SECOND": 22, "I4_THIRD": 15, "I4B_FINAL": 8, "I5_DEMAND": 7})),
    ("DEMO Sandstone Builders", "I", 70, 12400.00, "HOLD_LEGAL", dict(set={"is_legal": 1})),
    # ---- a billing review (Operations) or an accepted late promise delays only the DNP (added last: numbers above stay the same)
    ("DEMO Harbor View Cafe", "A", 12, 1340.00, "WAIT_BILLING",
     dict(autopay="NONE", done={"A1_REMINDER": 11, "A2_CALL": 7, "A3_FINAL": 4}, set={"is_disputed": 1})),
    ("DEMO Magnolia Florist", "A", 12, 690.50, "WAIT_PROMISE",
     dict(autopay="NONE", done={"A1_REMINDER": 11, "A2_CALL": 2, "A3_FINAL": 1}, promise=3, late="APPROVED")),
    ("DEMO Cypress Print Shop", "A", 12, 1800.00, "WAIT_PROMISE",
     dict(autopay="NONE", done={"A1_REMINDER": 11, "A2_CALL": 2, "A3_FINAL": 1}, promise=6, late="PLAN",
          pay_now=600.00, paid=True)),
    ("DEMO Bayou City Cleaners", "A", 12, 1500.00, "A5_DNP_REVIEW",
     dict(autopay="NONE", done={"A1_REMINDER": 11, "A2_CALL": 2, "A3_FINAL": 1}, promise=6, late="PLAN",
          pay_now=500.00)),
    ("DEMO Heights Coffee House", "A", 12, 930.00, "A5_DNP_REVIEW",
     dict(autopay="NONE", done={"A1_REMINDER": 11, "A2_CALL": 2, "A3_FINAL": 1}, promise=5, late="ASK")),
    ("DEMO Old Town Antiques", "I", 21, 720.00, "I4_SECOND",
     dict(done={"I1_NOTICE": 19, "I1_AGAIN": 12, "I2_CALL_09": 2}, promise=20)),
]

_DEMO_ACCT = "account_number LIKE 'DEMO-%'"
_CHILD_TABLES = (
    "collections_outbox", "collections_next_actions", "collections_approval_queue",
    "collections_timeline", "collections_etf", "collections_payment_plans",
)


def _acct(i: int) -> str:
    return f"DEMO-{i:03d}"


def _refuse_if_not_local() -> None:
    host, db = engine.url.host or "", engine.url.database or ""
    # The live server also reaches its database as localhost, so check the name too.
    if host.lower() not in ("localhost", "127.0.0.1", "::1") or db.lower() in LIVE_DBS or os.name != "nt":
        sys.exit("Refusing: this only runs against the local development database.")


def _confirm_server(clear_others: bool) -> None:
    db = engine.url.database or ""
    print(f"This replaces the demo accounts in the database '{db}' on this machine.")
    if clear_others:
        print("It also DELETES every other collections account with its history, and every AR sheet. "
              "This cannot be undone: back up the database first.")
    if input("Type the database name to go on: ").strip() != db:
        sys.exit("Nothing was changed.")


async def clear_others(db) -> int:
    """Delete every collections account and AR sheet that is not demo. Payments stay, unlinked."""
    other = f"account_number IS NULL OR NOT {_DEMO_ACCT}"
    ids = f"SELECT id FROM collections_accounts WHERE {other}"
    await db.execute(text(f"UPDATE payments SET collections_account_id = NULL WHERE collections_account_id IN ({ids})"))
    for t in _CHILD_TABLES:
        await db.execute(text(f"DELETE FROM {t} WHERE account_id IN ({ids})"))
    await db.execute(text("DELETE FROM collections_ar_imports WHERE COALESCE(filename, '') <> :f"), {"f": FILENAME})
    n = (await db.execute(text(f"DELETE FROM collections_accounts WHERE {other}"))).rowcount
    await db.commit()
    return n


async def save_results(db) -> None:
    """Keep what testers said and what the agent did: the rows go when the accounts are reloaded."""
    out = {}
    for t in ("collections_calls", "collections_replies"):
        rows = (await db.execute(text(
            f"SELECT a.account_number, a.customer_name, t.* FROM {t} t JOIN collections_accounts a "
            f"ON a.id = t.account_id WHERE a.{_DEMO_ACCT} ORDER BY t.id"))).mappings().all()
        out[t] = [dict(r) for r in rows]
    if any(out.values()):
        RESULTS.mkdir(exist_ok=True)
        f = RESULTS / f"results_{datetime.now():%Y%m%d_%H%M%S}.json"
        f.write_text(json.dumps(out, default=str, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"Saved {len(out['collections_calls'])} calls and {len(out['collections_replies'])} replies to {f}")


async def remove(db) -> int:
    await save_results(db)
    ids = f"SELECT id FROM collections_accounts WHERE {_DEMO_ACCT}"
    await db.execute(text(f"DELETE FROM payments WHERE {_DEMO_ACCT}"))
    for t in _CHILD_TABLES:
        await db.execute(text(f"DELETE FROM {t} WHERE account_id IN ({ids})"))
    await db.execute(text(f"DELETE FROM collections_ar_snapshot WHERE {_DEMO_ACCT}"))
    await db.execute(text("DELETE FROM collections_ar_imports WHERE filename = :f"), {"f": FILENAME})
    n = (await db.execute(text(f"DELETE FROM collections_accounts WHERE {_DEMO_ACCT}"))).rowcount
    await db.execute(text("DELETE FROM broker WHERE broker_code = :c"), {"c": BROKER_CODE})
    await db.commit()
    return n


def _sheet_row(i: int, name: str, track: str, days: int, bal: float, o: dict) -> dict:
    contact = o.get("contact", True)
    return {
        "account_number": _acct(i), "esiid": f"DEMO-ESIID-{i:06d}", "customer_name": name,
        "usage_balance": bal, "current_due": 0.0, "days_overdue": days, "track": track,
        "aging_0_10": bal if days <= 10 else 0.0,
        "aging_11_30": bal if 10 < days <= 30 else 0.0,
        "aging_31_60": bal if 30 < days <= 60 else 0.0,
        "aging_61_90": bal if 60 < days <= 90 else 0.0,
        "etf_amount": o.get("etf", 0.0),
        "broker_name": BROKER if o.get("broker") else "",
        "customer_email": EMAIL if contact else "",
        "customer_phone": f"(555) 555-01{i:02d}" if contact else "",
        "premise_address": f"{100 + i} Demo Street, Houston, TX 77000",
        "last_payment_date": (date.today() - timedelta(days=days + 25)).isoformat(),
        "last_payment_amount": round(bal * 0.6, 2),
    }


async def _place(db, aid: int, i: int, name: str, bal: float, o: dict, today: date) -> None:
    """Put the account mid-protocol: past steps, bounce, promise, autopay, holds."""
    cols = dict(o.get("set", {}))
    if o.get("autopay"):
        cols["autopay_type"] = o["autopay"]
        cols["autopay_seen_on"] = today
    if o.get("dnp_notice"):
        sent = today - timedelta(days=o["dnp_notice"])
        cols["dnp_notice_sent_at"] = datetime.combine(sent, time(17))
        cols["dnp_eligible_after"] = sent + timedelta(days=pb.profile_for("TX").dnp_notice_days)
    if cols:
        await db.execute(text(
            f"UPDATE collections_accounts SET {', '.join(f'{c} = :{c}' for c in cols)} WHERE id = :id"
        ), {**cols, "id": aid})

    done = o.get("done", {})
    for step, ago in done.items():
        s = pb.step_by_key(step)
        meta = {"playbook_step": step, "outcome": "DONE", "playbook_version": pb.PLAYBOOK_VERSION, "demo": True}
        approval_id = None
        if s.channel == pb.CALL and "promise" in o:
            meta["outcome"] = "PROMISED"
            by, made = today + timedelta(days=o["promise"]), today - timedelta(days=ago)
            meta.update(promise_to_pay=by.isoformat(), made_on=made.isoformat(), promise_kind="IN_TIME")
            if o.get("late") == "PLAN":
                meta.update(promise_kind="PLAN", pay_now=o["pay_now"])
            elif o.get("late"):
                meta["promise_kind"] = "APPROVAL"
                approval_id = (await db.execute(text("""
                    INSERT INTO collections_approval_queue
                      (account_id, action_type, case_summary, case_data, recommended_action, risk_level,
                       status, expires_at, created_by)
                    VALUES (:a, 'OVERRIDE_ESCALATION_RULE', :s, :d, :r, 'MEDIUM', :st, :x, :by)
                """), {"a": aid, "by": ACTOR, "st": "PENDING" if o["late"] == "ASK" else "APPROVED",
                       "s": f"{name} ({_acct(i)}) owes ${bal:,.2f} and promises to pay by {by:%b %d, %Y}, "
                            "after the DNP date. Reason: demo request.",
                       "d": json.dumps({"kind": PROMISE_APPROVAL, "promise_date": by.isoformat()}),
                       "r": "Offer a payment plan with a payment now instead. Approving makes the DNP wait "
                            f"until {by:%b %d} has passed; denying lets it go ahead.",
                       "x": datetime.combine(by + timedelta(days=1), time())})).lastrowid
        event = ("CALL_MADE" if s.channel == pb.CALL
                 else "BROKER_NOTIFIED" if s.recipient == pb.BROKER
                 else "LETTER_SENT" if step == "I5_DEMAND" else "EMAIL_SENT")
        await db.execute(text("""
            INSERT INTO collections_timeline
              (account_id, actor_type, actor_name, event_type, subject, body, event_metadata, approval_queue_id, created_at)
            VALUES (:a, 'SYSTEM', :by, :e, :s, 'Demo history: nothing was sent.', :m, :q, :at)
        """), {"a": aid, "by": ACTOR, "e": event, "s": s.label, "m": json.dumps(meta), "q": approval_id,
               "at": datetime.combine(today - timedelta(days=ago), time(17))})

    if o.get("paid"):
        await db.execute(text("""
            INSERT INTO payments
              (esiid, account_number, customer_name, collections_account_id, payment_date, received_date,
               amount, method, balance_before, balance_after, usage_balance_before, usage_balance_after,
               source, entered_by, is_bounced, status, notes)
            VALUES (:e, :n, :c, :a, :d, :d, :amt, 'ACH', :b0, :b1, :b0, :b1,
                    'MANUAL', :by, 0, 'POSTED', 'Demo payment')
        """), {"e": f"DEMO-ESIID-{i:06d}", "n": _acct(i), "c": name, "a": aid, "d": today - timedelta(days=1),
               "amt": o["pay_now"], "b0": bal + o["pay_now"], "b1": bal, "by": ACTOR})

    if "bounce" in o:
        on = today - timedelta(days=o["bounce"])
        await db.execute(text("""
            INSERT INTO payments
              (esiid, account_number, customer_name, collections_account_id, payment_date, received_date,
               amount, method, balance_before, balance_after, usage_balance_before, usage_balance_after,
               source, entered_by, is_bounced, bounced_at, bounce_reason, status, notes)
            VALUES (:e, :n, :c, :a, :d, :d, :amt, 'ACH', :amt, :amt, :amt, :amt,
                    'MANUAL', :by, 1, :at, 'Insufficient funds', 'BOUNCED', 'Demo payment')
        """), {"e": f"DEMO-ESIID-{i:06d}", "n": _acct(i), "c": name, "a": aid, "d": on - timedelta(days=2),
               "amt": bal, "by": ACTOR, "at": datetime.combine(on, time(17))})


async def load(db) -> int:
    today = date.today()
    other = (await db.execute(text(
        "SELECT filename FROM collections_ar_imports WHERE as_of = :d AND COALESCE(filename, '') <> :f"
    ), {"d": today, "f": FILENAME})).first()
    if other:
        sys.exit("An AR sheet is already imported for today; loading the demo would replace it.")

    await remove(db)
    await db.execute(text("INSERT INTO broker (broker_code, broker_name, broker_email) VALUES (:c, :n, :e)"),
                     {"c": BROKER_CODE, "n": BROKER, "e": EMAIL})
    rows = [_sheet_row(i, n, t, d, b, o) for i, (n, t, d, b, _, o) in enumerate(DEMO, 1)]
    stats = await process_ar_import(db, rows, ACTOR)
    if stats["errors"]:
        sys.exit(f"Import errors: {stats['errors']}")
    await record_ar_snapshot(db, rows, as_of=today, filename=FILENAME, fingerprint=None,
                             actor=ACTOR, stats=stats, source="UPLOAD")

    ids = dict((await db.execute(text(
        f"SELECT account_number, id FROM collections_accounts WHERE {_DEMO_ACCT}"))).all())
    for i, (name, _, _, bal, _, o) in enumerate(DEMO, 1):
        await _place(db, ids[_acct(i)], i, name, bal, o, today)
    await db.commit()
    await run_playbook(db, today)

    got = {r[0]: r for r in (await db.execute(text(f"""
        SELECT a.account_number, n.step_key, n.due_on, n.red_flag
        FROM collections_accounts a LEFT JOIN collections_next_actions n ON n.account_id = a.id
        WHERE a.{_DEMO_ACCT}
    """))).all()}
    wrong = 0
    for i, (name, track, days, bal, want, _) in enumerate(DEMO, 1):
        _, step, due, red = got[_acct(i)]
        ok = step == want
        wrong += not ok
        print(f"{'ok ' if ok else 'BAD'} {_acct(i)} {name:<30} {track} {days:>3}d ${bal:>9,.2f} "
              f"{step}{'' if ok else f' (expected {want})'}{' RED' if red else ''} due {due}")
    print(f"{len(DEMO)} demo accounts loaded for {today}, {wrong} on an unexpected step.")
    return wrong


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remove", action="store_true", help="delete the demo data")
    ap.add_argument("--server", action="store_true", help="allow a test server; asks for the database name")
    ap.add_argument("--clear-others", action="store_true", help="first delete every account that is not demo")
    args = ap.parse_args()
    if args.server or args.clear_others:
        _confirm_server(args.clear_others)
    if not args.server:
        _refuse_if_not_local()
    try:
        async with _tenant_factory() as db:
            if args.clear_others:
                print(f"Deleted {await clear_others(db)} other accounts.")
            if args.remove:
                print(f"Removed {await remove(db)} demo accounts.")
                wrong = 0
            else:
                wrong = await load(db)
    finally:
        await engine.dispose()
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    asyncio.run(main())
