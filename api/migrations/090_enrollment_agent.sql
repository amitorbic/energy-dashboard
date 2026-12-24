-- 090: the enrollment agent's rulebook and its email drafts.
--
-- enrollment_agent_rules:  rules the company teaches the enrollment agent in
--   plain words. The agent says how it understood each one; a manager approves
--   it before it is followed. Nothing is deleted: a rule is retired.
-- enrollment_agent_emails: emails the agent wrote for a person to check.
--   Approving one records it; nothing here sends email.
--
-- Two new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE enrollment_agent_rules (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  rule_text       TEXT NOT NULL,
  status          VARCHAR(12) NOT NULL DEFAULT 'DRAFT',   -- DRAFT, APPROVED, RETIRED
  kind            VARCHAR(12) NULL,                       -- SETTING, REJECT, GUIDANCE, LOCKED, UNCLEAR
  setting_key     VARCHAR(60) NULL,                       -- the setting, or the reject code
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
  KEY ix_enr_rules (status, kind, setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE enrollment_agent_emails (
  id               INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  template_key     VARCHAR(40) NOT NULL,
  audience         VARCHAR(10) NOT NULL,                  -- CUSTOMER, BROKER
  esi_id           VARCHAR(50) NOT NULL,
  customer_id      VARCHAR(50) NULL,
  confirmation_sid INT NULL,
  to_address       VARCHAR(255) NULL,
  subject          VARCHAR(255) NOT NULL,
  body             TEXT NOT NULL,
  status           VARCHAR(12) NOT NULL DEFAULT 'DRAFT',  -- DRAFT, APPROVED, DISCARDED
  created_by       VARCHAR(200) NOT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_by       VARCHAR(200) NULL,
  decided_at       DATETIME NULL,
  KEY ix_enr_emails_status (status),
  KEY ix_enr_emails_esi (esi_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
