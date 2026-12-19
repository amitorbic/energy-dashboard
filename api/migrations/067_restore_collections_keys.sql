--
-- 067: put back the keys that the collections and login tables lost.
--
-- Found on live 2026-12-19: 061 failed there with "Missing index for
-- constraint", because collections_accounts has no primary key. The live
-- tables look like a phpMyAdmin import that stopped before its last section,
-- where primary keys, AUTO_INCREMENT, indexes and foreign keys are added.
-- Without them every new row fails ("Field 'id' doesn't have a default value").
--
-- Covers only what Past Due and creating a login need: the old collections_*
-- tables, payments, payment_imports, payment_plan_installments,
-- column_mappings, users and broker. Other tables on live have the same
-- problem and are NOT fixed here.
--
-- It also makes total_due a generated column again if the import turned it into
-- a plain one: the app no longer writes it, the database works it out.
--
-- Deletes and changes no rows. Adds only what is missing, so it does nothing
-- on a database that already has the keys, and it can be run again after an
-- error. It stops if ids are repeated or a child row has no account.
--
-- Live order: 059, 060, first half of 061 (its ALTER), THIS FILE, second half
-- of 061 (its CREATE TABLE), then 062 to 066.

-- Copying a table must not trip over old '0000-00-00' dates or renumber an id 0.
SET @old_sql_mode = @@SESSION.sql_mode;
SET SESSION sql_mode = 'NO_AUTO_VALUE_ON_ZERO';

DROP PROCEDURE IF EXISTS fix067_pk;
DROP PROCEDURE IF EXISTS fix067_index;
DROP PROCEDURE IF EXISTS fix067_fk;
DROP PROCEDURE IF EXISTS fix067_total_due;

DELIMITER $$

-- Names are compared as bytes: MySQL 8 and MariaDB use different collations.
CREATE PROCEDURE fix067_pk(IN p_table VARCHAR(64), IN p_column VARCHAR(64), IN p_auto INT)
BEGIN
  DECLARE v_type VARCHAR(200) DEFAULT NULL;
  DECLARE v_key INT DEFAULT 0;
  DECLARE v_auto INT DEFAULT 0;
  SELECT MAX(COLUMN_TYPE), MAX(EXTRA LIKE '%auto_increment%') INTO v_type, v_auto
    FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND CAST(TABLE_NAME AS BINARY) = CAST(p_table AS BINARY)
     AND CAST(COLUMN_NAME AS BINARY) = CAST(p_column AS BINARY);
  SELECT COUNT(*) INTO v_key FROM information_schema.TABLE_CONSTRAINTS
   WHERE TABLE_SCHEMA = DATABASE() AND CAST(TABLE_NAME AS BINARY) = CAST(p_table AS BINARY)
     AND CONSTRAINT_TYPE = 'PRIMARY KEY';
  IF v_key = 0 OR (p_auto = 1 AND v_auto = 0) THEN
    SET @fix067 = CONCAT('ALTER TABLE `', p_table, '` ',
      IF(p_auto = 1, CONCAT('MODIFY `', p_column, '` ', v_type, ' NOT NULL AUTO_INCREMENT'), ''),
      IF(p_auto = 1 AND v_key = 0, ', ', ''),
      IF(v_key = 0, CONCAT('ADD PRIMARY KEY (`', p_column, '`)'), ''));
    PREPARE s FROM @fix067; EXECUTE s; DEALLOCATE PREPARE s;
  END IF;
END$$

CREATE PROCEDURE fix067_index(IN p_table VARCHAR(64), IN p_name VARCHAR(64), IN p_unique INT, IN p_columns VARCHAR(200))
BEGIN
  DECLARE v_found INT DEFAULT 0;
  SELECT COUNT(*) INTO v_found FROM information_schema.STATISTICS
   WHERE TABLE_SCHEMA = DATABASE() AND CAST(TABLE_NAME AS BINARY) = CAST(p_table AS BINARY)
     AND CAST(INDEX_NAME AS BINARY) = CAST(p_name AS BINARY);
  IF v_found = 0 THEN
    SET @fix067 = CONCAT('ALTER TABLE `', p_table, '` ADD ', IF(p_unique = 1, 'UNIQUE ', ''),
                         'KEY `', p_name, '` (', p_columns, ')');
    PREPARE s FROM @fix067; EXECUTE s; DEALLOCATE PREPARE s;
  END IF;
