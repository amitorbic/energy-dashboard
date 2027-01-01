-- 093: a REP that keeps its own enrollment and billing system.
--
-- enrollment_outside_maps:      how that system's column names and status words
--   translate to ours. A manager approves it; the newest row is the one in use,
--   the older ones stay as history. columns_json and statuses_json are JSON text.
-- enrollment_outside_accounts:  the accounts loaded from its files, one row per
--   customer and ESI ID. Only the audit and the enrollment agent read it: no
--   batch, contract, bill or ledger is ever made from these rows.
--   Column names follow enrollment_masterroll where they mean the same.
--
-- Two new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE enrollment_outside_maps (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  columns_json    TEXT NOT NULL,                          -- our field -> the heading in their file
  statuses_json   TEXT NOT NULL,                          -- their status word -> our status
  rate_unit       VARCHAR(10) NOT NULL,                   -- DOLLARS or CENTS per kWh
  approved_by     VARCHAR(200) NOT NULL,
  approved_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE enrollment_outside_accounts (
  id                   INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  customer_id          VARCHAR(50) NOT NULL,
  esi_id               VARCHAR(50) NOT NULL,
  their_status         VARCHAR(100) NOT NULL,             -- their own word
  status               VARCHAR(20) NOT NULL,              -- same words as enrollment_masterroll.status
  ercot_status         VARCHAR(20) NULL,                  -- accepted
  company_name         VARCHAR(255) NULL,
  customer_email       VARCHAR(255) NULL,
  cust_type            VARCHAR(50) NULL,
  address              VARCHAR(255) NULL,
  contract_rate        DECIMAL(12,6) NULL,                -- $/kWh
  contract_start_date  DATE NULL,
  contract_end_date    DATE NULL,
  confirmed_rate       DECIMAL(12,6) NULL,                -- $/kWh, as on the confirmation
  sent_date            DATE NULL,                         -- sent to ERCOT
  ercot_start_date     DATE NULL,
  reason_code          VARCHAR(20) NULL,                  -- ERCOT's reject code and reason
  reason               VARCHAR(500) NULL,
  service_start        DATE NULL,
  service_end          DATE NULL,
  bill_start           DATE NULL,                         -- first bill
  bill_end             DATE NULL,
  billed_rate          DECIMAL(12,6) NULL,                -- $/kWh
  loaded_by            VARCHAR(200) NOT NULL,
  loaded_at            DATETIME NOT NULL,                 -- last file this account was in
  UNIQUE KEY uq_outside_account (customer_id, esi_id),
  KEY ix_outside_esi (esi_id),
  KEY ix_outside_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
