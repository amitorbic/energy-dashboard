# Deploy 2026-12-23: billing engine, migrations 051–084

**Live now:** 187c31e8. **Rollback version (code only):** 11724a39, via
`python deploy/release.py rollback --to 11724a39`. Rolling back the code does
not roll back the database: that needs the backup below restored by hand.

## Commits that went live (11724a39 → 187c31e8)

- d94cdd1 Migrations 073-076 are now on the live server
- 8f9d866 Billing: account ledger, cancel/rebill, late fees, due days and bill PDFs
- cf0da44 Daily pulls: fetch ERCOT market prices
- cabb970 Payment-risk model (collections_score): code and tests
- 0bb2f10 Pages: read the admin role after load to stop hydration errors
- a404b57 Deploy and backup tools: checked releases, live migrations, nightly backups
- 70a55ab Billing: put back one live row per ESI + period (migration 084)
- e4b7532 Cancel/rebill: refuse a rebill whose dates already have a live replacement
- 187c31e Rules: do only what was asked; describe extra fixes and wait for the user's yes

The server pull kept its hand edit of `app/package-lock.json` in
`/root/deploy-backups/server-edits-20261223-084532.patch` before discarding it.

## Database (live `energyapp`)

Backup taken first: `/root/deploy-backups/energyapp-20261223-090610.sql.gz`
(453 MB, gzip intact, dump finished). Last night's off-server copy
(`energyapp-20261223.sql.zst`, checksum matched) is on the home server.

| Migration | Result |
|---|---|
| 043, 044, 045, 047, 048, 049, 056 | Already on live, never logged; the tool re-checked live and marked them (`--ran-by-hand`) |
| 050 | Left pending on purpose (user: "leave 050"). Live's portfolio view had 050's shape before 051 replaced it |
| 051, 052 | Applied (`--allow-present`, `--out-of-order`), verified, marked |
| 054, 055 | Applied; the tool can't check data rows, so **not marked** yet. None of their 25 profiles were on live before (last night's dump) |
| 077, 078, 079, 080, 081, 082, 084 | Applied (`--out-of-order`), verified, marked |
| 083 | Applied; collation change the tool can't check, so **not marked** yet |

`--out-of-order` on every apply because 050 stays pending; user's words
quoted to the agent each time.

## Checks

- Code: PC, GitHub and server all on 187c31e8; 0 hand-edited files on the server.
- Frontend build passed; pm2 energyapp-api and energyapp-frontend online and
  steady; `/health` answers 200.
- `migrate.py status`: 80 logged, 4 pending (050, 054, 055, 083).
- `ledger.py verify`: chain intact.
- Before the deploy: full pytest 442 passed, 10 failed (known failures in
  module gating and tenant isolation, also failing at 11724a39).

## Not verified / open

- 054, 055, 083: applied, unmarked until checked (e.g. against tonight's dump).
- `scripts/sync_reference_data.py --mode reconcile --table load_profiles_master`
  (sends the 25 new profiles to tenant DBs) not run.
- Column type/enum changes in 078, 079, 081 not checked by the tool (ran without error).
- 084's two duplicate-row SELECTs and 079's "no cancelled invoices" check not run
  (no tool command); the old unique key was in place until 078 ran, minutes before.
- 042 and 046 (master DB migrations) still in the Pending table; `migrate.py`
  doesn't check the master DB.
- `release.py build` crashes printing the build output on a Windows console
  unless `PYTHONIOENCODING=utf-8` is set (`deploy/common.py` `say()`); not changed.
