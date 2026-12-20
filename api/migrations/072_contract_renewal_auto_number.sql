-- Migration 072: contract_renewal.serial numbers itself again. RUN BEFORE 070.
--
-- Found 2026-12-20 by running 070 on a copy of live (MySQL 8.0.46). 070 stops at
-- contract_renewal with error 1833: contract_addon_charges already points at
-- `serial`, and MySQL 8 refuses to change a column that another table points at
-- while foreign key checks are on. MariaDB (local) allows it.
--
-- It is the only table on live like that. The column keeps its type and every
-- value; only AUTO_INCREMENT is added. Foreign key checks are off for this one
-- statement and this session only. Skipped if already done, if the table is
-- missing, or if serial is not yet the primary key; safe to run again. If 070
-- already stopped at this error, run this and then 070 again: it carries on.

DROP PROCEDURE IF EXISTS fix072_auto_number;

DELIMITER $$

CREATE PROCEDURE fix072_auto_number()
BEGIN
  DECLARE v_type VARCHAR(200) DEFAULT NULL;
  SELECT MAX(COLUMN_TYPE) INTO v_type
    FROM information_schema.COLUMNS
   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'contract_renewal' AND COLUMN_NAME = 'serial'
     AND COLUMN_KEY = 'PRI' AND EXTRA NOT LIKE '%auto_increment%';
  IF v_type IS NOT NULL THEN
    SET @fix072 = CONCAT('ALTER TABLE `contract_renewal` MODIFY `serial` ', v_type, ' NOT NULL AUTO_INCREMENT');
    PREPARE s FROM @fix072; EXECUTE s; DEALLOCATE PREPARE s;
  END IF;
END$$

DELIMITER ;

SET @old072_checks = @@SESSION.foreign_key_checks;
SET @old072_mode = @@SESSION.sql_mode;
-- Old '0000-00-00' dates must not stop the rebuild, nor an id 0 be renumbered.
SET SESSION foreign_key_checks = 0, SESSION sql_mode = 'NO_AUTO_VALUE_ON_ZERO';
CALL fix072_auto_number();
SET SESSION foreign_key_checks = @old072_checks, SESSION sql_mode = @old072_mode;

DROP PROCEDURE fix072_auto_number;

SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, EXTRA
  FROM information_schema.COLUMNS
 WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'contract_renewal' AND COLUMN_NAME = 'serial';