END$$

CREATE PROCEDURE fix067_total_due()
BEGIN
  DECLARE v_found INT DEFAULT 0;
  SELECT COUNT(*) INTO v_found FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'collections_accounts'
     AND COLUMN_NAME = 'total_due' AND EXTRA LIKE '%GENERATED%';
  IF v_found = 0 THEN
    ALTER TABLE collections_accounts MODIFY total_due DECIMAL(10,2) GENERATED ALWAYS AS
      (usage_balance + CASE WHEN etf_status NOT IN ('WAIVED','COLLECTED') THEN etf_amount ELSE 0 END) STORED;
  END IF;
END$$

CREATE PROCEDURE fix067_fk(IN p_table VARCHAR(64), IN p_name VARCHAR(64))
BEGIN
  DECLARE v_found INT DEFAULT 0;
  SELECT COUNT(*) INTO v_found FROM information_schema.TABLE_CONSTRAINTS
   WHERE TABLE_SCHEMA = DATABASE() AND CAST(TABLE_NAME AS BINARY) = CAST(p_table AS BINARY)
     AND CAST(CONSTRAINT_NAME AS BINARY) = CAST(p_name AS BINARY) AND CONSTRAINT_TYPE = 'FOREIGN KEY';
  IF v_found = 0 THEN
    SET @fix067 = CONCAT('ALTER TABLE `', p_table, '` ADD CONSTRAINT `', p_name,
      '` FOREIGN KEY (`account_id`) REFERENCES `collections_accounts` (`id`) ON DELETE CASCADE');
    PREPARE s FROM @fix067; EXECUTE s; DEALLOCATE PREPARE s;
  END IF;
END$$

DELIMITER ;

-- Primary keys first: everything else depends on them.
CALL fix067_pk('collections_accounts', 'id', 1);
CALL fix067_pk('collections_agent_tools', 'id', 1);
CALL fix067_pk('collections_approval_queue', 'id', 1);
CALL fix067_pk('collections_escalation_rules', 'id', 1);
CALL fix067_pk('collections_etf', 'id', 1);
CALL fix067_pk('collections_payment_plans', 'id', 1);
CALL fix067_pk('collections_timeline', 'id', 1);
CALL fix067_pk('payments', 'id', 1);
CALL fix067_pk('payment_imports', 'id', 1);
CALL fix067_pk('payment_plan_installments', 'id', 1);
CALL fix067_pk('column_mappings', 'id', 1);
CALL fix067_pk('users', 'uid', 1);
CALL fix067_pk('broker', 'broker_code', 0);

CALL fix067_total_due();

