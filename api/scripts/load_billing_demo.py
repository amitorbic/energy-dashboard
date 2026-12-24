"""Load a few made-up DEMO customers with posted bills into the LOCAL database,
so the billing agent's test call has a bill to talk about.

    cd api
    python scripts/load_billing_demo.py                     # load, local database
    python scripts/load_billing_demo.py --remove            # take them out again
    python3 scripts/load_billing_demo.py --server           # on the server; asks for the database name
    python3 scripts/load_billing_demo.py --server --remove

Every row it writes is marked: customer IDs start with DEMO-B, ESI IDs with
DEMOESIB. --remove deletes exactly those rows. The bills are made by the bill
engine's own generate and post code, the same as real bills.
Without --server it refuses to run against any database but the local one.
--server asks you to type the database name first.
"""
import argparse
import asyncio
import sys
from datetime import date
from pathlib import Path

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text

from controllers import account_ledger as L
from controllers import invoice_engine as IE
from routers import invoice_engine as post_route
from utils.database import _DEFAULT_DB, _tenant_factory

LOCAL_DB = "u972964962_orbic"
BY = "billing-demo-loader"

# made-up customers: id, type, first, last, company, street, city, zip, email, bill mode, rate, monthly kWh
CUSTOMERS = [
    ("DEMO-B1001", "Residential", "Pat", "Rivera", None, "100 Sample Ln", "Testville", "75001",
     "pat.rivera@example.com", "Email", "0.1150", (980, 1240)),
    ("DEMO-B1002", "Residential", "Lee", "Morgan", None, "22 Example Ave", "Testville", "75002",
     "lee.morgan@example.com", "Print", "0.1225", (1450, 1610)),
    ("DEMO-B1003", "Business", "Sam", "Okafor", "Sample Bakery LLC", "500 Demo Blvd", "Testville", "75003",
     "office@example.com", "PrintEmail", "0.0890", (5200, 4870)),
]
PERIODS = [(date(2026, 10, 1), date(2026, 10, 31), 30), (date(2026, 10, 31), date(2026, 11, 30), 30)]


def esi_of(cid: str) -> str:
    return "DEMOESIB" + cid[-4:].zfill(10)


async def remove(db) -> None:
    for sql in (
        "DELETE FROM account_ledger WHERE account_number LIKE 'DEMO-B%' OR esi_id LIKE 'DEMOESIB%'",
        "DELETE FROM invoices WHERE account_number LIKE 'DEMO-B%'",
        "DELETE FROM billing_period_charges WHERE billing_period_id IN (SELECT id FROM billing_periods WHERE esi_id LIKE 'DEMOESIB%')",
        "DELETE FROM billing_periods WHERE esi_id LIKE 'DEMOESIB%'",
        "DELETE FROM edi_867_usage WHERE esi_id LIKE 'DEMOESIB%'",
        "DELETE FROM edi_files WHERE interchange_control = 'DEMO-BILLING'",
        "DELETE FROM enrollment_masterroll WHERE esi_id LIKE 'DEMOESIB%'",
        "DELETE FROM contract_renewal WHERE premise_id LIKE 'DEMOESIB%'",
    ):
        try:
            n = (await db.execute(text(sql))).rowcount
            await db.commit()                      # each delete stands on its own
            print(f"removed {n} row(s): {sql.split()[2]}")
        except Exception as e:                     # a table this database does not have
            await db.rollback()
            print(f"skipped {sql.split()[2]}: {type(e).__name__}")


