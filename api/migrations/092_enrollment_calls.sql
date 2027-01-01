-- 092: calls the enrollment agent answers, and what callers ask for.
--
-- enrollment_calls:          browser test calls on DEMO customers only for now.
--   state and messages are JSON text.
-- enrollment_call_requests:  what a caller asked for or what is passed on
--   (cancel, other start date, billing question ...), in the caller's own
--   words. A person decides; nothing on the enrollment changes by itself.
--
-- Two new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE enrollment_calls (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  customer_id     VARCHAR(50) NOT NULL,
  esi_id          VARCHAR(50) NULL,
  caller          VARCHAR(10) NOT NULL,                   -- STAFF, CUSTOMER
  purpose         VARCHAR(20) NOT NULL,                   -- why the call was transferred
  is_test         TINYINT(1) NOT NULL DEFAULT 1,
  started_by      VARCHAR(100) NOT NULL,
  status          VARCHAR(10) NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE, ENDED
  state           TEXT NOT NULL,
  messages        MEDIUMTEXT NOT NULL,
  outcome         VARCHAR(20) NULL,
  summary         TEXT NULL,
  started_at      DATETIME NOT NULL,                      -- UTC
  ended_at        DATETIME NULL,                          -- UTC
  KEY ix_enr_calls_customer (customer_id),
  KEY ix_enr_calls_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE enrollment_call_requests (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  call_id         INT NOT NULL,
  kind            VARCHAR(20) NOT NULL,                   -- CANCEL, START_CHANGE, CORRECTION, NEW, BILLING, PAST_DUE, PERSON
  customer_id     VARCHAR(50) NOT NULL,
  details         TEXT NOT NULL,                          -- the caller's own words
  status          VARCHAR(10) NOT NULL DEFAULT 'OPEN',    -- OPEN, DONE, DECLINED
  created_at      DATETIME NOT NULL,                      -- UTC
  decided_by      VARCHAR(200) NULL,
  decided_at      DATETIME NULL,                          -- UTC
  decided_note    VARCHAR(500) NULL,
  KEY ix_enr_req_status (status),
  KEY ix_enr_req_call (call_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
