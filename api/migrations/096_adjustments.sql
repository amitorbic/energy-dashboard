-- 096: adjustment types, and what the ledger cannot hold about an adjustment.
--
-- adjustment_types:    the list a person picks from when adding an adjustment.
--   Started from the type names in the June 2021 adjustment file. Late fees,
--   returned payments and transfers are not in it: each has its own way in.
--     direction 'charge' = always adds to what is owed, 'credit' = always lowers
--     it, 'either' = the person says which. usual_amount only fills the form.
-- adjustment_details:  one row per adjustment or transfer entry in account_ledger
--   that was made in the payments module: where it came from, and exactly how
--   much posting it changed the collections balance, so unposting gives back
--   that and nothing else.
--     source: manual, transfer, waiver (credit of a late fee), cancel_rebill,
--     correction. cancel_rebill_id is unique: an item is adjusted once.
--
-- Two new tables; nothing else is altered. Safe with existing rows.
-- Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE adjustment_types (
  id            INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name          VARCHAR(100) NOT NULL,                 -- shown on the bill (ledger reference)
  direction     VARCHAR(10) NOT NULL DEFAULT 'either',
  usual_amount  DECIMAL(10,2) NULL,
  active        TINYINT(1) NOT NULL DEFAULT 1,
  created_by    VARCHAR(100) NOT NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_by    VARCHAR(100) NULL,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE adjustment_details (
  ledger_entry_id        INT NOT NULL PRIMARY KEY,
  type_id                INT NULL,
  source                 VARCHAR(20) NOT NULL,
  cancel_rebill_id       INT NULL,
  collections_account_id INT NULL,                      -- set while a posted entry has changed it
  collections_change     DECIMAL(10,2) NOT NULL DEFAULT 0,
  created_at             DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_cancel_rebill (cancel_rebill_id),
  KEY idx_type (type_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO adjustment_types (name, direction, created_by) VALUES
  ('CC Service Fee', 'charge', 'system'),
  ('CC Service Fee A', 'charge', 'system'),
  ('Connection Charge', 'charge', 'system'),
  ('Connection Charge Priority', 'charge', 'system'),
  ('Connection Resubmit', 'charge', 'system'),
  ('NSF', 'charge', 'system'),
  ('Declined CC', 'charge', 'system'),
  ('Debit', 'charge', 'system'),
  ('Credit', 'credit', 'system');