-- Indexes, as on the development database.
CALL fix067_index('collections_accounts', 'idx_track_stage', 0, 'track, stage');
CALL fix067_index('collections_accounts', 'idx_delinquency', 0, 'delinquency_tier, delinquency_score');
CALL fix067_index('collections_accounts', 'idx_days_overdue', 0, 'days_overdue');
CALL fix067_index('collections_accounts', 'idx_due_date', 0, 'due_date');
CALL fix067_index('collections_accounts', 'idx_esiid', 0, 'esiid');
CALL fix067_index('collections_accounts', 'idx_account_number', 0, 'account_number');
CALL fix067_index('collections_accounts', 'idx_broker', 0, 'broker_id');
CALL fix067_index('collections_accounts', 'idx_etf_flag', 0, 'etf_flag');
CALL fix067_index('collections_accounts', 'idx_is_paid', 0, 'is_paid');
CALL fix067_index('collections_accounts', 'idx_assigned', 0, 'assigned_to');
CALL fix067_index('collections_accounts', 'idx_created', 0, 'created_at');
CALL fix067_index('collections_accounts', 'idx_acct_esiid', 0, 'account_number, esiid');
CALL fix067_index('collections_agent_tools', 'tool_name', 1, 'tool_name');
CALL fix067_index('collections_approval_queue', 'idx_account', 0, 'account_id');
CALL fix067_index('collections_approval_queue', 'idx_status', 0, 'status');
CALL fix067_index('collections_approval_queue', 'idx_action_type', 0, 'action_type');
CALL fix067_index('collections_approval_queue', 'idx_risk', 0, 'risk_level');
CALL fix067_index('collections_approval_queue', 'idx_created', 0, 'created_at');
CALL fix067_index('collections_approval_queue', 'idx_expires', 0, 'expires_at');
CALL fix067_index('collections_escalation_rules', 'idx_track_stage', 0, 'applies_to_track, from_stage');
CALL fix067_index('collections_escalation_rules', 'idx_days', 0, 'min_days_overdue, max_days_overdue');
CALL fix067_index('collections_escalation_rules', 'idx_active', 0, 'is_active');
CALL fix067_index('collections_etf', 'account_id', 1, 'account_id');
CALL fix067_index('collections_payment_plans', 'idx_account', 0, 'account_id');
CALL fix067_index('collections_payment_plans', 'idx_status', 0, 'status');
CALL fix067_index('collections_timeline', 'idx_account', 0, 'account_id');
CALL fix067_index('collections_timeline', 'idx_event_type', 0, 'event_type');
CALL fix067_index('collections_timeline', 'idx_actor', 0, 'actor_type, actor_name');
CALL fix067_index('collections_timeline', 'idx_created', 0, 'created_at');
CALL fix067_index('payments', 'idx_esiid', 0, 'esiid');
CALL fix067_index('payments', 'idx_account_number', 0, 'account_number');
CALL fix067_index('payments', 'idx_collections_acct', 0, 'collections_account_id');
CALL fix067_index('payments', 'idx_payment_date', 0, 'payment_date');
CALL fix067_index('payments', 'idx_received_date', 0, 'received_date');
CALL fix067_index('payments', 'idx_status', 0, 'status');
CALL fix067_index('payments', 'idx_source', 0, 'source');
CALL fix067_index('payments', 'idx_import', 0, 'import_id');
CALL fix067_index('payments', 'idx_bounced', 0, 'is_bounced');
CALL fix067_index('payments', 'idx_etf_flag', 0, 'triggered_etf_flag');
CALL fix067_index('payment_imports', 'idx_status', 0, 'status');
CALL fix067_index('payment_imports', 'idx_file_type', 0, 'file_type');
CALL fix067_index('payment_imports', 'idx_uploaded_by', 0, 'uploaded_by');
CALL fix067_index('payment_imports', 'idx_uploaded_at', 0, 'uploaded_at');
CALL fix067_index('payment_plan_installments', 'idx_plan', 0, 'payment_plan_id');
CALL fix067_index('payment_plan_installments', 'idx_account', 0, 'collections_account_id');
CALL fix067_index('payment_plan_installments', 'idx_due_date', 0, 'due_date');
CALL fix067_index('payment_plan_installments', 'idx_status', 0, 'status');
CALL fix067_index('column_mappings', 'file_type', 1, 'file_type');

-- Deleting an account deletes its history.
CALL fix067_fk('collections_approval_queue', 'collections_approval_queue_ibfk_1');
CALL fix067_fk('collections_etf', 'collections_etf_ibfk_1');
CALL fix067_fk('collections_payment_plans', 'collections_payment_plans_ibfk_1');
CALL fix067_fk('collections_timeline', 'collections_timeline_ibfk_1');

DROP PROCEDURE fix067_pk;
DROP PROCEDURE fix067_index;
DROP PROCEDURE fix067_fk;
DROP PROCEDURE fix067_total_due;
SET SESSION sql_mode = @old_sql_mode;
