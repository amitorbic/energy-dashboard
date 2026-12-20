--
-- 070: put back the keys that the rest of the live tables lost.
--
-- Same cause as 067: the live import stopped before its last section, where
-- primary keys, AUTO_INCREMENT, indexes and foreign keys are added. 067 fixed
-- the Past Due, payment, users and broker tables. This file covers the other
-- tables (183 of them: customers, enrollment, commission, pricing,
-- billing, ercot_* and so on). The list was read from the development database.
--
-- Adds only what is missing, and changes no rows. A table or column that is not
-- on this database is skipped, and so is a key that exists with other columns;
-- both are listed at the end. Safe to run again, also after an error.
--
-- It looks for repeated or empty ids, repeated values in unique keys, and
-- child rows without a parent BEFORE changing anything. If it finds any, it
-- lists them and stops with nothing changed.
--
-- Before running:
--   1. Run 067 first, then 069 (it clears the repeated rows this one stops at).
--   2. Take a backup (mysqldump).
--   3. Run api/scripts/check_missing_keys.sql. It only reads.
-- Run it as the MySQL root user: MySQL 8 lets only an administrator change
-- innodb_strict_mode. With another user it stops at once, with nothing changed.
-- Each table is rebuilt and cannot be written to meanwhile, so run it at a
-- quiet time. esi_id_master can take many minutes if it is fully loaded.
--
-- Left out on purpose: comm_bank_new and the five prior_* tables have no
-- primary key on the development database either. forecast.sno_2 is a second
-- copy of the unique key sno.

-- Copying a table must not trip over old '0000-00-00' dates or renumber an id 0.
SET @old_sql_mode = @@SESSION.sql_mode;
SET SESSION sql_mode = 'NO_AUTO_VALUE_ON_ZERO';
-- comm_bank is so wide that strict mode refuses to rebuild it ("Row size too large").
SET @old_strict = @@SESSION.innodb_strict_mode;
SET SESSION innodb_strict_mode = OFF;
SET SESSION group_concat_max_len = 100000;

DROP TEMPORARY TABLE IF EXISTS fix070_want;
DROP TEMPORARY TABLE IF EXISTS fix070_have;
DROP TEMPORARY TABLE IF EXISTS fix070_cols;
DROP TEMPORARY TABLE IF EXISTS fix070_found;
DROP TEMPORARY TABLE IF EXISTS fix070_problems;
DROP PROCEDURE IF EXISTS fix070_compare;
DROP PROCEDURE IF EXISTS fix070_check;
DROP PROCEDURE IF EXISTS fix070_apply;

