# Deploy 2026-12-24 (2): enrollment lifecycle and mass approve

The user answered "Yes to all" for all three stops.

## What went live

Server moved 56833bd3 -> b657ad27.

- 75caf6e9 Enrollment: life after sending (future starts, ERCOT answers, switches, move-outs, going final, closing), ERCOT page, daily close job (migration 087)
- b657ad27 Billing: mass approve of billing periods (B11)

## Database

- Live backup: `/root/deploy-backups/energyapp-20261224-110344.sql.gz`, intact.
- 087_enrollment_lifecycle.sql: ran `--out-of-order` (050 left pending by the user's decision). All 8 changes are on live, and it is marked.

## Checks

- Preflight: READY.
- Local tests: 484 passed, 11 failed. 10 are the known module-gating / tenant-isolation failures. 1 is `test_bill_delivery::test_delivery_flow`, which expects the home to have no `bill_mode` column. 087 adds that column, and the test copies its tables from the local DB, which already has 087. The test is out of date, not the code; it is left for the billing session.
- Build: PASS. Restart: api and frontend online and steady; health check answers 200.
- Ledger: chain intact. The server has no hand-edited files.

## Not done / open

- The `enrollment-daily` pm2 job (`api/ecosystem.enrollment.config.js`, which closes homes of customers who left) is on the server but NOT started. Starting it is a separate yes.
- The server's `.env` settings listed in the 2026-12-24 enrollment-and-delivery report are still unchecked.

## Rollback

`python deploy/release.py rollback --to 56833bd3` rolls back the code only. 087's columns and tables stay in the database; restore the backup above to remove them.
