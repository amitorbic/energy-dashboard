# Database Migrations — Tracking & How to Apply

Single source of truth for which schema changes are live vs. only local.
Every migration is a plain SQL file under `api/migrations/`, numbered and
never edited after the fact (a fix to an already-numbered migration is a
new, later-numbered file). Nothing in this repo runs migrations
automatically — every file is written for manual review, then run by hand.

## Environments

| | Local (dev) | Live |
|---|---|---|
| Host | this machine | VPS, via SSH |
| App path | `C:\AmeriPower` | `/var/www/energyapp/` |
| DB name | `u972964962_orbic` (see `api/.env`) | `energyapp` |
| DB access | local MySQL, `api/.env` creds | `mysql` CLI on the VPS (SSH in first) |

## How to apply a migration on live

```bash
ssh <your-vps-alias>
cd /var/www/energyapp/
git fetch origin && git merge --ff-only origin/master   # new migration file(s) + code; never plain `git pull`
cat api/migrations/0NN_xxx.sql  # read it once before running — some are
                                 # destructive or ALTER an existing table
mysql -u <db_user> -p energyapp < api/migrations/0NN_xxx.sql
```

For a migration that `ALTER`s an existing table (adds columns to a table
that already has data/other columns), check the live schema first so you
don't double-add a column that's already there:

```bash
mysql -u <db_user> -p energyapp -e "DESCRIBE confirmation_log;"
```

If the app is also deployed via a process manager (pm2 / systemd / etc.),
remember the code restart is separate from the DB step above — a new
migration alone doesn't restart the app.

## Checking whether a DB actually has every migration applied

`api/scripts/provision_tenant.py` now includes a `step_verify_source_migrations()`
pre-flight check: before cloning schema into a new tenant, it statically parses
every file in `api/migrations/` (excluding the master-DB-only
ones, 001, 042, and 046) into the tables/columns they expect, then runs `SHOW TABLES`
/ `SHOW COLUMNS` against the configured source DB and refuses to proceed if
anything is missing. It's a structural check, not a migration runner — it
can't replace this doc as the source of truth on *live*, but it's a real,
reproducible way to check a DB you can actually connect to (e.g. local dev)
without going table-by-table by hand. Running it against the local dev DB on
2026-09-22 is how migrations 032, 033, and 039 were found to be missing (see
Pending table above) rather than merely "unverified."

**2026-09-23 update:** 032, 033, 039, and 043 were applied for real to the
local dev DB (`u972964962_orbic`) — see the Pending table below for details
and the full mysqldump backup taken first. Re-running
`step_verify_source_migrations()` afterward now **passes** against
`u972964962_orbic` with no missing tables/columns reported. None of the four
have been run on live yet — that's still a separate, later step; see the
"Command (live)" column in each row below.

## Pending — not yet confirmed applied to live

