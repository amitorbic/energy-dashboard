-- 095: one row per run of daily payment posting (run_payments_daily.py).
--
-- Counts and amounts only, no customer details. Who posted what is in
-- payments_history. A row still 'running' long after started_at means that run died.
--
-- One new table; nothing else is altered. Needs 094.
-- Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE payment_posting_runs (
  id             INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  run_date       DATE NOT NULL,
  status         VARCHAR(10) NOT NULL DEFAULT 'running',   -- running, done, failed
  posted_count   INT NOT NULL DEFAULT 0,
  posted_amount  DECIMAL(14,2) NOT NULL DEFAULT 0,
  left_count     INT NOT NULL DEFAULT 0,                   -- still waiting for a person
  left_reasons   TEXT NULL,                                -- JSON: reason -> how many
  failed_count   INT NOT NULL DEFAULT 0,                   -- unexpected errors
  error          VARCHAR(500) NULL,
  started_at     DATETIME NOT NULL,                        -- UTC
  finished_at    DATETIME NULL                             -- UTC
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
