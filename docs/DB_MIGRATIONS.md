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


| `050_future_contract_type.sql` | ⛔ **SUPERSEDED by 051** — do not apply on any environment. Written before MCP/MCP2/Unknown were defined. Per the no-edit-numbered-migrations rule this file is left as-is as a historical record; apply `051` instead. | Never applied — superseded | Do not run. Apply `051` instead. |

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
| 2026-12-21 | `073_replies_stop_emails.sql` | Run on `energyapp` with the tester update to `11724a3`; user confirmed. Full backup first: `/root/energyapp-before-2026-12-21.sql` (4.2 GB, dump completed). No errors. |
| 2026-12-21 | `074_ar_snapshot_adjustments.sql` | Same update, no errors. |
| 2026-12-21 | `075_collections_rulebook.sql` | Same update, no errors; `collections_rules` and `collections_agent_settings` seen on live. The Rulebook starts empty there. |
| 2026-12-21 | `076_tester_access_until.sql` | Same update, no errors; `users.access_until` seen on live. The one existing tester got an end date of 2027-01-04. |
| 2026-12-23 | `043_add_addition_billing_link.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 3 change(s) present |
| 2026-12-23 | `044_add_reporting_views.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 9 change(s) present |
| 2026-12-23 | `045_add_must_change_password_to_users.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 1 change(s) present |
| 2026-12-23 | `047_create_reference_sync_tables.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 2 change(s) present |
| 2026-12-23 | `048_create_portfolio_contracts.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 7 change(s) present. Not checked by the tool: 3 INSERT statement(s): data changes (not checked); 3 DELETE statement(s): data changes (not checked) |
| 2026-12-23 | `049_add_contract_start_date_to_portfolio_contracts.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 1 change(s) present |
| 2026-12-23 | `056_create_rep_load_shape.sql` | energyapp: run by hand (found on live 2026-12-23; user: leave 050, apply rest); checked 2026-12-23, 1 change(s) present |
| 2026-12-23 | `051_portfolio_view_full_types.sql` | energyapp: run by the deploy tool 2026-12-23T10:04, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz` |
| 2026-12-23 | `052_portfolio_contracts_trigger_sync_normalization.sql` | energyapp: run by the deploy tool 2026-12-23T10:04, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: 2 INSERT statement(s): data changes (not checked); 3 DELETE statement(s): data changes (not checked) |
| 2026-12-23 | `077_create_account_ledger.sql` | energyapp: run by the deploy tool 2026-12-23T10:06, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz` |
| 2026-12-23 | `078_cancel_rebill.sql` | energyapp: run by the deploy tool 2026-12-23T10:07, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: edi_867_usage: a column's type/default/enum is changed (not checked); edi_810_line_items: a column's type/default/enum is changed (not checked); billing_periods: a column's type/default/enum is changed (not checked); invoices: a column's type/default/enum is changed (not checked) |
| 2026-12-23 | `079_cancel_rebill_bucket.sql` | energyapp: run by the deploy tool 2026-12-23T10:07, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: invoices: a column's type/default/enum is changed (not checked) |
| 2026-12-23 | `080_cancel_rebill_old_amount.sql` | energyapp: run by the deploy tool 2026-12-23T10:08, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz` |
| 2026-12-23 | `081_due_days_late_fee.sql` | energyapp: run by the deploy tool 2026-12-23T10:08, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: account_ledger: a column's type/default/enum is changed (not checked) |
| 2026-12-23 | `082_tdsp_contacts.sql` | energyapp: run by the deploy tool 2026-12-23T10:09, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked) |
| 2026-12-23 | `084_live_period_unique_key.sql` | energyapp: run by the deploy tool 2026-12-23T10:10, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz` |
| 2026-12-23 | `054_add_load_profiles_master_entries.sql` | energyapp: run by the deploy tool 2026-12-23T10:05, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked). checked in live dump 2026-12-23T06:43Z; user: check them now -- then mark it applied when done |
| 2026-12-23 | `055_add_load_profiles_master_entries_2.sql` | energyapp: run by the deploy tool 2026-12-23T10:06, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked). checked in live dump 2026-12-23T06:43Z; user: check them now -- then mark it applied when done |
| 2026-12-23 | `083_tdsp_contacts_collation.sql` | energyapp: run by the deploy tool 2026-12-23T10:09, backup `/root/deploy-backups/energyapp-20261223-090610.sql.gz`. checked in live dump 2026-12-23T06:43Z; user: check them now -- then mark it applied when done |
| 2026-12-24 | `085_enrollment_homes_and_bundled.sql` | energyapp: run by the deploy tool 2026-12-24T10:34, backup `/root/deploy-backups/energyapp-20261224-102859.sql.gz`. Not checked by the tool: enrollment_masterroll: a column's type/default/enum is changed (not checked) |
| 2026-12-24 | `086_invoice_delivery.sql` | energyapp: run by the deploy tool 2026-12-24T10:34, backup `/root/deploy-backups/energyapp-20261224-102859.sql.gz` |
| 2026-12-24 | `087_enrollment_lifecycle.sql` | energyapp: run by the deploy tool 2026-12-24T11:08, backup `/root/deploy-backups/energyapp-20261224-110344.sql.gz` |
| 2026-12-24 | `088_enrollment_audit_marks.sql` | energyapp: run by the deploy tool 2026-12-24T18:27, backup `/root/deploy-backups/energyapp-20261224-182233.sql.gz` |
| 2026-12-24 | `089_users_last_login.sql` | energyapp: run by the deploy tool 2026-12-24T18:27, backup `/root/deploy-backups/energyapp-20261224-182233.sql.gz` |
| 2026-12-24 | `090_enrollment_agent.sql` | energyapp: run by the deploy tool 2026-12-24T18:27, backup `/root/deploy-backups/energyapp-20261224-182233.sql.gz` |
| 2026-12-25 | `091_billing_agent.sql` | energyapp: run by the deploy tool 2026-12-25T09:42, backup `/root/deploy-backups/energyapp-20261225-093737.sql.gz` |
| 2027-01-01 | `092_enrollment_calls.sql` | energyapp: run by the deploy tool 2027-01-01T13:47, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `093_enrollment_outside.sql` | energyapp: run by the deploy tool 2027-01-01T13:48, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `094_payments_waiting.sql` | energyapp: run by the deploy tool 2027-01-01T13:49, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `095_payment_posting_runs.sql` | energyapp: run by the deploy tool 2027-01-01T13:50, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `096_adjustments.sql` | energyapp: run by the deploy tool 2027-01-01T13:52, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked) |
| 2027-01-01 | `097_payment_split.sql` | energyapp: run by the deploy tool 2027-01-01T13:53, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `098_payment_files.sql` | energyapp: run by the deploy tool 2027-01-01T13:54, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `099_payment_audit_agent.sql` | energyapp: run by the deploy tool 2027-01-01T13:55, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked); 1 UPDATE statement(s): data changes (not checked) |
| 2027-01-01 | `100_ice_prices_heat_rates.sql` | energyapp: run by the deploy tool 2027-01-01T13:56, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `101_settlement_codes_data_formulas.sql` | energyapp: run by the deploy tool 2027-01-01T13:58, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked) |
| 2027-01-01 | `104_deal_entry.sql` | energyapp: run by the deploy tool 2027-01-01T18:04, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: hedge_book: a column's type/default/enum is changed (not checked) |
| 2027-01-01 | `105_oversight_log.sql` | energyapp: run by the deploy tool 2027-01-01T18:09, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `106_sleeve_fee.sql` | energyapp: run by the deploy tool 2027-01-01T18:10, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `110_portfolio_agent_questions.sql` | energyapp: run by the deploy tool 2027-01-01T18:16, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz` |
| 2027-01-01 | `102_settlement_invoice_formulas.sql` | energyapp: run by the deploy tool 2027-01-01T13:59, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked). row check on live 2027-01-01: settlement_formulas total 58, fixed_as 8, old_name 0, admin_fee 3, shared_recs 1, losses 5 |
| 2027-01-01 | `103_settlement_admin_fee_recs_make_whole.sql` | energyapp: run by the deploy tool 2027-01-01T18:02, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked); 1 UPDATE statement(s): data changes (not checked). row check on live 2027-01-01: settlement_formulas total 58, fixed_as 8, old_name 0, admin_fee 3, shared_recs 1, losses 5 |
| 2027-01-01 | `107_settlement_one_supplier_adder.sql` | energyapp: run by the deploy tool 2027-01-01T18:12, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 8 UPDATE statement(s): data changes (not checked). row check on live 2027-01-01: settlement_formulas total 58, fixed_as 8, old_name 0, admin_fee 3, shared_recs 1, losses 5 |
| 2027-01-01 | `108_settlement_fixed_as_adder_name.sql` | energyapp: run by the deploy tool 2027-01-01T18:13, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 2 UPDATE statement(s): data changes (not checked). row check on live 2027-01-01: settlement_formulas total 58, fixed_as 8, old_name 0, admin_fee 3, shared_recs 1, losses 5 |
| 2027-01-01 | `109_settlement_load_and_losses.sql` | energyapp: run by the deploy tool 2027-01-01T18:15, backup `/root/deploy-backups/energyapp-20270101-134131.sql.gz`. Not checked by the tool: 1 INSERT statement(s): data changes (not checked). row check on live 2027-01-01: settlement_formulas total 58, fixed_as 8, old_name 0, admin_fee 3, shared_recs 1, losses 5 |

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
2. **A row moves to Applied only after live was checked.** Use
   `python deploy/migrate.py mark NNN`; never move a row by editing this file.
   `mark` refuses unless the ledger has a verified `migrate.py apply` of that
   file, or, for a file the user ran by hand (`--ran-by-hand "<who, when>"`),
   it reads the live schema now and finds every change the file makes. A file
   with only data changes (nothing in the schema to check) also needs
   `--user-confirmed`, passed only after the user confirms it in chat. Live
   migrations run through `/deploy` (see `docs/DEPLOY.md`), after the user's
   yes at the database stop.
3. **ALTERs on existing tables** — always call out in the migration's own
   header comment (like `041_...` does) that the live schema should be
   checked first, since this codebase's tables sometimes already have
   columns added by hand outside the migration system (e.g. `confirmation_log`
   predates migrations entirely).
4. Keep this file as the *only* place migration-apply-status lives — don't
   duplicate it in code comments or other docs.
