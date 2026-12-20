-- Migration 071: two old column names and one table missing on live.
--
-- Found on live 2026-12-20 (read-only check). New-tenant setup refuses to copy
-- a database without them, and the B&E and MSP log screens read and write a
-- column called `mills`, so on live they fail until this is run:
--   * bne_log.mills and msp_log.mills: 002 was never run on these two tables,
--     the column still has its old name there.
--   * tdsp_meter_read_calendar: 040 was never run.
--
-- The whole of 002 cannot be run instead: it stops on customers_new, which
-- already has the new name. Renaming keeps every value. Each step is skipped
-- if it is already done, so this is safe to run again and on any database.
-- Run 053 as well: its view (contract_renewal_unsynced) is also missing on live.

DROP PROCEDURE IF EXISTS fix071_rename_mills;

DELIMITER $$

CREATE PROCEDURE fix071_rename_mills(IN p_table VARCHAR(64), IN p_type VARCHAR(64))
BEGIN
  DECLARE v_old INT DEFAULT 0;
  DECLARE v_new INT DEFAULT 0;
  SELECT COALESCE(SUM(COLUMN_NAME = 'ameripower_mills'), 0), COALESCE(SUM(COLUMN_NAME = 'mills'), 0)
    INTO v_old, v_new
    FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = p_table;
  IF v_old = 1 AND v_new = 0 THEN
    SET @fix071 = CONCAT('ALTER TABLE `', p_table, '` CHANGE `ameripower_mills` `mills` ', p_type);
    PREPARE s FROM @fix071; EXECUTE s; DEALLOCATE PREPARE s;
  END IF;
END$$

DELIMITER ;

CALL fix071_rename_mills('bne_log', 'VARCHAR(100) NOT NULL');
CALL fix071_rename_mills('msp_log', 'VARCHAR(50) DEFAULT NULL');

DROP PROCEDURE fix071_rename_mills;

-- Same definition as 040.
CREATE TABLE IF NOT EXISTS `tdsp_meter_read_calendar` (
  `id`              INT           NOT NULL AUTO_INCREMENT,
  `tdsp_name`       VARCHAR(100)  NOT NULL,
  `tdsp_duns`       VARCHAR(20)   DEFAULT NULL,
  `year`            SMALLINT      NOT NULL,
  `bill_cycle`      VARCHAR(10)   NOT NULL,
  `read_date`       DATE          NOT NULL,
  `bill_date`       DATE          DEFAULT NULL,
  `days_serviced`   SMALLINT      DEFAULT NULL,
  `source_file`     VARCHAR(255)  DEFAULT NULL,
  `loaded_at`       DATETIME      DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_tmrc_tdsp_cycle_read` (`tdsp_name`, `bill_cycle`, `read_date`),
  INDEX `idx_tmrc_tdsp_year_cycle` (`tdsp_name`, `year`, `bill_cycle`),
  INDEX `idx_tmrc_tdsp_duns` (`tdsp_duns`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