-- Working lists. Temporary: they disappear when the session ends.
CREATE TEMPORARY TABLE fix070_want (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tbl VARCHAR(64) NOT NULL,
  kind VARCHAR(4) NOT NULL,            -- PK, AUTO, UQ (unique), KEY, FK
  name VARCHAR(64) NOT NULL,
  cols VARCHAR(400) NOT NULL,
  parent VARCHAR(64) NOT NULL,         -- FK only, like the next two
  parent_col VARCHAR(64) NOT NULL,
  on_delete VARCHAR(20) NOT NULL,
  col_type VARCHAR(200) NULL,          -- AUTO only: the type the column has here
  state VARCHAR(40) NOT NULL DEFAULT 'missing'
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TEMPORARY TABLE fix070_have (   -- keys this database has now
  tbl VARCHAR(64), kind VARCHAR(4), name VARCHAR(64), cols TEXT, parent VARCHAR(64), KEY (tbl)
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TEMPORARY TABLE fix070_cols (   -- columns this database has now
  tbl VARCHAR(64), col VARCHAR(70), col_type VARCHAR(2000), is_auto INT, KEY (tbl)
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

CREATE TEMPORARY TABLE fix070_found (id INT NOT NULL PRIMARY KEY, found INT NOT NULL);

CREATE TEMPORARY TABLE fix070_problems (
  table_name VARCHAR(64), key_name VARCHAR(64), problem VARCHAR(300)
) DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin;

INSERT INTO fix070_want (tbl, kind, name, cols, parent, parent_col, on_delete) VALUES
('additional_esid_template', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('additional_esid_template', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('addon_charge_type_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('addon_charge_type_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('addon_charge_type_rates', 'UQ', 'uq_actr_type_from', '`addon_type_id`, `effective_from`', '', '', ''),
('addon_charge_type_rates', 'FK', 'fk_actr_type', '`addon_type_id`', 'addon_charge_types', '`id`', 'RESTRICT'),
('addon_charge_types', 'PK', 'PRIMARY', '`id`', '', '', ''),
('addon_charge_types', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('addon_charge_types', 'UQ', 'uq_act_code', '`code`', '', '', ''),
('adjustments', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('adjustments', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('automation', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('automation', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_consumption', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_consumption', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_gas_strip', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_gas_strip', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_heat_rates', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_heat_rates', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_other_charges', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_other_charges', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_pricing', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_pricing', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('base_pricing_36_months', 'PK', 'PRIMARY', '`id`', '', '', ''),
('base_pricing_36_months', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('base_pricing_wtd', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('base_pricing_wtd', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('bill_templates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('bill_templates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('bill_templates', 'UQ', 'provider_name', '`provider_name`', '', '', ''),
('billing_email_recipients', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_email_recipients', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_email_recipients', 'UQ', 'uq_email', '`email`', '', '', ''),
('billing_exception_log', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_exception_log', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_exception_log', 'UQ', 'uq_upload_row_type', '`upload_id`, `row_type`', '', '', ''),
('billing_exception_log', 'KEY', 'idx_row_type', '`row_type`', '', '', ''),
('billing_exception_log', 'KEY', 'idx_upload_date', '`upload_date`', '', '', ''),
('billing_exception_log', 'FK', 'fk_exception_upload', '`upload_id`', 'billing_upload_log', '`id`', 'CASCADE'),
('billing_extract', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('billing_extract', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('billing_extract_raw', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('billing_extract_raw', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('billing_period_charges', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_period_charges', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_period_charges', 'KEY', 'idx_810_line', '`edi_810_line_item_id`', '', '', ''),
('billing_period_charges', 'KEY', 'idx_billing_period', '`billing_period_id`', '', '', ''),
('billing_period_charges', 'FK', 'fk_bpc_810', '`edi_810_line_item_id`', 'edi_810_line_items', '`id`', 'SET NULL'),
('billing_period_charges', 'FK', 'fk_bpc_period', '`billing_period_id`', 'billing_periods', '`id`', 'CASCADE'),
('billing_periods', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_periods', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_periods', 'UQ', 'uq_esi_period', '`esi_id`, `service_start`, `service_end`', '', '', ''),
('billing_periods', 'KEY', 'idx_867', '`edi_867_id`', '', '', ''),
('billing_periods', 'KEY', 'idx_esi_id', '`esi_id`', '', '', ''),
('billing_periods', 'KEY', 'idx_status', '`status`', '', '', ''),
('billing_periods', 'FK', 'fk_bp_867', '`edi_867_id`', 'edi_867_usage', '`id`', 'RESTRICT'),
('billing_php_comparison', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_php_comparison', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_php_comparison', 'UQ', 'uq_upload_id', '`upload_id`', '', '', ''),
('billing_php_comparison', 'KEY', 'idx_upload_date', '`upload_date`', '', '', ''),
('billing_upload_log', 'PK', 'PRIMARY', '`id`', '', '', ''),
('billing_upload_log', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('billing_upload_log', 'UQ', 'uq_upload_date', '`upload_date`', '', '', ''),
('bne_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('bne_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('break_tracking', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('break_tracking', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('break_tracking', 'KEY', 'logout_time', '`logout_time`', '', '', ''),
('break_tracking', 'KEY', 'uid', '`uid`', '', '', ''),
('broker_customer', 'PK', 'PRIMARY', '`cid`', '', '', ''),
('broker_customer', 'AUTO', 'AUTO_INCREMENT', '`cid`', '', '', ''),
('broker_logs', 'PK', 'PRIMARY', '`id`', '', '', ''),
('broker_logs', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('broker_new', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('broker_new', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('bulk_email', 'PK', 'PRIMARY', '`uid`', '', '', ''),
('bulk_email', 'AUTO', 'AUTO_INCREMENT', '`uid`', '', '', ''),
('c_data', 'PK', 'PRIMARY', '`sn`', '', '', ''),
('c_data', 'AUTO', 'AUTO_INCREMENT', '`sn`', '', '', ''),
('collections_agent_runs', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_agent_runs', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_agent_runs', 'KEY', 'ix_agent_runs_date', '`run_date`', '', '', ''),
('collections_ar_imports', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_ar_imports', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_ar_imports', 'UQ', 'uq_ar_import_asof', '`as_of`', '', '', ''),
('collections_ar_layouts', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_ar_layouts', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_ar_layouts', 'UQ', 'uq_ar_layout_fp', '`fingerprint`', '', '', ''),
('collections_ar_snapshot', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_ar_snapshot', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_ar_snapshot', 'UQ', 'uq_ar_snap_line', '`import_id`, `account_number`, `esiid`', '', '', ''),
('collections_ar_snapshot', 'KEY', 'idx_ar_snap_account', '`account_id`', '', '', ''),
('collections_ar_snapshot', 'KEY', 'idx_ar_snap_asof', '`as_of`', '', '', ''),
('collections_ar_snapshot', 'KEY', 'idx_ar_snap_key', '`account_number`, `esiid`, `as_of`', '', '', ''),
('collections_ar_snapshot', 'FK', 'fk_ar_snap_import', '`import_id`', 'collections_ar_imports', '`id`', 'CASCADE'),
('collections_calls', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_calls', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_calls', 'KEY', 'ix_calls_account', '`account_id`, `id`', '', '', ''),
('collections_calls', 'FK', 'fk_calls_account', '`account_id`', 'collections_accounts', '`id`', 'CASCADE'),
('collections_letter_modes', 'PK', 'PRIMARY', '`template_key`', '', '', ''),
('collections_next_actions', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_next_actions', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_next_actions', 'UQ', 'uq_next_action_account', '`account_id`', '', '', ''),
('collections_next_actions', 'KEY', 'ix_next_action_due', '`due_on`', '', '', ''),
('collections_next_actions', 'FK', 'fk_next_action_account', '`account_id`', 'collections_accounts', '`id`', 'CASCADE'),
('collections_outbox', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_outbox', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_outbox', 'KEY', 'idx_outbox_account', '`account_id`', '', '', ''),
('collections_outbox', 'KEY', 'idx_outbox_status', '`status`, `created_at`', '', '', ''),
('collections_outbox', 'FK', 'fk_outbox_account', '`account_id`', 'collections_accounts', '`id`', 'CASCADE'),
('collections_replies', 'PK', 'PRIMARY', '`id`', '', '', ''),
('collections_replies', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('collections_replies', 'KEY', 'fk_replies_outbox', '`outbox_id`', '', '', ''),
('collections_replies', 'KEY', 'ix_replies_account', '`account_id`, `id`', '', '', ''),
('collections_replies', 'FK', 'fk_replies_account', '`account_id`', 'collections_accounts', '`id`', 'CASCADE'),
('collections_replies', 'FK', 'fk_replies_outbox', '`outbox_id`', 'collections_outbox', '`id`', 'SET NULL'),
('comm_bank', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('comm_bank', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('comm_bank_old', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('comm_bank_old', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('comm_vendors', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('comm_vendors', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('comm_vendors_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('comm_vendors_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('commission', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('commission', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('commission_upfront', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('commission_upfront', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('confirmation_audit_log', 'PK', 'PRIMARY', '`log_id`', '', '', ''),
('confirmation_audit_log', 'AUTO', 'AUTO_INCREMENT', '`log_id`', '', '', ''),
('confirmation_emails', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('confirmation_emails', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('confirmation_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('confirmation_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('consumption', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('consumption', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('contract_addon_charges', 'PK', 'PRIMARY', '`id`', '', '', ''),
('contract_addon_charges', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('contract_addon_charges', 'UQ', 'uq_cac_contract_addon', '`contract_serial`, `addon_type_id`', '', '', ''),
('contract_addon_charges', 'KEY', 'fk_cac_addon_type', '`addon_type_id`', '', '', ''),
('contract_addon_charges', 'FK', 'fk_cac_addon_type', '`addon_type_id`', 'addon_charge_types', '`id`', 'RESTRICT'),
('contract_addon_charges', 'FK', 'fk_cac_contract', '`contract_serial`', 'contract_renewal', '`serial`', 'RESTRICT'),
('contract_renewal', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('contract_renewal', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('contract_user', 'PK', 'PRIMARY', '`uid`', '', '', ''),
('contract_user', 'AUTO', 'AUTO_INCREMENT', '`uid`', '', '', ''),
('custom_customer', 'PK', 'PRIMARY', '`cid`', '', '', ''),
('custom_customer', 'AUTO', 'AUTO_INCREMENT', '`cid`', '', '', ''),
('customer', 'PK', 'PRIMARY', '`cid`', '', '', ''),
('customer', 'AUTO', 'AUTO_INCREMENT', '`cid`', '', '', ''),
('customer_backup', 'PK', 'PRIMARY', '`cid`', '', '', ''),
('customer_backup', 'AUTO', 'AUTO_INCREMENT', '`cid`', '', '', ''),
('customer_edit_log', 'PK', 'PRIMARY', '`id`', '', '', ''),
('customer_edit_log', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('customer_edit_log', 'KEY', 'idx_contract_serial', '`contract_serial`', '', '', ''),
('customer_forecast_dates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('customer_forecast_dates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('customer_forecast_dates', 'UQ', 'uq_esid', '`esid`', '', '', ''),
('customer_forecast_dates', 'KEY', 'idx_forecast_end', '`forecast_end_date`', '', '', ''),
('customer_forecast_dates', 'KEY', 'idx_load_zone', '`load_zone`', '', '', ''),
('customer_forecast_dates', 'KEY', 'idx_weather_zone', '`weather_zone`', '', '', ''),
('customer_usage', 'PK', 'PRIMARY', '`id`', '', '', ''),
('customer_usage', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('customer_usage', 'KEY', 'idx_customer_id', '`customer_id`', '', '', ''),
('customer_usage', 'FK', 'customer_usage_ibfk_1', '`customer_id`', 'customers_new', '`id`', 'RESTRICT'),
('customers_new', 'PK', 'PRIMARY', '`id`', '', '', ''),
('customers_new', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('d_pricing_inter_mth', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('d_pricing_inter_mth', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('daily_enrollment_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('daily_enrollment_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('dam_purchases', 'PK', 'PRIMARY', '`id`', '', '', ''),
('dam_purchases', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('dam_purchases', 'UQ', 'uq_dam', '`oper_date`, `hour_ending`, `zone`', '', '', ''),
('day_ahead_data', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('day_ahead_data', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('deposit', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('deposit', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('edi_810_line_items', 'PK', 'PRIMARY', '`id`', '', '', ''),
('edi_810_line_items', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_billing_period', '`billing_period_id`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_charge_code', '`charge_code`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_doc_tracking', '`document_tracking_number`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_edi_file', '`edi_file_id`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_esi_id', '`esi_id`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_mapping', '`mapping_id`', '', '', ''),
('edi_810_line_items', 'KEY', 'idx_status', '`status`', '', '', ''),
('edi_810_line_items', 'FK', 'fk_810_billing_period', '`billing_period_id`', 'billing_periods', '`id`', 'SET NULL'),
('edi_810_line_items', 'FK', 'fk_810_edi_file', '`edi_file_id`', 'edi_files', '`id`', 'RESTRICT'),
('edi_810_line_items', 'FK', 'fk_810_mapping', '`mapping_id`', 'tdsp_charge_mappings', '`id`', 'SET NULL'),
('edi_867_usage', 'PK', 'PRIMARY', '`id`', '', '', ''),
('edi_867_usage', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('edi_867_usage', 'UQ', 'uq_doc_tracking', '`document_tracking_number`', '', '', ''),
('edi_867_usage', 'UQ', 'uq_esi_period', '`esi_id`, `service_start`, `service_end`', '', '', ''),
('edi_867_usage', 'KEY', 'idx_bp_id', '`billing_period_id`', '', '', ''),
('edi_867_usage', 'KEY', 'idx_edi_file', '`edi_file_id`', '', '', ''),
('edi_867_usage', 'KEY', 'idx_esi_id', '`esi_id`', '', '', ''),
('edi_867_usage', 'KEY', 'idx_status', '`status`', '', '', ''),
('edi_867_usage', 'FK', 'fk_867_billing_period', '`billing_period_id`', 'billing_periods', '`id`', 'SET NULL'),
('edi_867_usage', 'FK', 'fk_867_edi_file', '`edi_file_id`', 'edi_files', '`id`', 'RESTRICT'),
('edi_files', 'PK', 'PRIMARY', '`id`', '', '', ''),
('edi_files', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('edi_files', 'UQ', 'uq_interchange', '`interchange_control`', '', '', ''),
('edi_files', 'KEY', 'idx_edi_type', '`edi_type`', '', '', ''),
('edi_files', 'KEY', 'idx_file_date', '`file_date`', '', '', ''),
('edi_files', 'KEY', 'idx_status', '`status`', '', '', ''),
('edi_files', 'KEY', 'idx_tdsp_duns', '`tdsp_duns`', '', '', ''),
('email_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('email_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('email_reply_approval_queue', 'PK', 'PRIMARY', '`id`', '', '', ''),
('email_reply_approval_queue', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('email_reply_approval_queue', 'KEY', 'idx_erq_category', '`category`', '', '', ''),
('email_reply_approval_queue', 'KEY', 'idx_erq_created_at', '`created_at`', '', '', ''),
('email_reply_approval_queue', 'KEY', 'idx_erq_draft_status', '`draft_status`', '', '', ''),
('email_reply_approval_queue', 'KEY', 'idx_erq_status', '`status`', '', '', ''),
('email_reply_timeline', 'PK', 'PRIMARY', '`id`', '', '', ''),
('email_reply_timeline', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('email_reply_timeline', 'KEY', 'idx_ert_created_at', '`created_at`', '', '', ''),
('email_reply_timeline', 'KEY', 'idx_ert_event_type', '`event_type`', '', '', ''),
('email_reply_timeline', 'KEY', 'idx_ert_queue_item_id', '`queue_item_id`', '', '', ''),
('email_reply_timeline', 'FK', 'fk_ert_queue_item', '`queue_item_id`', 'email_reply_approval_queue', '`id`', 'CASCADE'),
('energy_cost', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('energy_cost', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('enrollment', 'PK', 'PRIMARY', '`esid`', '', '', ''),
('enrollment_batches', 'PK', 'PRIMARY', '`id`', '', '', ''),
('enrollment_batches', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('enrollment_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('enrollment_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('enrollment_masterroll', 'PK', 'PRIMARY', '`id`', '', '', ''),
('enrollment_masterroll', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('enrollment_masterroll', 'KEY', 'idx_batch_no', '`batch_no`', '', '', ''),
('enrollment_masterroll', 'KEY', 'idx_customer_id', '`customer_id`', '', '', ''),
('enrollment_masterroll', 'KEY', 'idx_esi_id', '`esi_id`', '', '', ''),
('enrollment_masterroll', 'KEY', 'idx_status', '`status`', '', '', ''),
('enrollment_servic_add', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('enrollment_servic_add', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('ercot_black_swan_events', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_black_swan_events', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_black_swan_events', 'UQ', 'uq_event', '`event_date`, `zone`, `hour_ending`', '', '', ''),
('ercot_charge_code_reference', 'PK', 'PRIMARY', '`code`', '', '', ''),
('ercot_charge_code_reference', 'KEY', 'idx_description', '`description`(50)', '', '', ''),
('ercot_daioutputheader', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_daioutputheader', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_daioutputheader', 'UQ', 'uq_dai_hdr', '`uiddaioutputheader`, `oper_date`, `settlement_run`', '', '', ''),
('ercot_daioutputheader', 'KEY', 'idx_dai_hdr_date', '`oper_date`', '', '', ''),
('ercot_daioutputheader', 'KEY', 'idx_dai_hdr_rec', '`saverecorder`, `oper_date`', '', '', ''),
('ercot_daioutputheader', 'KEY', 'idx_dai_hdr_rep', '`repcode`, `oper_date`', '', '', ''),
('ercot_daioutputheader', 'KEY', 'idx_dai_hdr_run', '`settlement_run`', '', '', ''),
('ercot_daioutputinterval', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_daioutputinterval', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_daioutputinterval', 'UQ', 'uq_dai_int', '`uiddaioutputinterval`, `oper_date`, `settlement_run`', '', '', ''),
('ercot_daioutputinterval', 'KEY', 'idx_dai_int_date', '`oper_date`, `settlement_run`', '', '', ''),
('ercot_daioutputinterval', 'KEY', 'idx_dai_int_hdr', '`uiddaioutputheader`, `oper_date`', '', '', ''),
('ercot_dam_capacity_prices', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_dam_capacity_prices', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_dam_capacity_prices', 'UQ', 'uq_dam_capacity_prices', '`operating_date`, `hour_ending`, `ancillary_service_type`', '', '', ''),
('ercot_dam_capacity_prices', 'KEY', 'idx_operating_date', '`operating_date`', '', '', ''),
('ercot_dam_settlement_prices', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_dam_settlement_prices', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_dam_settlement_prices', 'UQ', 'uq_dam_settlement_prices', '`operating_date`, `hour_ending`, `settlement_point`', '', '', ''),
('ercot_dam_settlement_prices', 'KEY', 'idx_operating_date', '`operating_date`', '', '', ''),
('ercot_dam_spp', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_dam_spp', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_dam_spp', 'UQ', 'uq_dam_spp', '`delivery_date`, `hour_ending`, `settlement_point`, `publish_date`, `publish_time`', '', '', ''),
('ercot_dam_spp', 'KEY', 'idx_delivery_date', '`delivery_date`', '', '', ''),
('ercot_data', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('ercot_data', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('ercot_forecast_loadzone', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_forecast_loadzone', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_forecast_loadzone', 'UQ', 'uq_lz', '`oper_date`, `hour`', '', '', ''),
('ercot_forecast_loadzone', 'KEY', 'idx_date', '`oper_date`', '', '', ''),
('ercot_forecast_loadzone', 'KEY', 'idx_year_month', '`year`, `month`', '', '', ''),
('ercot_forecast_weatherzone', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_forecast_weatherzone', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_forecast_weatherzone', 'UQ', 'uq_wz', '`oper_date`, `hour`', '', '', ''),
('ercot_forecast_weatherzone', 'KEY', 'idx_date', '`oper_date`', '', '', ''),
('ercot_forecast_weatherzone', 'KEY', 'idx_year_month', '`year`, `month`', '', '', ''),
('ercot_holidays', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_holidays', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_holidays', 'UQ', 'uq_date_name', '`holiday_date`, `holiday_name`', '', '', ''),
('ercot_holidays', 'KEY', 'idx_date', '`holiday_date`', '', '', ''),
('ercot_holidays', 'KEY', 'idx_observed', '`observed_date`', '', '', ''),
('ercot_lfc_history', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_lfc_history', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_lfc_history', 'UQ', 'uq_lfc_snapshot', '`delivery_date`, `hour_ending`, `capture_date_ct`, `capture_hour_ct`', '', '', ''),
('ercot_lfc_history', 'KEY', 'idx_dedup_helper', '`delivery_date`, `hour_ending`, `capture_date_ct`, `capture_hour_ct`, `id`', '', '', ''),
('ercot_llsoutputheader', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_llsoutputheader', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_llsoutputheader', 'UQ', 'uq_lls_hdr', '`uidllsoutputheader`, `oper_date`, `settlement_run`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_date', '`oper_date`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_method', '`method`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_prof', '`profilecode`, `oper_date`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_rep', '`repcode`, `oper_date`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_run', '`settlement_run`', '', '', ''),
('ercot_llsoutputheader', 'KEY', 'idx_lls_hdr_setlpt', '`uidsetlpoint`, `oper_date`', '', '', ''),
('ercot_llsoutputinterval', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_llsoutputinterval', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_llsoutputinterval', 'UQ', 'uq_lls_int', '`uidllsoutputinterval`, `oper_date`, `settlement_run`', '', '', ''),
('ercot_llsoutputinterval', 'KEY', 'idx_lls_int_date', '`oper_date`, `settlement_run`', '', '', ''),
('ercot_llsoutputinterval', 'KEY', 'idx_lls_int_hdr', '`uidllsoutputheader`, `oper_date`', '', '', ''),
('ercot_load_history', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_load_history', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_load_history', 'UQ', 'uq_hour', '`oper_date`, `hour_ending`, `dst_flag`', '', '', ''),
('ercot_load_history', 'KEY', 'idx_date_hour', '`oper_date`, `hour_ending`', '', '', ''),
('ercot_load_patterns', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_load_patterns', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_load_patterns', 'UQ', 'uq_pattern', '`zone`, `month_num`, `day_type`, `hour_ending`', '', '', ''),
('ercot_rtm_settlement_prices', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_rtm_settlement_prices', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_rtm_settlement_prices', 'UQ', 'uq_rtm_settlement_prices', '`operating_date`, `interval_ending`, `settlement_point`', '', '', ''),
('ercot_rtm_settlement_prices', 'KEY', 'idx_operating_date', '`operating_date`', '', '', ''),
('ercot_rtm_spp', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_rtm_spp', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_rtm_spp', 'UQ', 'uq_rtm_spp', '`interval_date`, `interval_ending_time`, `settlement_point`', '', '', ''),
('ercot_rtm_spp', 'KEY', 'idx_interval_date', '`interval_date`', '', '', ''),
('ercot_shape_loadzone', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_shape_loadzone', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_shape_loadzone', 'UQ', 'uq_shape', '`oper_date`, `hour`, `load_zone`', '', '', ''),
('ercot_shape_loadzone', 'KEY', 'idx_date', '`oper_date`', '', '', ''),
('ercot_shape_loadzone', 'KEY', 'idx_zone_year', '`load_zone`, `year`', '', '', ''),
('ercot_shape_weatherzone', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_shape_weatherzone', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_shape_weatherzone', 'UQ', 'uq_shape', '`oper_date`, `hour`, `weather_zone`', '', '', ''),
('ercot_shape_weatherzone', 'KEY', 'idx_date', '`oper_date`', '', '', ''),
('ercot_shape_weatherzone', 'KEY', 'idx_zone_year', '`weather_zone`, `year`', '', '', ''),
('ercot_weather_zone_temp', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ercot_weather_zone_temp', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ercot_weather_zone_temp', 'UQ', 'uq_weather_zone_temp', '`weather_zone`, `city`, `forecast_date`, `publish_date`', '', '', ''),
('ercot_weather_zone_temp', 'KEY', 'idx_ewzt_forecast_date', '`forecast_date`', '', '', ''),
('esi_id_master', 'PK', 'PRIMARY', '`esi_id`', '', '', ''),
('esi_id_master', 'KEY', 'idx_address_search', '`zipcode`, `city`, `address`', '', '', ''),
('esi_id_master', 'KEY', 'idx_city', '`city`', '', '', ''),
('esi_id_master', 'KEY', 'idx_duns', '`duns`', '', '', ''),
('ext_margin', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('ext_margin', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('final_quotes', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('final_quotes', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('forcast', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('forcast', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('forecast', 'PK', 'PRIMARY', '`esiid`', '', '', ''),
('forecast', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('forecast', 'UQ', 'sno', '`sno`', '', '', ''),
('forecast_baseline_dna', 'PK', 'PRIMARY', '`id`', '', '', ''),
('forecast_baseline_dna', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('forecast_baseline_dna', 'UQ', 'uq_dna', '`weather_zone`, `month`, `day_of_week`, `hour_ending`', '', '', ''),
('forecast_baseline_dna', 'KEY', 'idx_dow_hour', '`day_of_week`, `hour_ending`', '', '', ''),
('forecast_baseline_dna', 'KEY', 'idx_zone_month', '`weather_zone`, `month`', '', '', ''),
('forecast_checkpoints', 'PK', 'PRIMARY', '`id`', '', '', ''),
('forecast_checkpoints', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('forecast_checkpoints', 'UQ', 'uq_checkpoint', '`checkpoint_id`, `run_date`', '', '', ''),
('forecast_checkpoints', 'KEY', 'idx_run_date', '`run_date`', '', '', ''),
('forecast_growth_factors', 'PK', 'PRIMARY', '`id`', '', '', ''),
('forecast_growth_factors', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('forecast_growth_factors', 'UQ', 'uq_growth', '`load_zone`, `forecast_year`', '', '', ''),
('forecast_growth_factors', 'KEY', 'idx_zone_year', '`load_zone`, `forecast_year`', '', '', ''),
('future_current_year', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('future_current_year', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('future_forecast_dates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('future_forecast_dates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('future_forecast_dates', 'UQ', 'uq_esid', '`esid`', '', '', ''),
('future_forecast_dates', 'KEY', 'idx_end', '`forecast_end_date`', '', '', ''),
('future_forecast_dates', 'KEY', 'idx_load_zone', '`load_zone`', '', '', ''),
('future_forecast_dates', 'KEY', 'idx_start', '`forecast_start_date`', '', '', ''),
('future_next_1_year', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('future_next_1_year', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('future_next_2_year', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('future_next_2_year', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('future_next_year', 'PK', 'PRIMARY', '`sno`', '', '', ''),
('future_next_year', 'AUTO', 'AUTO_INCREMENT', '`sno`', '', '', ''),
('gas_strip', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('gas_strip', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('gas_strip_history', 'PK', 'PRIMARY', '`id`', '', '', ''),
('gas_strip_history', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('gros_tax_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('gros_tax_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('gros_tax_rates', 'UQ', 'uq_city', '`city_name`', '', '', ''),
('heat_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('heat_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('heat_rates', 'KEY', 'market_date', '`market_date`', '', '', ''),
('heat_rates', 'KEY', 'profile_name', '`profile_name`', '', '', ''),
('heat_rates_history', 'PK', 'PRIMARY', '`id`', '', '', ''),
('heat_rates_history', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('heat_rates_history', 'KEY', 'idx_composite', '`profile_name`, `market_date`', '', '', ''),
('heat_rates_history', 'KEY', 'idx_profile', '`profile_name`', '', '', ''),
('heat_rates_history', 'KEY', 'idx_upload_version', '`uploaded_at`', '', '', ''),
('hedge_book', 'PK', 'PRIMARY', '`id`', '', '', ''),
('hedge_book', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('hedge_book', 'UQ', 'uq_deal', '`deal_number`', '', '', ''),
('hedge_book', 'KEY', 'idx_delivery', '`delivery_start`, `delivery_end`', '', '', ''),
('hedge_book', 'KEY', 'idx_zone', '`zone`', '', '', ''),
('hr_profiles_master', 'PK', 'PRIMARY', '`id`', '', '', ''),
('hr_profiles_master', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('hr_profiles_master', 'UQ', 'ercot_hr_header', '`ercot_hr_header`', '', '', ''),
('invoice_sequence_tracker', 'PK', 'PRIMARY', '`date`', '', '', ''),
('invoices', 'PK', 'PRIMARY', '`id`', '', '', ''),
('invoices', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('invoices', 'UQ', 'uq_billing_period', '`billing_period_id`', '', '', ''),
('invoices', 'UQ', 'uq_invoice_number', '`invoice_number`', '', '', ''),
('invoices', 'KEY', 'idx_esi_id', '`esi_id`', '', '', ''),
('invoices', 'KEY', 'idx_invoice_date', '`invoice_date`', '', '', ''),
('invoices', 'KEY', 'idx_status', '`status`', '', '', ''),
('invoices', 'FK', 'fk_inv_period', '`billing_period_id`', 'billing_periods', '`id`', 'RESTRICT'),
('load_history', 'PK', 'PRIMARY', '`load_id`', '', '', ''),
('load_history', 'AUTO', 'AUTO_INCREMENT', '`load_id`', '', '', ''),
('load_profiles_master', 'PK', 'PRIMARY', '`id`', '', '', ''),
('load_profiles_master', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('load_profiles_master', 'UQ', 'full_load_profile', '`full_load_profile`', '', '', ''),
('log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('margin', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('margin', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('market_prices', 'PK', 'PRIMARY', '`id`', '', '', ''),
('market_prices', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('market_prices', 'UQ', 'uq_price', '`price_date`, `hour_ending`, `location`', '', '', ''),
('meter_fee_schedule', 'PK', 'PRIMARY', '`id`', '', '', ''),
('meter_fee_schedule', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('meter_fee_schedule', 'UQ', 'uq_fee', '`fee`', '', '', ''),
('move_out_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('move_out_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('msp_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('msp_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('mtm_results', 'PK', 'PRIMARY', '`id`', '', '', ''),
('mtm_results', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('mtm_results', 'UQ', 'uq_mtm', '`calc_date`, `deal_number`', '', '', ''),
('net_position', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('net_position', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('parsed_bills', 'PK', 'PRIMARY', '`id`', '', '', ''),
('parsed_bills', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('parsed_bills', 'KEY', 'ix_parsed_bills_esi_id', '`esi_id`', '', '', ''),
('parsed_bills', 'KEY', 'template_id', '`template_id`', '', '', ''),
('parsed_bills', 'FK', 'parsed_bills_ibfk_1', '`template_id`', 'bill_templates', '`id`', 'SET NULL'),
('parsed_contracts', 'PK', 'PRIMARY', '`id`', '', '', ''),
('parsed_contracts', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('parsed_contracts', 'KEY', 'ix_parsed_contracts_competitor_name', '`competitor_name`', '', '', ''),
('past_action', 'PK', 'PRIMARY', '`id`', '', '', ''),
('past_action', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('past_admin_comm', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_admin_comm', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_bounced_option', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_bounced_option', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_comment', 'PK', 'PRIMARY', '`id`', '', '', ''),
('past_comment', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('past_due_asap', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_due_asap', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_due_bounced', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_due_bounced', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_due_bounced2', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('past_due_bounced2', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('past_due_call', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_due_call', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_due_inactive', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_due_inactive', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_due_notification', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('past_due_notification', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('past_due_user', 'PK', 'PRIMARY', '`uid`', '', '', ''),
('past_due_user', 'AUTO', 'AUTO_INCREMENT', '`uid`', '', '', ''),
('past_option_all', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_option_all', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_paid_account', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('past_paid_account', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('past_payment', 'PK', 'PRIMARY', '`id`', '', '', ''),
('past_payment', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('payment_sheet', 'PK', 'PRIMARY', '`id`', '', '', ''),
('payment_sheet', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('plan_codes', 'PK', 'PRIMARY', '`id`', '', '', ''),
('plan_codes', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('plan_codes', 'UQ', 'uq_plan_id', '`plan_id`', '', '', ''),
('portfolio_contract_upgrade_discrepancies', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_contract_upgrade_discrepancies', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('portfolio_contract_upgrade_discrepancies', 'KEY', 'idx_discrepancies_esi_id', '`esi_id`', '', '', ''),
('portfolio_contracts', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_contracts', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('portfolio_contracts', 'UQ', 'uk_portfolio_contracts_synced_serial', '`synced_from_serial`', '', '', ''),
('portfolio_contracts', 'KEY', 'idx_portfolio_contracts_esi_id', '`esi_id`', '', '', ''),
('portfolio_contracts_sync_state', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_load_annual', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_load_annual', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('portfolio_load_annual', 'UQ', 'uq_year_zone', '`year`, `load_zone`', '', '', ''),
('portfolio_load_annual', 'KEY', 'idx_year', '`year`', '', '', ''),
('portfolio_load_annual', 'KEY', 'idx_zone', '`load_zone`', '', '', ''),
('portfolio_load_unadjusted', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_load_unadjusted', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('portfolio_load_unadjusted', 'UQ', 'uq_load', '`oper_date`, `interval_ending`, `settlement_zone`, `settlement_run`', '', '', ''),
('portfolio_load_unadjusted', 'KEY', 'idx_date_zone', '`oper_date`, `settlement_zone`', '', '', ''),
('portfolio_load_with_losses', 'PK', 'PRIMARY', '`id`', '', '', ''),
('portfolio_load_with_losses', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('portfolio_load_with_losses', 'UQ', 'uq_load', '`oper_date`, `interval_ending`, `settlement_zone`, `settlement_run`', '', '', ''),
('portfolio_load_with_losses', 'KEY', 'idx_date_zone', '`oper_date`, `settlement_zone`', '', '', ''),
('price_log', 'PK', 'PRIMARY', '`id`', '', '', ''),
('price_log', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('pricing_36', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('pricing_36', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('pricing_36_cost', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('pricing_36_cost', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('pricing_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('pricing_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('pricing_offer', 'PK', 'PRIMARY', '`id`', '', '', ''),
('pricing_offer', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('print_bill_log', 'PK', 'PRIMARY', '`sr`', '', '', ''),
('print_bill_log', 'AUTO', 'AUTO_INCREMENT', '`sr`', '', '', ''),
('prior_heat_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('prior_heat_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('prior_heat_rates', 'KEY', 'idx_market_date', '`market_date`', '', '', ''),
('prior_heat_rates', 'KEY', 'idx_profile_name', '`profile_name`', '', '', ''),
('prior_margin', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('prior_margin', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('puca_tax_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('puca_tax_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ref_profile_mappings', 'PK', 'PRIMARY', '`id`', '', '', ''),
('ref_profile_mappings', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('ref_profile_mappings', 'UQ', 'profile_key', '`profile_key`', '', '', ''),
('reference_sync_source_status', 'PK', 'PRIMARY', '`table_name`', '', '', ''),
('reference_sync_state', 'PK', 'PRIMARY', '`table_name`', '', '', ''),
('rep_load_shape', 'PK', 'PRIMARY', '`id`', '', '', ''),
('rep_load_shape', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('rep_load_shape', 'UQ', 'uq_shape', '`rep_id`, `zone`, `month`, `day_of_week`, `hour_ending`', '', '', ''),
('rep_load_shape', 'KEY', 'idx_rep_zone', '`rep_id`, `zone`', '', '', ''),
('risk_scores', 'PK', 'PRIMARY', '`id`', '', '', ''),
('risk_scores', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('risk_scores', 'UQ', 'uq_date', '`score_date`', '', '', ''),
('summary_payments', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('summary_payments', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('tax_jurisdiction_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('tax_jurisdiction_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('tax_jurisdiction_rates', 'KEY', 'idx_city_name', '`city_name`', '', '', ''),
('tax_jurisdiction_rates', 'KEY', 'idx_county_name', '`county_name`', '', '', ''),
('tax_rates', 'PK', 'PRIMARY', '`id`', '', '', ''),
('tax_rates', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('tax_rates', 'KEY', 'idx_effective', '`effective_date`, `end_date`', '', '', ''),
('tax_rates', 'KEY', 'idx_jurisdiction', '`jurisdiction_scope`', '', '', ''),
('tax_rates', 'KEY', 'idx_tax_type', '`tax_type`', '', '', ''),
('tdsp', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('tdsp', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('tdsp', 'UQ', 'unique_profile', '`profile`', '', '', ''),
('tdsp_charge_mappings', 'PK', 'PRIMARY', '`id`', '', '', ''),
('tdsp_charge_mappings', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('tdsp_charge_mappings', 'UQ', 'uq_duns_code', '`tdsp_duns`, `charge_code`', '', '', ''),
('tdsp_charge_mappings', 'KEY', 'idx_charge_code', '`charge_code`', '', '', ''),
('tdsp_charge_mappings', 'KEY', 'idx_tdsp_duns', '`tdsp_duns`', '', '', ''),
('tdsp_meter_read_calendar', 'PK', 'PRIMARY', '`id`', '', '', ''),
('tdsp_meter_read_calendar', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('tdsp_meter_read_calendar', 'UQ', 'uq_tmrc_tdsp_cycle_read', '`tdsp_name`, `bill_cycle`, `read_date`', '', '', ''),
('tdsp_meter_read_calendar', 'KEY', 'idx_tmrc_tdsp_duns', '`tdsp_duns`', '', '', ''),
('tdsp_meter_read_calendar', 'KEY', 'idx_tmrc_tdsp_year_cycle', '`tdsp_name`, `year`, `bill_cycle`', '', '', ''),
('temp_custom_pricing', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('temp_custom_pricing', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('txu', 'PK', 'PRIMARY', '`serial`', '', '', ''),
('txu', 'AUTO', 'AUTO_INCREMENT', '`serial`', '', '', ''),
('txu', 'UQ', 'unique_profile', '`profile`', '', '', ''),
('user_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('user_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('users_details', 'PK', 'PRIMARY', '`uid`', '', '', ''),
('vendors', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('vendors', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('weather_forecast', 'PK', 'PRIMARY', '`id`', '', '', ''),
('weather_forecast', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('weather_forecast', 'UQ', 'uq_weather_forecast', '`zone`, `forecast_date`, `forecast_hour`, `capture_date`', '', '', ''),
('weather_forecast', 'KEY', 'idx_wf_forecast_date', '`forecast_date`', '', '', ''),
('weather_history', 'PK', 'PRIMARY', '`id`', '', '', ''),
('weather_history', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('weather_history', 'KEY', 'idx_zone_date', '`zone`, `weather_date`, `hour_ending`', '', '', ''),
('weather_to_load_zone', 'PK', 'PRIMARY', '`weather_zone`', '', '', ''),
('weather_to_load_zone', 'KEY', 'idx_load_zone', '`load_zone`', '', '', ''),
('wel_letter_log', 'PK', 'PRIMARY', '`sid`', '', '', ''),
('wel_letter_log', 'AUTO', 'AUTO_INCREMENT', '`sid`', '', '', ''),
('zip_settlement', 'PK', 'PRIMARY', '`id`', '', '', ''),
('zip_settlement', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('zip_weather', 'PK', 'PRIMARY', '`id`', '', '', ''),
('zip_weather', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', ''),
('zipcode', 'PK', 'PRIMARY', '`id`', '', '', ''),
('zipcode', 'AUTO', 'AUTO_INCREMENT', '`id`', '', '', '');

DELIMITER $$

-- Sets the state of every wanted key: ok, missing, or why it is skipped.
CREATE PROCEDURE fix070_compare()
BEGIN
  DELETE FROM fix070_have;
  DELETE FROM fix070_cols;
  INSERT INTO fix070_have
    SELECT TABLE_NAME, IF(INDEX_NAME = 'PRIMARY', 'PK', IF(MIN(NON_UNIQUE) = 0, 'UQ', 'KEY')), INDEX_NAME,
           GROUP_CONCAT(CONCAT('`', COLUMN_NAME, '`', IF(SUB_PART IS NULL, '', CONCAT('(', SUB_PART, ')')))
                        ORDER BY SEQ_IN_INDEX SEPARATOR ', '), ''
      FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() GROUP BY TABLE_NAME, INDEX_NAME;
  INSERT INTO fix070_have
    SELECT TABLE_NAME, 'FK', CONSTRAINT_NAME, CONCAT('`', COLUMN_NAME, '`'), REFERENCED_TABLE_NAME
      FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA = DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL;
  INSERT INTO fix070_cols
    SELECT c.TABLE_NAME, CONCAT('`', c.COLUMN_NAME, '`'), c.COLUMN_TYPE, c.EXTRA LIKE '%auto_increment%'
      FROM information_schema.COLUMNS c
      JOIN information_schema.TABLES t ON t.TABLE_SCHEMA = c.TABLE_SCHEMA AND t.TABLE_NAME = c.TABLE_NAME
     WHERE c.TABLE_SCHEMA = DATABASE() AND t.TABLE_TYPE = 'BASE TABLE';

  UPDATE fix070_want SET state = 'no such table here';
  UPDATE fix070_want w JOIN (SELECT DISTINCT tbl FROM fix070_cols) c ON c.tbl = w.tbl
     SET w.state = 'no such column here';
  -- In two steps: MySQL cannot use a temporary table twice in one statement.
  DELETE FROM fix070_found;
  INSERT INTO fix070_found
    SELECT w.id, COUNT(*) FROM fix070_want w JOIN fix070_cols c ON c.tbl = w.tbl AND INSTR(w.cols, c.col) > 0 GROUP BY w.id;
  UPDATE fix070_want w JOIN fix070_found f ON f.id = w.id
     SET w.state = 'missing'
   WHERE f.found = (LENGTH(w.cols) - LENGTH(REPLACE(w.cols, '`', ''))) / 2;

  -- Same name but other columns: leave it alone and say so.
  UPDATE fix070_want w JOIN fix070_have h ON h.tbl = w.tbl AND h.name = w.name
     SET w.state = 'exists, but different'
   WHERE w.state = 'missing' AND w.kind <> 'AUTO';
  -- Same columns, whatever the name: nothing to do.
  UPDATE fix070_want w JOIN fix070_have h ON h.tbl = w.tbl AND h.cols = w.cols
     SET w.state = 'ok'
   WHERE (w.kind = 'PK' AND h.kind = 'PK') OR (w.kind = 'UQ' AND h.kind IN ('PK', 'UQ'))
      OR (w.kind = 'KEY' AND h.kind IN ('PK', 'UQ', 'KEY'))
      OR (w.kind = 'FK' AND h.kind = 'FK' AND h.parent = w.parent);
  UPDATE fix070_want w JOIN fix070_cols c ON c.tbl = w.tbl AND c.col = w.cols
     SET w.col_type = c.col_type, w.state = IF(c.is_auto, 'ok', w.state)
   WHERE w.kind = 'AUTO';
END$$

-- Reads the data behind every missing key. Changes nothing.
CREATE PROCEDURE fix070_check()
BEGIN
  DECLARE v_id INT DEFAULT 0;
  DECLARE v_kind VARCHAR(4);
  DECLARE v_tbl, v_name, v_parent, v_parent_col VARCHAR(64);
  DECLARE v_cols VARCHAR(400);
  DECLARE v_count INT;
  DELETE FROM fix070_problems;
  check_loop: LOOP
    SELECT MIN(id) INTO v_id FROM fix070_want WHERE id > v_id AND state = 'missing' AND kind IN ('PK', 'UQ', 'FK');
    IF v_id IS NULL THEN LEAVE check_loop; END IF;
    SELECT kind, tbl, name, cols, parent, parent_col INTO v_kind, v_tbl, v_name, v_cols, v_parent, v_parent_col
      FROM fix070_want WHERE id = v_id;
    IF v_kind = 'FK' THEN
      SELECT COUNT(*) INTO v_count FROM fix070_cols WHERE tbl = v_parent AND col = v_parent_col;
      IF v_count = 0 THEN
        UPDATE fix070_want SET state = 'no parent table here' WHERE id = v_id;
      ELSE
        SELECT COUNT(*) INTO v_count FROM fix070_have WHERE tbl = v_parent AND kind IN ('PK', 'UQ') AND cols = v_parent_col;
        IF v_count = 0 THEN
          SELECT COUNT(*) INTO v_count FROM fix070_want
           WHERE tbl = v_parent AND kind IN ('PK', 'UQ') AND cols = v_parent_col AND state = 'missing';
        END IF;
        IF v_count = 0 THEN
          INSERT INTO fix070_problems VALUES (v_tbl, v_name, CONCAT(v_parent, ' has no primary key: run 067 first'));
        END IF;
        SET @fix070 = CONCAT('SELECT COUNT(*) INTO @fix070_bad FROM `', v_tbl, '` WHERE ', v_cols, ' IS NOT NULL AND ',
          v_cols, ' NOT IN (SELECT ', v_parent_col, ' FROM `', v_parent, '` WHERE ', v_parent_col, ' IS NOT NULL)');
        PREPARE s FROM @fix070; EXECUTE s; DEALLOCATE PREPARE s;
        IF @fix070_bad > 0 THEN
          INSERT INTO fix070_problems VALUES (v_tbl, v_name, CONCAT(@fix070_bad, ' rows have no parent row in ', v_parent));
        END IF;
      END IF;
    ELSE
      SET @fix070 = CONCAT('SELECT COUNT(*) INTO @fix070_bad FROM (SELECT 1 FROM `', v_tbl, '` WHERE ',
        REPLACE(v_cols, ',', ' IS NOT NULL AND'), ' IS NOT NULL GROUP BY ', v_cols, ' HAVING COUNT(*) > 1) d');
      PREPARE s FROM @fix070; EXECUTE s; DEALLOCATE PREPARE s;
      IF @fix070_bad > 0 THEN
        INSERT INTO fix070_problems VALUES (v_tbl, v_name, CONCAT(@fix070_bad, ' repeated values in (', v_cols, ')'));
      END IF;
      IF v_kind = 'PK' THEN
        SET @fix070 = CONCAT('SELECT COUNT(*) INTO @fix070_bad FROM `', v_tbl, '` WHERE ',
          REPLACE(v_cols, ',', ' IS NULL OR'), ' IS NULL');
        PREPARE s FROM @fix070; EXECUTE s; DEALLOCATE PREPARE s;
        IF @fix070_bad > 0 THEN
          INSERT INTO fix070_problems VALUES (v_tbl, v_name, CONCAT(@fix070_bad, ' rows with an empty ', v_cols));
        END IF;
      END IF;
    END IF;
  END LOOP;
  SELECT COUNT(*) INTO v_count FROM fix070_problems;
  IF v_count > 0 THEN
    SELECT * FROM fix070_problems;
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '070 stopped: fix the rows listed above, then run it again. Nothing was changed.';
  END IF;
END$$

-- One ALTER per table, so each table is rebuilt once. Foreign keys come last,
-- when every parent has its key.
CREATE PROCEDURE fix070_apply()
BEGIN
  DECLARE v_tbl VARCHAR(64) DEFAULT '';
  DECLARE v_id INT DEFAULT 0;
  table_loop: LOOP
    SELECT MIN(tbl) INTO v_tbl FROM fix070_want WHERE tbl > v_tbl AND state = 'missing' AND kind <> 'FK';
    IF v_tbl IS NULL THEN LEAVE table_loop; END IF;
    SELECT CONCAT('ALTER TABLE `', v_tbl, '` ', GROUP_CONCAT(
             CASE kind WHEN 'PK' THEN CONCAT('ADD PRIMARY KEY (', cols, ')')
                       WHEN 'UQ' THEN CONCAT('ADD UNIQUE KEY `', name, '` (', cols, ')')
                       WHEN 'KEY' THEN CONCAT('ADD KEY `', name, '` (', cols, ')')
                       ELSE CONCAT('MODIFY ', cols, ' ', col_type, ' NOT NULL AUTO_INCREMENT') END
             ORDER BY id SEPARATOR ', '))
      INTO @fix070 FROM fix070_want WHERE tbl = v_tbl AND state = 'missing' AND kind <> 'FK';
    PREPARE s FROM @fix070; EXECUTE s; DEALLOCATE PREPARE s;
    UPDATE fix070_want SET state = 'added' WHERE tbl = v_tbl AND state = 'missing' AND kind <> 'FK';
  END LOOP;
  fk_loop: LOOP
    SELECT MIN(id) INTO v_id FROM fix070_want WHERE id > v_id AND state = 'missing';
    IF v_id IS NULL THEN LEAVE fk_loop; END IF;
    SELECT CONCAT('ALTER TABLE `', tbl, '` ADD CONSTRAINT `', name, '` FOREIGN KEY (', cols, ') REFERENCES `',
                  parent, '` (', parent_col, ')', IF(on_delete = 'RESTRICT', '', CONCAT(' ON DELETE ', on_delete)))
      INTO @fix070 FROM fix070_want WHERE id = v_id;
    PREPARE s FROM @fix070; EXECUTE s; DEALLOCATE PREPARE s;
    UPDATE fix070_want SET state = 'added' WHERE id = v_id;
  END LOOP;
END$$

DELIMITER ;

CALL fix070_compare();
CALL fix070_check();
CALL fix070_apply();

-- What happened. "ok" was already there; "added" is new.
SELECT state, COUNT(*) AS key_count, COUNT(DISTINCT tbl) AS table_count FROM fix070_want GROUP BY state ORDER BY state;
SELECT tbl AS skipped_table, name AS key_name, cols, state FROM fix070_want
 WHERE state NOT IN ('ok', 'added') ORDER BY tbl, id;

DROP PROCEDURE fix070_compare;
DROP PROCEDURE fix070_check;
DROP PROCEDURE fix070_apply;
DROP TEMPORARY TABLE fix070_want;
DROP TEMPORARY TABLE fix070_have;
DROP TEMPORARY TABLE fix070_cols;
DROP TEMPORARY TABLE fix070_found;
DROP TEMPORARY TABLE fix070_problems;
SET SESSION innodb_strict_mode = @old_strict;
SET SESSION sql_mode = @old_sql_mode;