| Migration | What it does | Local | Command (live) |
|---|---|---|---|
| `032_create_ercot_dam_spp.sql` | Creates `ercot_dam_spp` (ERCOT day-ahead market settlement point prices). Portfolio/forecasting-relevant. | ✅ **Applied to local dev 2026-09-23** (`u972964962_orbic`) — full DB backup taken first: `backups/u972964962_orbic_pre_migrations_032_033_039_043_20260923_102516.sql`. Verified via `DESCRIBE ercot_dam_spp`. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/032_create_ercot_dam_spp.sql` |
| `033_create_ercot_rtm_spp.sql` | Creates `ercot_rtm_spp` (ERCOT real-time market settlement point prices). Portfolio/forecasting-relevant. | ✅ **Applied to local dev 2026-09-23**, same backup/verification as 032 above. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/033_create_ercot_rtm_spp.sql` |
| `039_create_email_reply_approval_queue.sql` | Creates `email_reply_approval_queue` and `email_reply_timeline` (with its FK to the queue table). | ✅ **Applied to local dev 2026-09-23**, same backup. Verified both tables exist and the FK constraint (`fk_ert_queue_item`) is in place via `SHOW CREATE TABLE`. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/039_create_email_reply_approval_queue.sql` |
| `042_create_tenant_modules.sql` | Creates `tenant_modules` (rep_id, module_key, enabled) in the **master** DB (`orbic_master`, renamed from `ameripower_master` — see 046 below), not `energyapp` — entitlements for the ORBIC Sales/Operations/Portfolio/Audit product split. Part of `docs/ORBIC_PRODUCT_MODULARIZATION_SCOPE.md`. Fail-open: no rows for a rep_id = all modules enabled, so no existing tenant is affected until rows are inserted. | not run locally (also never was, against the old `ameripower_master` name) | `mysql -u <db_user> -p orbic_master < api/migrations/042_create_tenant_modules.sql` |
| `046_create_orbic_master.sql` | Renames the master DB from `ameripower_master` to `orbic_master` to match current branding — recreates `reps` under the new name for fresh installs. `001_create_reps_table.sql` is left untouched as historical record, per the no-edit-numbered-migrations rule. | ✅ **Applied to local dev 2026-09-24** — `orbic_master` created as a real schema+data copy of `ameripower_master` (one-off Python/aiomysql script, not this migration file, since the old DB already had live rows: 3 rows in `reps`, verified row-count match after copy; `tenant_modules` did not exist locally so nothing to copy there). Code defaults (`master_db.py`, `provision_tenant.py`), `api/.env`, the one local tenant `.env` (`provisioned_envs/your-test-subdomain.env`), and all doc references updated to `orbic_master`. Verified via a disposable test tenant provisioned end-to-end against `orbic_master`, plus the existing `your-test-subdomain` tenant backend still booting/logging in fine (see verification note below). Old `ameripower_master` DB was then dropped locally. **Live 2026-12-19:** `orbic_master` created as a copy of `ameripower_master` (one row, checked identical) and `MASTER_DB_NAME` switched, by script, not by this file; the old database is kept as a backup. Row stays here until the user confirms. | Not applicable yet — this is local-dev-only for now; see the follow-up note below before ever running this against live. |
| `043_add_addition_billing_link.sql` | Adds `linked_cust_id`, `billing_choice` to `confirmation_log` and `bill_to_id` to `enrollment_masterroll` — carries an Addition's linked-account choice from the send-confirmation form through masterroll staging to the final `contract_renewal.bill_to_id`. Build Plan #9. | ✅ **Applied to local dev 2026-09-23**, same backup. Verified all 3 columns via `SHOW COLUMNS` — no pre-existing collisions (confirmed empty before running). **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/043_add_addition_billing_link.sql` |
| `044_add_reporting_views.sql` | Documents 9 pre-existing reporting VIEWs (`portfolio_view`, `v_account_balance`, `v_aging_buckets`, `v_approval_queue_pending`, `v_arr_exposure`, `v_bounced_payments`, `v_etf_open`, `v_missed_installments`, `v_payments_today`) used by the portfolio/collections dashboards — same "undocumented drift" pattern as `041`. Captured via `SHOW CREATE VIEW` against local dev, `DEFINER` stripped, `CREATE OR REPLACE` for idempotency. Found already present on local dev (`u972964962_orbic`), not newly created. Also fixed `step_clone_schema()` in `provision_tenant.py` to clone views (it previously only cloned `BASE TABLE`s, so no provisioned tenant ever got these 9 views — root cause of a real 500 on `/api/portfolio/summary` for every new tenant), and extended `step_verify_source_migrations()` to pre-flight-check these views exist on the source DB. | ✅ **Confirmed present on local dev 2026-09-23** (`u972964962_orbic`) — re-ran the file there (no-op, `CREATE OR REPLACE` against identical definitions). **View status on live is unknown — not yet checked, not yet run.** | `mysql -u <db_user> -p energyapp < api/migrations/044_add_reporting_views.sql` (run `SHOW FULL TABLES WHERE Table_type='VIEW';` on live first — these may already exist there undocumented, same as `041`) |
| `045_add_must_change_password_to_users.sql` | Adds `must_change_password TINYINT(1) NOT NULL DEFAULT 0` to `users` — forced password-change-on-first-login. `provision_tenant.py` sets it to 1 for the bootstrap admin it creates; existing users default to 0 and are unaffected. Enforced backend-side in `middleware/auth.py`'s `require_auth`. `users` predates the migration system, same caveat as `041`/`043` — check live schema first. **Gap found 2026-09-24**: this ALTER only ever ran against the source DB (`u972964962_orbic`) — every already-provisioned tenant DB (`tenant_*`) was missed, so `/auth/login` 500'd for every one of them (`Unknown column 'must_change_password'`) until backfilled. Not caused by, but found while verifying, the `orbic_master` rename (see `046` above). | Applied to local dev 2026-09-24 (`u972964962_orbic`), verified via `DESCRIBE users;` and via a live disposable-tenant test (see below). **Backfilled 2026-09-24 to both already-provisioned local tenant DBs** (`tenant_test_pilot_co`, `tenant_test_rep` — the only two `tenant_*` DBs that exist locally) with `must_change_password` defaulting to 0 (not 1 — these are existing users, not new bootstrap admins). Verified via a genuine `/auth/login` call against each afterward (not just a minted JWT): both return `"must_change_password": false` and a valid token. **Not yet run on live** — same gap likely exists there for any already-provisioned production tenant; needs the same backfill on live once production access is available (see `046`'s production follow-up note). | `mysql -u <db_user> -p energyapp < api/migrations/045_add_must_change_password_to_users.sql` (run `DESCRIBE users;` on live first) — **and** the same `ALTER TABLE` against every existing tenant DB on live, not just `energyapp` |
| `048_create_portfolio_contracts.sql` | Creates the standalone `portfolio_contracts` table that Portfolio reads from instead of `contract_renewal` — plus `portfolio_contracts_sync_state` (single-row per-tenant flag, `is_full_tenant`, flipped only by the explicit staff-run `POST /api/admin/portfolio-contracts/upgrade` endpoint, never inferred at login/startup) and `portfolio_contract_upgrade_discrepancies` (discrepancy log written before any clear-and-replace on upgrade). Adds `AFTER INSERT`/`AFTER UPDATE`/`AFTER DELETE` triggers on `contract_renewal` that one-way sync into `portfolio_contracts` (only when `is_full_tenant=1`), and repoints `portfolio_view` (from `044`) to read from `portfolio_contracts` instead of `contract_renewal` — this is the only touchpoint with Portfolio's read side; `controllers/portfolio.py` needs zero code changes since every one of its functions already goes through `portfolio_view`. Portfolio-only tenants populate the table via a new admin spreadsheet upload (`source='upload'`) instead; full-4-module tenants get `source='synced'` rows via the triggers. `TRUNCATE` doesn't fire triggers in MySQL, so `api/scripts/reconcile_portfolio_contracts.py` is the backstop (configured to run nightly at 2:15 AM CT via pm2 app `portfolio-contracts-reconcile` on the VPS; not verifiable from here whether it is running live; nothing runs on the dev machine) for the existing bulk-upload endpoint's `TRUNCATE TABLE contract_renewal` and any other missed write path. Two disclosed behavior changes in the repointed view: `cust_id` is always `NULL` now (not a field `portfolio_contracts` tracks — it wasn't one of the fields Portfolio's read-side functions actually need), and `contract_end_date` is a real `DATE` column rather than parsed from a varchar at read time. | ✅ **Applied to local dev 2026-09-25** to `u972964962_orbic` (source) — all 8 statements (2 tables, seed insert, discrepancy-log table, 3 triggers, repointed view) verified via direct queries and `SHOW TRIGGERS`. **Full end-to-end verification completed 2026-09-25** against a real disposable tenant (`tenant_portfolio_sync_test_co`, "Portfolio Sync Test Co", provisioned fresh — `provision_tenant.py`'s `step_clone_schema()` was extended first to clone `TRIGGER` objects, confirmed working: the provision run logged `cloned trigger: trg_portfolio_contracts_sync_ins/upd/del`): (1) uploaded a real 3-row CSV via `POST /admin/portfolio-contracts/upload`, confirmed real forecast numbers back from `GET /portfolio/summary`/`by-zone`/`customers` (unmodified `controllers/portfolio.py` — grepped for `is_full_tenant`/`TENANT_MODULES`/`portfolio_contracts`/`subscription`, zero matches in `controllers/portfolio.py` or `routers/portfolio.py`, confirming zero subscription-branching in Portfolio's 5 read-side functions: `get_portfolio_summary`, `get_portfolio_by_zone`, `get_portfolio_customers`, `get_open_position`, `get_portfolio_forecast` — these back 5 of the 11 total endpoints in `routers/portfolio.py`, the other 6 are ERCOT load/position endpoints unrelated to contract data); (2) inserted 3 deliberately mismatched `contract_renewal` rows (different rate/usage/end-date/company/type per ESI ID); (3) restarted the tenant with `TENANT_MODULES=enterprise` and called `POST /admin/portfolio-contracts/upgrade` — **found and fixed a real bug during this step**: `_SYNC_CANDIDATES_SQL` in `routers/admin_portfolio_contracts.py` used `STR_TO_DATE(contract_end_date, '%%m/%%d/%%Y')` (doubled `%%`), which is only correct when SQLAlchemy's `text()` performs DBAPI-level `%`-substitution — it only does that when the query has bind parameters, and this query has none, so the literal doubled `%%` was sent to MySQL, `STR_TO_DATE` returned `NULL` for every row, and the `IS NOT NULL` filter silently zeroed out every sync candidate (reproduced standalone with a minimal SQLAlchemy script before touching the fix, confirmed single `%` resolves it); fixed to single `%`, confirmed `reconcile_portfolio_contracts.py`'s equivalent SQL was never affected (raw `aiomysql` cursor, not SQLAlchemy `text()`, called with no `args` — no substitution attempted either way); after the fix and a clean re-run, `/upgrade` returned `discrepancies_found: 16` (every real per-field diff: rate/volume/end-date/company-name/broker-code on all 3, plus contract_type on 1 — old=upload value, new=synced value, all logged to `portfolio_contract_upgrade_discrepancies` **before** the clear-and-replace, confirmed via `GET /upgrade-report`), `upload_rows_cleared: 3`, `synced_rows_backfilled: 3`, `is_full_tenant` flipped to `1`; (4) confirmed post-upgrade `GET /portfolio/summary`/`customers` now reflect the synced (`contract_renewal`-derived) values, not the stale uploaded ones; (5) confirmed `POST /upload` now returns `409` with the exact required message `"This tenant is on the full platform — contract data now syncs automatically."`; (6) confirmed the live triggers (not just the one-time backfill) by inserting a brand-new `contract_renewal` row directly — a matching `source='synced'` row appeared with zero endpoint calls — then deleting that `contract_renewal` row and confirming the synced row was auto-removed; (7) ran `reconcile_portfolio_contracts.py --tenant-db tenant_portfolio_sync_test_co` — clean no-op on consistent state, then re-ran after manually inserting a fake orphaned `synced` row (`synced_from_serial` pointing at a nonexistent serial, simulating the `TRUNCATE`-bypasses-triggers gap since `TRUNCATE` itself is blocked here by a pre-existing FK from `contract_addon_charges`) — reconcile correctly dropped exactly that 1 orphaned row and left the 3 real synced rows untouched. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/048_create_portfolio_contracts.sql` — **and** the same file against every existing tenant DB on live (same pattern as `045`/`047`) |
| `047_create_reference_sync_tables.sql` | Creates `reference_sync_state` (tenant-side: per-table `last_synced_at`/`last_source_id`/`rows_synced`, meaningful in every tenant's own DB) and `reference_sync_source_status` (source-side: per-table `last_synced_at`/`last_source_id`/`tenants_synced`, only ever meaningfully written in the real shared source DB — a tenant's cloned copy stays permanently empty). Backs the new shared-reference-data sync pipeline (`api/scripts/sync_reference_data.py`, `api/utils/shared_reference_tables.py`) — replaces `is_stale`/threshold logic with plain comparable timestamps on both the push side and the receive side. | ✅ **Applied to local dev 2026-09-25** to `u972964962_orbic` (source) and both existing local tenant DBs (`tenant_test_pilot_co`, `tenant_test_rep`) — same "backfill every existing tenant, not just source" pattern as `045`. **Gap found 2026-09-25 while verifying (pre-existing, unrelated to this migration)**: `tenant_test_rep` was also missing 4 columns + a UNIQUE KEY on `ercot_lfc_history` from migration `030` and the 3 whole tables from migrations `034`/`035`/`036` — none of those were ever backfilled to it after creation. Table was empty (0 rows) so it was safe to apply `030`, `034`, `035`, `036` directly to `tenant_test_rep` locally to bring it in line with `u972964962_orbic`/`tenant_test_pilot_co`; no data existed to migrate. **This same drift should be checked for on live** (and any other already-provisioned live tenant) before assuming the sync pipeline will work everywhere — `SELECT *`-based sync fails loudly (not silently) per-table/per-tenant if schemas don't match, see the run log this was found from. Verified end-to-end afterward: fleet-wide `--mode incremental` sync succeeds 4/4 tenants on every registry table, source and tenant `last_synced_at`/`last_source_id` match exactly after a real sync, and `/api/risk/overall` (a live forecast endpoint) returns the real tenant-side timestamp in `data_as_of`. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/047_create_reference_sync_tables.sql` — **and** the same file against every existing tenant DB on live (see `045`'s row above for why) — **and first run `DESCRIBE ercot_lfc_history; SHOW TABLES LIKE 'ercot_%settlement%'; SHOW TABLES LIKE 'ercot_dam_capacity%';` against each live tenant to check for the same `030`/`034`/`035`/`036` drift found locally, backfilling those first if any tenant is missing them** |

