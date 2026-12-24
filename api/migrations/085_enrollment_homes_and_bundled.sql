-- 085: enrollment creates the customer's home, customer ID and contracts
-- together, and a contract can be a bundled product.
--
-- 1. confirmation_log and contract_renewal get `bundled` (1 = one all-in
--    price, delivery charges are not passed through). confirmation_log also
--    gets due_days and late_fee_pct (blank = the company default from .env).
-- 2. enrollment_masterroll (the home) gets the same terms, the county, the
--    master account link, and `home_slot`: active, going_final or open
--    (pending, submitted), NULL for anything closed. One ESI ID can hold each
--    slot once, so two active homes, or two open enrollments, on one meter
--    are refused by the database itself. NULLs never collide, so closed homes
--    stay as history.
--    customer_id grows from 10 to 20 characters: a day with more than 9,999
--    new IDs (loading existing customers) needs an extra digit.
-- 3. customer_id_counter hands out customer IDs one at a time, so two people
--    enrolling at the same moment never get the same one.
-- 4. enrollment_history records every change: who, when, from and to.
--
-- Existing table changed: check the live columns first (SHOW CREATE TABLE
-- for the three tables above). Fails, changing nothing on that table, if one
-- ESI ID already has two homes in the same slot.

ALTER TABLE confirmation_log
  ADD COLUMN bundled TINYINT(1) NOT NULL DEFAULT 0,
  ADD COLUMN due_days SMALLINT NULL,
  ADD COLUMN late_fee_pct DECIMAL(5,2) NULL;

ALTER TABLE contract_renewal
  ADD COLUMN bundled TINYINT(1) NOT NULL DEFAULT 0;

ALTER TABLE enrollment_masterroll
  MODIFY customer_id VARCHAR(20) NULL,
  ADD COLUMN bundled TINYINT(1) NOT NULL DEFAULT 0,
  ADD COLUMN due_days SMALLINT NULL,
  ADD COLUMN late_fee_pct DECIMAL(5,2) NULL,
  ADD COLUMN premise_county VARCHAR(100) NULL,
  ADD COLUMN master_customer_id VARCHAR(50) NULL,
  ADD COLUMN cust_type VARCHAR(50) NULL,
  ADD COLUMN home_slot VARCHAR(12) GENERATED ALWAYS AS
    (CASE WHEN status = 'active' THEN 'active'
          WHEN status = 'going_final' THEN 'going_final'
          WHEN status IN ('pending', 'submitted') THEN 'open'
          ELSE NULL END) STORED,
  ADD UNIQUE KEY uq_esi_home_slot (esi_id, home_slot);

CREATE TABLE IF NOT EXISTS customer_id_counter (
  day CHAR(6) NOT NULL,
  last_no INT NOT NULL,
  PRIMARY KEY (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS enrollment_history (
  id BIGINT NOT NULL AUTO_INCREMENT,
  masterroll_id INT NULL,
  contract_serial INT NULL,
  esi_id VARCHAR(50) NOT NULL,
  customer_id VARCHAR(20) NULL,
  confirmation_sid INT NULL,
  batch_no VARCHAR(20) NULL,
  event VARCHAR(40) NOT NULL,
  from_status VARCHAR(20) NULL,
  to_status VARCHAR(20) NULL,
  note VARCHAR(1000) NULL,
  done_by_id VARCHAR(50) NULL,
  done_by VARCHAR(200) NOT NULL,
  done_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_eh_esi (esi_id),
  KEY idx_eh_customer (customer_id),
  KEY idx_eh_sid (confirmation_sid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
