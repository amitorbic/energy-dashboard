# Deploy 2027-01-01: portfolio, payments, enrollment and oversight, migrations 092-110

## What went live

The app was running 3bd1a6fc. After the build and restart it runs 13c546a5.

- 597e668 Deploy 2026-12-25: billing agent report (docs only)
- f81c23e Portfolio, payments, enrollment and oversight: migrations 092-110 (settlement, deal entry, sleeve fee, price forecasting, ICE prices, portfolio agent; payments waiting, daily posting, split, adjustments, files, audit, agent; enrollment agent calls, outside REP accounts; oversight screen; login checks: tokens without a module list are refused, broker/customer logins limited to their own portal)
- 13c546a Payments: refuse odd adjustment amounts (1e3, 5.005); match common column names on payment upload

The user answered before the deploy: existing hedge deals become "Buy" (yes), check the backup first (yes), ship the login change now (yes), payments-daily job on (yes).

## Database

- Pre-check on the home backup `energyapp-20270101.sql.zst` (counts only): `hedge_book` 5 rows, all block types allowed by 104; `dam_purchases` 0 rows, so no clash on the new key.
- Live backup: `/root/deploy-backups/energyapp-20270101-134131.sql.gz` (453 MB, checked intact).
- 092-101, 104, 105, 106, 110: applied, checked by the tool on live, marked.
- 102, 103, 107, 108, 109 change rows only; the tool cannot check them. 103-110 were applied with `--out-of-order` while 102 waited for the row check (user chose this, "option A"). Row check on live (read-only, through `deploy/common.server_query`): `settlement_formulas` total 58, Fixed AS adder 8, Supplier adder 0, ERCOT admin fee 3, Shared charges with RECs 1, losses rows 5, all as expected. Marked with `--user-confirmed`.
- 104: `hedge_book.block_type` enum change is not checked by the tool; the row check showed it includes 2x16. All 5 existing deals are Buy.
- The first try at 105 stopped with "server has no 105 file": an empty ssh reply (the server was on 13c546a5 and had the file). The retry passed.
- `migrate.py status`: 109 applied, 1 superseded (050), 0 pending.

## Checks

- Preflight: READY. Full tests: 829 passed, 0 failed (the 10 old module-gating / tenant-isolation failures are gone with the login change).
- TypeScript and Python compile: PASS. No secrets, no old company name in product code.
- Build: PASS. Restart: api and frontend online and steady; health check answers 200.
- Server: 0 hand-edited files.

## Open

- `payments-daily` pm2 job (`api/ecosystem.payments.config.js`, 11:00 UTC daily): the user wants it on. The deploy tool cannot start a new pm2 job; it is to be started by hand (`pm2 start ecosystem.payments.config.js && pm2 save` in `/var/www/energyapp/api`). It posts confirmed waiting payments with no person approving each one; no emails.
- Login change: staff with an old session get "not allowed" until they log in again.
- 109 gives `Transmission losses` and `UFE` the same `sort_order` (18). Not changed; for the user to decide.
- `migrate.py` treats an empty ssh reply as "file missing" (see 105). Not changed.
- Earlier open items stand: billing agent AI use has no daily limit (B12); server `.env` settings and AI keys unchecked.

## Rollback

`python deploy/release.py rollback --to 3bd1a6fc` rolls back the code only. The 092-110 tables and rows stay in the database.
