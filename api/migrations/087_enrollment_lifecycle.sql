-- 087: the life of an enrollment after it is sent: future starts, ERCOT's
-- answers, switches, move-outs, going final and closing.
--
-- 1. enrollment_masterroll (the home) gets the bill mode (email, print,
--    printemail), the real first and last day of service, ERCOT's last answer
--    with its scheduled start, and when the home was closed. All blank on
--    existing rows.
-- 2. enrollment_start_dates holds a start date set for one ESI ID of a
--    confirmation, used instead of the date on the confirmation.
-- 3. ercot_responses records every answer from ERCOT, what was done with it,
--    and what a person still has to look at. undo_data keeps what a switch or
--    move-out changed, so a cancelled one can be put back.
--
-- Existing table changed: check the live columns first (SHOW CREATE TABLE
-- enrollment_masterroll).

ALTER TABLE enrollment_masterroll
  ADD COLUMN bill_mode VARCHAR(20) NULL,
  ADD COLUMN service_start DATE NULL,
  ADD COLUMN service_end DATE NULL,
  ADD COLUMN ercot_status VARCHAR(20) NULL,
  ADD COLUMN ercot_start_date DATE NULL,
  ADD COLUMN closed_at DATETIME NULL;

CREATE TABLE enrollment_start_dates (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  confirmation_sid INT NOT NULL,
  esi_id VARCHAR(50) NOT NULL,
  start_type VARCHAR(20) NOT NULL,
  start_date DATE NULL,
  set_by VARCHAR(200) NULL,
  set_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_start_sid_esi (confirmation_sid, esi_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ercot_responses (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  tran_type VARCHAR(30) NOT NULL,
  esi_id VARCHAR(50) NOT NULL,
  tracking_no VARCHAR(80) NULL,
  effective_date DATE NULL,
  reason_code VARCHAR(20) NULL,
  reason VARCHAR(500) NULL,
  source VARCHAR(20) NOT NULL DEFAULT 'manual',
  status VARCHAR(20) NOT NULL,
  result_note VARCHAR(1000) NULL,
  masterroll_id INT NULL,
  customer_id VARCHAR(20) NULL,
  undo_data TEXT NULL,
  recorded_by VARCHAR(200) NULL,
  received_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  handled_by VARCHAR(200) NULL,
  handled_at DATETIME NULL,
  UNIQUE KEY uq_ercot_tracking (tran_type, tracking_no, esi_id),
  KEY idx_ercot_esi (esi_id),
  KEY idx_ercot_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
