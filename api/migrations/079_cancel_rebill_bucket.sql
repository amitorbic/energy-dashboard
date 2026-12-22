-- 079: cancel/rebill bucket (billing engine step 2, reworked).
--
-- Utility cancel / replace documents (867 usage, 810 charges) no longer
-- change bills on their own. Each one lands in its own bucket, apart from
-- the normal bills, and a person decides, one at a time or in bulk:
--   rebilled       -- bill with the corrected usage/charges (only while the
--                     bill for that period is not posted)
--   to_adjustment  -- keep the bill as it was; the difference goes to the
--                     adjustment module
--   dismissed      -- nothing to do (note required)
--
-- Needs 078 first. Also takes back the invoice columns 078 added for
-- auto-cancelling posted invoices, which this design no longer does
-- (nothing on live uses them; 078 was never run on live).

CREATE TABLE IF NOT EXISTS cancel_rebill_queue (
  id                        INT AUTO_INCREMENT PRIMARY KEY,
  edi_type                  ENUM('867','810') NOT NULL,
  kind                      ENUM('cancel','replace','unknown') NOT NULL,
  purpose                   VARCHAR(20) DEFAULT NULL,       -- as sent in the file
  edi_file_id               INT DEFAULT NULL,
  esi_id                    VARCHAR(30) NOT NULL,
  service_start             DATE DEFAULT NULL,
  service_end               DATE DEFAULT NULL,
  document_tracking_number  VARCHAR(100) DEFAULT NULL,
  original_tracking_number  VARCHAR(100) DEFAULT NULL,
  edi_867_id                INT DEFAULT NULL,               -- the 867 cancel/replace row
  line_count                INT NOT NULL DEFAULT 0,         -- 810 lines in the document
  document_amount           DECIMAL(12,2) DEFAULT NULL,     -- 810: sum of line amounts as sent
  -- what it points at, found when it arrived
  target_867_id             INT DEFAULT NULL,
  target_810_count          INT NOT NULL DEFAULT 0,
  target_billing_period_id  INT DEFAULT NULL,
  kwh_before                DECIMAL(14,3) DEFAULT NULL,
  kwh_after                 DECIMAL(14,3) DEFAULT NULL,
  -- decision
  status                    ENUM('open','rebilled','to_adjustment','dismissed') NOT NULL DEFAULT 'open',
  decided_by                VARCHAR(100) DEFAULT NULL,
  decided_at                DATETIME DEFAULT NULL,
  note                      VARCHAR(255) DEFAULT NULL,
  new_billing_period_id     INT DEFAULT NULL,
  created_at                TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_doc (edi_type, esi_id, document_tracking_number),
  KEY idx_status (status, created_at),
  KEY idx_esi (esi_id, service_start, service_end),
  KEY idx_target_bp (target_billing_period_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE invoices
  DROP COLUMN credit_entry_id,
  DROP COLUMN cancel_reason,
  DROP COLUMN cancelled_at,
  MODIFY COLUMN status ENUM('draft','posted','sent','paid','void') NOT NULL DEFAULT 'draft';