| `050_future_contract_type.sql` | ⛔ **SUPERSEDED by 051** — do not apply on any environment. Written before MCP/MCP2/Unknown were defined. Per the no-edit-numbered-migrations rule this file is left as-is as a historical record; apply `051` instead. | Never applied — superseded | Do not run. Apply `051` instead. |
| `051_portfolio_view_full_types.sql` | Replaces `portfolio_view` (from `048`) with full contract-type support: Fix, Future, LMP, MTM, MCP, MCP2 each pass through as their own value; anything else (NULL, 'Default', stray synced values) becomes 'Unknown' — never silently folded into MTM. Also exposes `contract_start_date` as a view column, and gives Future-type rows with a future `contract_start_date` a status of 'future' (auto-becomes 'active' when the date arrives, no re-upload needed). Supersedes `050`. No schema column changes — `contract_type` is already VARCHAR. | ✅ **Applied 2026-10-05 to `u972964962_orbic`, `tenant_sync_verify_co`, `tenant_portfolio_sync_test_co`** — verified Unknown bucket, future status, per-type counts. **`tenant_test_pilot_co` and `tenant_test_rep` do not have migration 048 yet** (see their rows) so 051 was not applied there. **NOT yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/051_portfolio_view_full_types.sql` — **and** the same file against every existing tenant DB on live |
| `052_portfolio_contracts_trigger_sync_normalization.sql` | Replaces the three sync triggers created in `048` with versions that normalize `contract_type` before writing to `portfolio_contracts`: Default->MTM; NULL/blank+past-end->MTM; NULL/blank+future-end->Fix; NULL/blank+bad-end->Unknown; known types (case-insensitive)->canonical form; unrecognized->Unknown. Also drops and recreates `trg_portfolio_contracts_sync_del` (no logic change, required by DROP/CREATE pattern). The normalization logic is duplicated in Python at `scripts/reconcile_portfolio_contracts.py` (`_CONTRACT_TYPE_NORM_EXPR`) and the upgrade backfill in `routers/admin_portfolio_contracts.py` (`sync_map_contract_type`) — triggers cannot import Python. New NULLs are now blocked at write paths (see code changes 2026-10-05) so rules 2-3 above exist only for legacy rows. A trigger only evaluates at write time; a row synced as Fix will not auto-flip to MTM when its end_date passes; the reconcile script re-evaluates on each run. | ✅ **Applied 2026-10-05 to `u972964962_orbic`, `tenant_sync_verify_co`, `tenant_portfolio_sync_test_co`** — verified via step 4 test: Default->MTM, NULL+past->MTM, NULL+future->Fix, fixed->Fix, FIX->Fix all PASS. Trigger correctly skips rows where end_date doesn't parse (NULL or garbage). **NOT yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/052_portfolio_contracts_trigger_sync_normalization.sql` — **and** the same file against every existing tenant DB on live |
| `054_add_load_profiles_master_entries.sql` | Adds 21 missing `load_profiles_master` rows (source DB only; idempotent, keyed on `full_load_profile`). Tenants receive them via the shared reference sync. RESHIPV/RESHIWD/RESLOPV are priced under RESLOWR; BUSHIPV/BUSLOPV/BUSOGFLT/NMFLAT under BUSLOLF; BUSIDRRQ has no pricing key by design. See `docs/PORTFOLIO_CONTRACTS.md` 11.4a. | Applied to local dev 2026-10-06 to `u972964962_orbic` only (92 -> 113 rows; re-run left 113), then synced to the 4 local tenant DBs (all 113). Backup: `C:/Users/Amit/db_backups/load_profiles_master_pre054_20261006.sql`. **NOT applied to live.** | `mysql -u <db_user> -p energyapp < api/migrations/054_add_load_profiles_master_entries.sql` -- source DB only, then run `scripts/sync_reference_data.py --mode reconcile --table load_profiles_master` so every live tenant gets the rows (uploads return 503 on a tenant with an empty master) |
| `055_add_load_profiles_master_entries_2.sql` | Adds 4 more `load_profiles_master` rows (source DB only; idempotent, keyed on `full_load_profile`): BUSIDRRQ_WEST and BUSIDRRQ_FWEST (-> BUSIDRRQ_WEST, no pricing key by design), RESLOPV_FWEST (-> RESLOWR_WEST), BUSOGFLT_FWEST (-> BUSLOLF_WEST). Tenants get them via the shared sync. | Applied to local dev 2026-10-06 to `u972964962_orbic` only (113 -> 117; re-run left 117), then synced to the 4 local tenant DBs (all 117). Backup: `C:/Users/Amit/db_backups/load_profiles_master_pre055_20261006.sql`. **NOT applied to live.** | `mysql -u <db_user> -p energyapp < api/migrations/055_add_load_profiles_master_entries_2.sql` -- source DB only, then `scripts/sync_reference_data.py --mode reconcile --table load_profiles_master` |
| `049_add_contract_start_date_to_portfolio_contracts.sql` | Adds `contract_start_date DATE NULL` to `portfolio_contracts` (created in `048`) — additive `ALTER`, `048` left untouched per the no-edit-numbered-migrations rule. Backs the updated upload field list: Contract Start Date is optional in the admin CSV upload, defaulting to today's date at parse time in `routers/admin_portfolio_contracts.py` when blank (not a DB-level default, so every other write path — the `contract_renewal` sync triggers, `reconcile_portfolio_contracts.py`, the `/upgrade` backfill — just leaves it `NULL`, unchanged from before this migration, since none of those column lists mention it). Also removed `company_name`/`broker_code` from the upload path only (they stay on the table and keep populating for `source='synced'` rows exactly as before — sync/upgrade/discrepancy-check code was not touched). | ✅ **Applied to local dev 2026-09-25** to `u972964962_orbic` (source), `tenant_sync_verify_co`, and `tenant_portfolio_sync_test_co` — verified via `DESCRIBE portfolio_contracts` on all three. **Real end-to-end verification completed 2026-09-25** against `tenant_sync_verify_co` (backend restarted first — it runs plain `uvicorn.run()` with no `--reload`, so the code edit alone wasn't picked up until restart): (1) logged in for real via `POST /auth/login`; (2) `GET /template` and `/sample` both return the new 7-column header (`esi_id,load_profile,contract_rate,annual_volume,contract_type,contract_start_date,contract_end_date`), `company_name`/`broker_code` gone; (3) uploaded the regenerated 3-row sample via `POST /upload` — `{"inserted":3,"updated":0,"errors":0}`; (4) confirmed in the DB that the two blank-`contract_start_date` rows got `2026-09-25` (today) and the row with a real future date (`03/01/2027`) stored it as given, unchanged; `company_name`/`broker_code` are `NULL` on all 3 (no longer collected on upload — chose **ignore, not reject**, for either field if still present in an uploaded file: `_ALL_UPLOAD_COLS` re-selects only the current column set, so extra columns are silently dropped rather than erroring the whole file); (5) confirmed `GET /portfolio/summary`, `/by-zone`, `/customers` all reflect the 3 new rows correctly (3 zones, 2 Fix/1 LMP, correct usage/end-dates). Separately verified the sync/upgrade/discrepancy-check side was **not** broken by this change, without re-running the full `048` upgrade flow again: `_DIFF_FIELDS`, `_SYNC_CANDIDATES_SQL`, and the `/upgrade` endpoint body are byte-for-byte unchanged (grepped to confirm); live-tested the triggers directly against `tenant_portfolio_sync_test_co` (already upgraded, `is_full_tenant=1` from `048`'s verification) by inserting a fresh `contract_renewal` row — the `AFTER INSERT` trigger produced a correct `source='synced'` row with `contract_start_date` `NULL` (expected: the triggers' INSERT column lists were deliberately left untouched, so synced rows don't carry a start date yet — a disclosed gap, not a bug) — then deleted the `contract_renewal` row and confirmed the `AFTER DELETE` trigger removed the synced row, restoring the tenant to its pre-test state. One disclosed side effect: `portfolio_view.company_name`/`broker_code` will now always be `NULL` for any *new* upload row (they still populate correctly for `source='synced'` rows), so `GET /portfolio/customers` will show a blank company name for portfolio-only tenants going forward — inherent to removing those two fields from the upload path as requested, not a bug. **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/049_add_contract_start_date_to_portfolio_contracts.sql` — **and** the same file against every existing tenant DB on live (same pattern as `045`/`047`/`048`) |
| `073_replies_stop_emails.sql` | Adds `stop_emails TINYINT(1) NOT NULL DEFAULT 0` to `collections_replies` (from 066). Set when a customer asks us to stop writing **from the email address on record** (`from_address` vs `collections_accounts.customer_email`); the agent then pauses customer emails and letters, calls go on. From another or unknown address nothing is paused and a person checks it. | Applied to local dev 2026-12-21 (`u972964962_orbic`). **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/073_replies_stop_emails.sql` |
| `074_ar_snapshot_adjustments.sql` | Adds `debit_adj`, `credit_adj DECIMAL(12,2) NULL` to `collections_ar_snapshot` (from 060), filled from the weekly sheet's DEBIT ADJ / CREDIT ADJ columns. The agent skips the disconnect notice when the bill is paid and only adjustments or fees are open (keeps reminding). Older sheets stay NULL = no adjustments known. | Applied to local dev 2026-12-21 (`u972964962_orbic`). **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/074_ar_snapshot_adjustments.sql` |
| `075_collections_rulebook.sql` | New tables `collections_rules` (rules the company teaches the collections agent; draft → approved → retired, with the agent's reading and who approved) and `collections_agent_settings` (per company: which AI reads emails and rules, LOCAL or OPENAI). Nothing else altered. | Applied to local dev 2026-12-21 (`u972964962_orbic`). **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/075_collections_rulebook.sql` |
| `076_tester_access_until.sql` | Adds `users.access_until DATE NULL`: the last day a tester login (role 9) works; NULL = no end date (every other login). Testers that already exist get 14 days from the day it runs. Set by `scripts/create_tester.py` (`add --days`, `extend`), checked on every request in `utils/tester_access.py`. | Applied to local dev 2026-12-21 (`u972964962_orbic`). **Not yet run on live.** | `mysql -u <db_user> -p energyapp < api/migrations/076_tester_access_until.sql` |

## Applied to live — log

| Date | Migration | Notes |
|---|---|---|
| 2026-09-22 | `041_add_confirmation_log_start_date_flags.sql` | Found already present on live via `DESCRIBE confirmation_log` — all 12 flag columns existed with matching types/defaults before the file was ever run. No ALTER was executed; logged as applied because live already matches the target schema. |
| 2026-12-17 | `057_create_rep_load_level.sql` | Run on `energyapp` (the only active tenant in `ameripower_master.reps`) as part of the user's deploy; user confirmed all deploy steps done. |
| 2026-12-17 | `058_create_ercot_lfc_model.sql` | Run on `energyapp` (the only active tenant), same deploy. A second tenant will need both files run against its DB before the reference-data sync can copy `ercot_lfc_model` to it. |
| 2026-12-19 | `059_collections_account_key_index.sql` | Run by the user as part of the tester deploy; index `idx_acct_esiid` seen on live. |
| 2026-12-19 | `060_create_collections_ar_snapshots.sql` | Same deploy; its three tables seen on live. |
| 2026-12-19 | `067_restore_collections_keys.sql` | Run between the two halves of 061. `id` is now `PRI`/`auto_increment` and `total_due` is `STORED GENERATED`. |
| 2026-12-19 | `061_create_collections_next_actions.sql` | Run in two halves: the `ALTER` went in, then the `CREATE TABLE` failed because `collections_accounts` had no primary key. The second half was run after 067. Do not run the whole file again on live. |
| 2026-12-19 | `062_create_collections_outbox.sql` | Same deploy, no errors. |
| 2026-12-19 | `063_create_collections_agent_runs.sql` | Same deploy, no errors. |
| 2026-12-19 | `064_create_collections_calls.sql` | Same deploy, no errors. |
| 2026-12-19 | `065_add_collections_account_language.sql` | Same deploy, no errors. |
| 2026-12-19 | `066_create_collections_replies.sql` | Same deploy, no errors. |
| 2026-12-19 | `068_restore_reporting_views.sql` | Run last. All eight `v_*` are real views. |
| 2026-12-20 | `053_contract_renewal_unsynced_view.sql` | Run on `energyapp`, the only active tenant; user confirmed. Full backup first: `/root/backup-before-keys/energyapp.sql.gz`. The five files ran in the order listed here, after passing twice on a copy of live. A DB that lost its keys needs the same order, with `067` before `069`. |
| 2026-12-20 | `071_complete_source_for_new_tenants.sql` | `bne_log` and `msp_log` now have `mills`; `tdsp_meter_read_calendar` created (empty). Covers what 002 and 040 had missed on live. |
| 2026-12-20 | `069_clean_rows_before_keys.sql` | Removed 9,402 older copies from `customer_forecast_dates` (21,295 → 11,893 rows) and 192 exact copies from `ercot_load_history`; rows saved with id 0 in eight tables got real numbers. |
| 2026-12-20 | `072_contract_renewal_auto_number.sql` | `contract_renewal.serial` numbers itself again. Must come before `070`: without it MySQL 8 stops `070` halfway (error 1833). If that happens, run `072`, then `070` again. |
| 2026-12-20 | `070_restore_remaining_keys.sql` | 326 keys added on 123 tables in 78 seconds; `billing_php_comparison` skipped (not on live). `api/scripts/check_missing_keys.sql` finds nothing missing afterwards. Six tables have no primary key by design (`comm_bank_new`, five `prior_*`). |

## Migrations 001–040 — presumed live (unverified)

These predate this tracking doc. I have no way to check the live DB from
here, so these are listed as **presumed applied** only because the app has
been running in production against them — not confirmed. If anything in
this range is in doubt, verify on the VPS with `DESCRIBE <table>` /
`SHOW TABLES LIKE '<name>'` before trusting this list, then update the
status here.

| # | File | Presumed live? |
|---|---|---|
| 001 | create_reps_table.sql | ✅ unverified |
| 002 | rename_mills_columns.sql | ⛔ not run on `bne_log`, `msp_log` on live (checked 2026-12-20) — done by 071 on 2026-12-20 |
| 003 | create_billing_engine_tables.sql | ✅ unverified |
| 004 | ercot_charge_code_reference.sql | ✅ unverified |
| 005 | add_is_taxable_to_charge_mappings.sql | ✅ unverified |
| 006 | fix_is_per_unit_tdsp_charge_mappings.sql | ✅ unverified |
| 007 | add_is_taxable_to_billing_period_charges.sql | ✅ unverified |
| 008 | tax_rates_and_invoice_subtotals.sql | ✅ unverified |
| 009 | add_energy_charge_to_billing_periods.sql | ✅ unverified |
| 010 | rebuild_tax_jurisdiction_rates.sql | ✅ unverified |
| 011 | add_premise_county_to_contract_renewal.sql | ✅ unverified |
| 012 | add_msc043_charge_mapping.sql | ✅ unverified |
| 013 | add_addon_total_to_invoices.sql | ✅ unverified |
| 014 | add_tax_exempt_flags_to_contract_renewal.sql | ✅ unverified |
| 015 | create_gros_tax_rates.sql | ✅ unverified |
| 016 | create_enrollment_masterroll.sql | ✅ unverified |
| 017 | create_addon_charge_tables.sql | ✅ unverified |
| 018 | create_esi_id_master.sql | ✅ unverified |
| 019 | add_esi_id_master_indexes.sql | ✅ unverified |
| 020 | add_posted_status_to_invoices.sql | ✅ unverified |
| 021 | invoice_sequence_tracker.sql | ✅ unverified |
| 022 | create_mtm_tables.sql | ✅ unverified |
| 023 | create_weather_to_load_zone.sql | ✅ unverified |
| 024 | create_portfolio_load_tables.sql | ✅ unverified |
| 025 | create_ercot_forecast_tables.sql | ✅ unverified |
| 026 | create_ercot_shape_tables.sql | ✅ unverified |
| 027 | create_forecast_engine_tables.sql | ✅ unverified |
| 028 | create_customer_forecast_tables.sql | ✅ unverified |
| 029 | create_forecast_checkpoints.sql | ✅ unverified |
| 030 | add_smart_save_columns.sql | ✅ unverified |
| 031 | create_risk_tables.sql | ✅ unverified |
| 032 | create_ercot_dam_spp.sql | ⛔ moved to Pending — applied to local dev 2026-09-23, not yet live, see above |
| 033 | create_ercot_rtm_spp.sql | ⛔ moved to Pending — applied to local dev 2026-09-23, not yet live, see above |
| 034 | create_ercot_rtm_settlement_prices.sql | ✅ unverified |
| 035 | create_ercot_dam_settlement_prices.sql | ✅ unverified |
| 036 | create_ercot_dam_capacity_prices.sql | ✅ unverified |
| 037 | create_ercot_weather_tables.sql | ✅ unverified |
| 038 | redesign_ercot_weather_zone_temp.sql | ✅ unverified |
| 039 | create_email_reply_approval_queue.sql | ⛔ moved to Pending — applied to local dev 2026-09-23, not yet live, see above |
| 040 | create_tdsp_meter_read_calendar.sql | ⛔ not on live (checked 2026-12-20) — done by 071 on 2026-12-20 |

If you (the user) know for a fact some of these were never run on live,
say so and I'll move them into the Pending table above instead.

---

## Protocol for Claude (read this before touching `api/migrations/`)

1. **New migration file** → add a row to the *Pending* table above: file
   name, one-line description of what it does, and the exact `mysql ...`
   command to run it. Do this in the same turn you create the migration.
2. **Never mark a row Applied yourself.** Only the user runs SQL against
   live (they SSH into the VPS by hand). When they say something like "ran
   041 on live" / "done" / "applied it", move that row from *Pending* to
   the *Applied to live* log with today's date, and remove it from
   *Pending*.
3. **ALTERs on existing tables** — always call out in the migration's own
   header comment (like `041_...` does) that the live schema should be
   checked first, since this codebase's tables sometimes already have
   columns added by hand outside the migration system (e.g. `confirmation_log`
   predates migrations entirely).
4. Keep this file as the *only* place migration-apply-status lives — don't
   duplicate it in code comments or other docs.
