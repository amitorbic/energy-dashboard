# Deploy 2026-12-24: enrollment homes and billing delivery

## What went live

Server moved a80cc60b -> 56833bd3.

- b5676e9c Enrollment: home, customer ID and contracts created together; load existing customers into homes (E8); bundled contracts (migration 085)
- 56833bd3 Billing delivery: record how each bill went out (print, mail, email), Delivery page (migration 086)

## Database

- Before the migrations:
  - Nightly home-server backup `energyapp-20261224.sql.zst`: OK, checksum matches.
  - Duplicate-home check, done in that backup on the home server (user's yes): `enrollment_masterroll` had 0 rows, so no ESI ID could break 085's unique key. Only aggregates were printed.
- Live backup: `/root/deploy-backups/energyapp-20261224-102859.sql.gz`, 453 MB, intact. The first try failed because the connection to the server dropped; the retry passed.

| Migration | Result | Marked |
|---|---|---|
| 085_enrollment_homes_and_bundled.sql | ran `--out-of-order` (050 left pending by the user's decision); 14 of 14 changes on live | yes |
| 086_invoice_delivery.sql | ran `--out-of-order`; 8 of 8 changes on live | yes |

## Checks

- Local tests: 469 passed. 10 failed, all known module-gating / tenant-isolation failures from before this deploy.
- Build: PASS, without `PYTHONIOENCODING`, which confirms the a80cc60b printing fix.
- Restart: api and frontend online and steady; health check answers 200.
- Ledger: chain intact. The server has no hand-edited files.

## Not verified / open

- 085 widens `enrollment_masterroll.customer_id` from VARCHAR(10) to VARCHAR(20). The tool doesn't check type changes, and nobody checked the type on live after the migration.
- The Delivery page refuses bills until `enrollment_masterroll.bill_mode` exists (gap E9). It went live this way; the user didn't answer whether that's OK.
- Live now has these billing changes:
  - on bundled contracts, TDSP charges are not passed through to the bill;
  - a period with both bundled and non-bundled contracts is held.

  The user didn't answer the auditor's approval question separately; they asked for the whole deploy.
- The server's `.env` wasn't checked for `BILL_EMAIL_SEND`, `BILL_EMAIL_TEST_TO`, `DEFAULT_CONTRACT_RATE` or `DEFAULT_CONTRACT_YEARS`. Bill email is refused when they are missing.
- No existing customers have been loaded into homes yet (the /enrollment/existing page is run by hand). Until they are, live bills are still held as "no customer ID".
- 050 is still pending, by the user's choice.

## Rollback

`python deploy/release.py rollback --to a80cc60b` rolls back the code only. Columns 085 and 086 added stay in the database; restore the backup above to remove them.
