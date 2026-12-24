-- 091: the billing agent's rulebook, its calls, and the requests callers make.
--
-- billing_agent_rules:    rules the company teaches the billing agent in plain
--   words. The agent says how it understood each one; a manager approves it
--   before it is followed. Nothing is deleted: a rule is retired.
-- billing_calls:          billing calls the agent answered (browser test calls
--   on DEMO customers only for now). state and messages are JSON text.
-- billing_call_requests:  what a caller asked for on a call: a dispute, a bill
--   sent again, or a change of how bills are delivered. Each waits for a
--   person; approving or turning one down only records the decision, nothing
--   on the bill or the customer changes by itself.
--
-- Three new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE billing_agent_rules (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  rule_text       TEXT NOT NULL,
  status          VARCHAR(12) NOT NULL DEFAULT 'DRAFT',   -- DRAFT, APPROVED, RETIRED
  kind            VARCHAR(12) NULL,                       -- SETTING, GUIDANCE, LOCKED, UNCLEAR
  setting_key     VARCHAR(60) NULL,
  setting_value   VARCHAR(60) NULL,
  understood      TEXT NULL,
  question        TEXT NULL,
  read_by         VARCHAR(80) NULL,
  read_at         DATETIME NULL,
  created_by      VARCHAR(200) NOT NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  approved_by     VARCHAR(200) NULL,
  approved_at     DATETIME NULL,
  retired_by      VARCHAR(200) NULL,
  retired_at      DATETIME NULL,
  retired_why     VARCHAR(500) NULL,
  KEY ix_bill_rules (status, kind, setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE billing_calls (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  customer_id     VARCHAR(50) NOT NULL,
  invoice_id      INT NULL,                               -- the bill the call is about
  is_test         TINYINT(1) NOT NULL DEFAULT 1,
  started_by      VARCHAR(100) NOT NULL,
  status          VARCHAR(10) NOT NULL DEFAULT 'ACTIVE',  -- ACTIVE, ENDED
  state           TEXT NOT NULL,
  messages        MEDIUMTEXT NOT NULL,
  outcome         VARCHAR(20) NULL,                       -- EXPLAINED, REQUESTED, HANDOFF, NOT_VERIFIED
  summary         TEXT NULL,
  handoff_kind    VARCHAR(20) NULL,
  started_at      DATETIME NOT NULL,
  ended_at        DATETIME NULL,
  handled_by      VARCHAR(100) NULL,
  handled_at      DATETIME NULL,
  KEY ix_bill_calls_customer (customer_id),
  KEY ix_bill_calls_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE billing_call_requests (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  call_id         INT NOT NULL,
  kind            VARCHAR(10) NOT NULL,                   -- DISPUTE, RESEND, DELIVERY
  customer_id     VARCHAR(50) NOT NULL,
  invoice_id      INT NULL,
  details         TEXT NOT NULL,                          -- what was asked, in English
  status          VARCHAR(10) NOT NULL DEFAULT 'PENDING', -- PENDING, APPROVED, DECLINED
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_by      VARCHAR(200) NULL,
  decided_at      DATETIME NULL,
  decided_note    VARCHAR(500) NULL,
  KEY ix_bill_req_status (status, kind),
  KEY ix_bill_req_call (call_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