async def load(db) -> None:
    if (await db.execute(text("SELECT COUNT(*) FROM contract_renewal WHERE premise_id LIKE 'DEMOESIB%'"))).scalar():
        print("DEMO billing customers are already loaded. Run with --remove first to load them again.")
        return
    edi_file = (await db.execute(text("""
        INSERT INTO edi_files (interchange_control, edi_type, tdsp_name, file_date, original_filename, uploaded_by,
               status)
        VALUES ('DEMO-BILLING', '867_03', 'DEMO TDSP', '2026-12-01', 'demo-billing-867.txt', :by, 'processed')
    """), {"by": BY})).lastrowid
    for (cid, ctype, first, last, company, street, city, zipc, email, mode, rate, kwh) in CUSTOMERS:
        esi = esi_of(cid)
        await db.execute(text("""
            INSERT INTO contract_renewal (premise_id, cust_id, cust_type, status, cust_first_name, cust_last_name,
                   company_name, premise_address, premise_city, premise_zip, billing_address, billing_city,
                   billing_zip, cust_email, contract_rate, contract_start_date, contract_end_date)
            VALUES (:esi, :cid, :t, 'active', :f, :l, :co, :a, :c, :z, :a, :c, :z, :e, :r, '2026-01-01', '2027-12-31')
        """), {"esi": esi, "cid": cid, "t": ctype, "f": first, "l": last, "co": company, "a": street, "c": city,
               "z": zipc, "e": email, "r": rate})
        await db.execute(text("""
            INSERT INTO enrollment_masterroll (batch_no, esi_id, customer_id, status, bill_mode)
            VALUES ('DEMO', :esi, :cid, 'active', :m)
        """), {"esi": esi, "cid": cid, "m": mode})
        await L.insert_entry(db, esi_id=esi, account_number=cid, entry_type="opening_balance", amount="0.00",
                             entry_date=date(2026, 10, 1), posted_date=date(2026, 10, 1), status="posted",
                             entered_by=BY)
        await db.commit()

        for n, ((start, end, days), usage) in enumerate(zip(PERIODS, kwh)):
            energy = round(usage * float(rate), 2)
            u867 = (await db.execute(text("""
                INSERT INTO edi_867_usage (edi_file_id, esi_id, document_tracking_number, tdsp_name, service_start,
                       service_end, billing_days, usage_kwh, status)
                VALUES (:f, :esi, :doc, 'DEMO TDSP', :s, :e, :d, :u, 'matched')
            """), {"f": edi_file, "esi": esi, "doc": f"DEMO-{esi}-{n + 1}", "s": start, "e": end, "d": days,
                   "u": usage})).lastrowid
            pid = (await db.execute(text("""
                INSERT INTO billing_periods (edi_867_id, esi_id, service_start, service_end, billing_days, usage_kwh,
                       contract_rate, meter_fee, energy_charge, status)
                VALUES (:u867, :esi, :s, :e, :d, :u, :r, 0, :en, 'approved')
            """), {"u867": u867, "esi": esi, "s": start, "e": end, "d": days, "u": usage, "r": rate,
                   "en": energy})).lastrowid
            await db.execute(text("UPDATE edi_867_usage SET billing_period_id = :p WHERE id = :i"),
                             {"p": pid, "i": u867})
            await db.execute(text("""
                INSERT INTO billing_period_charges (billing_period_id, charge_source, description, amount, sort_order)
                VALUES (:p, 'tdsp', 'TDSP delivery charges', :a, 1)
            """), {"p": pid, "a": round(4.39 + usage * 0.0412, 2)})
            await db.commit()
            g = await IE.generate_invoice(pid, db)
            if g.get("status") != "ok":
                await db.rollback()
                print(f"{cid}: bill {n + 1} not generated: {g.get('status')} {g.get('message') or ''}")
                break
            await db.commit()
            try:
                await post_route._post_one(db, g["invoice_id"], BY)
            except Exception as e:                 # e.g. an exception holds the bill
                await db.rollback()
                print(f"{cid}: bill {n + 1} generated but not posted: {getattr(e, 'detail', e)}")
                break
            await db.commit()
            if n == 0:   # the first bill is paid in full before the second
                due = (await db.execute(text("SELECT total_amount FROM invoices WHERE id = :i"),
                                        {"i": g["invoice_id"]})).scalar()
                await L.insert_entry(db, esi_id=esi, account_number=cid, entry_type="payment", amount=-due,
                                     entry_date=date(2026, 11, 20), posted_date=date(2026, 11, 20),
                                     status="posted", entered_by=BY)
                await db.commit()
        print(f"{cid}: loaded")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remove", action="store_true", help="delete the DEMO billing customers and their bills")
    ap.add_argument("--server", action="store_true", help="allow a server database; asks for its name")
    args = ap.parse_args()
    if args.server:
        print(f"This {'removes' if args.remove else 'adds'} the DEMO billing customers in the database "
              f"'{_DEFAULT_DB}' on this machine.")
        if input("Type the database name to go on: ").strip() != _DEFAULT_DB:
            sys.exit("Nothing was changed.")
    elif _DEFAULT_DB != LOCAL_DB:
        sys.exit(f"Refused: without --server this is for the local database ({LOCAL_DB}) only.")
    async with _tenant_factory() as db:
        if (await db.execute(text("SELECT DATABASE()"))).scalar() != _DEFAULT_DB:
            sys.exit("Refused: connected to a different database than expected.")
        await (remove(db) if args.remove else load(db))


if __name__ == "__main__":
    asyncio.run(main())
