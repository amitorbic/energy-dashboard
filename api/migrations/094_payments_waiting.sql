-- 094: payments wait here until a person posts them to a customer ID.
--
-- payments_waiting:  every new payment (uploaded, typed in, or unposted). It
--   reaches `payments`, the ledger and the collections balance only when it is
--   posted. A value that could not be read stays NULL, with what the file said
--   kept in raw_amount / raw_date. What stops a row from posting is worked out
--   when it is read, not stored.
--     status 'waiting' = not on any account; 'posted' = payment_id is its row in
--     `payments` (bounced / reversed are shown there); 'removed' = taken out.
-- payments_history:  one row per change (who, when, old and new values, reason).
--   Only ever added to.
--
-- Two new tables; nothing else is altered. Existing payments stay as they are.
-- Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE payments_waiting (
  id               INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  status           VARCHAR(10) NOT NULL DEFAULT 'waiting',
  customer_id      VARCHAR(50) NULL,                    -- the account it will be posted to
  esi_id           VARCHAR(50) NULL,                    -- as given; only used to suggest a customer ID
  customer_name    VARCHAR(255) NULL,                   -- as given
  amount           DECIMAL(10,2) NULL,
  payment_date     DATE NULL,
  received_date    DATE NOT NULL,
  method           VARCHAR(10) NOT NULL,                -- same words as payments.method
  reference_number VARCHAR(100) NULL,
  applied_to       VARCHAR(10) NOT NULL DEFAULT 'USAGE',
  applied_to_etf   DECIMAL(10,2) NOT NULL DEFAULT 0,
  notes            TEXT NULL,
  raw_amount       VARCHAR(100) NULL,
  raw_date         VARCHAR(100) NULL,
  source           VARCHAR(20) NOT NULL,                -- same words as payments.source
  import_id        INT NULL,
  file_row         INT NULL,
  not_duplicate_by   VARCHAR(100) NULL,                 -- a person checked it is not a duplicate
  not_duplicate_note VARCHAR(500) NULL,
  payment_id       INT NULL,
  entered_by       VARCHAR(100) NOT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_payment (payment_id),
  KEY idx_status (status),
  KEY idx_customer (customer_id),
  KEY idx_esi (esi_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE payments_history (
  id               INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  action           VARCHAR(30) NOT NULL,                -- added, edited, posted, unposted, bounced, reversed, ...
  waiting_id       INT NULL,
  payment_id       INT NULL,
  ledger_entry_id  INT NULL,
  actor            VARCHAR(100) NOT NULL,
  reason           VARCHAR(500) NULL,
  before_json      TEXT NULL,
  after_json       TEXT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_waiting (waiting_id),
  KEY idx_payment (payment_id),
  KEY idx_ledger (ledger_entry_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
