-- 098: files that were loaded, and the old history of a REP that is being onboarded.
--
-- loaded_files:     one row per payment sheet or old history file that was loaded.
--   file_hash is the file's own bytes, so the same file is refused the second time.
-- account_history:  adjustments and other entries from the REP's old system, as the
--   file gave them. For viewing only: nothing here is in account_ledger, so it never
--   changes what a customer owes and never prints on a bill.
--     old_customer_id       as given. A row belongs to assigned_customer_id when a
--                           person chose one, else to the customer here with the same
--                           ID. With neither it waits for a person (worked out when
--                           read, not stored).
--     entry_name            the old system's own name for the entry
--     made_by               'manual', 'system', the file's own word, or NULL = not given
--     old_id                the old system's ID for the entry
--     row_key               stops a row loading twice: from old_id, or without one
--                           from the row's content and its count within the file
--     content_key           tells an entry loaded before from a different one with
--                           the same old_id
--
-- Two new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE loaded_files (
  id            INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  file_type     VARCHAR(50) NOT NULL,                  -- same words as column_mappings.file_type
  file_hash     CHAR(64) NOT NULL,
  filename      VARCHAR(255) NOT NULL,
  rows_loaded   INT NOT NULL DEFAULT 0,
  total_amount  DECIMAL(14,2) NOT NULL DEFAULT 0,
  loaded_by     VARCHAR(100) NOT NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_file (file_type, file_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE account_history (
  id                    INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  file_id               INT NOT NULL,
  file_row              INT NOT NULL,
  old_customer_id       VARCHAR(50) NULL,
  assigned_customer_id  VARCHAR(50) NULL,
  assigned_by           VARCHAR(100) NULL,
  assigned_at           DATETIME NULL,
  customer_name         VARCHAR(255) NULL,
  esi_id                VARCHAR(50) NULL,
  entry_name            VARCHAR(255) NULL,
  entry_date            DATE NULL,
  posted_date           DATE NULL,
  amount                DECIMAL(12,2) NULL,            -- + owed, - credit, as in the ledger
  raw_amount            VARCHAR(100) NULL,             -- what the file said, when it could not be read
  raw_date              VARCHAR(100) NULL,
  comments              TEXT NULL,
  made_by               VARCHAR(50) NULL,
  entered_by            VARCHAR(100) NULL,             -- the person named in the old system
  modified_by           VARCHAR(100) NULL,
  modified_date         DATE NULL,
  old_id                VARCHAR(100) NULL,
  plan_group            VARCHAR(100) NULL,
  utility_name          VARCHAR(100) NULL,
  market                VARCHAR(50) NULL,
  operating_company     VARCHAR(255) NULL,
  row_key               CHAR(64) NOT NULL,
  content_key           CHAR(64) NOT NULL,
  UNIQUE KEY uq_row (row_key),
  KEY idx_old_customer (old_customer_id),
  KEY idx_assigned (assigned_customer_id),
  CONSTRAINT fk_history_file FOREIGN KEY (file_id) REFERENCES loaded_files (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
