--
-- 075: the collections agent's rulebook, and its AI setting.
--
-- collections_rules: rules the company teaches the agent in plain words. The
--   agent reads each one and says how it understood it (a setting it changes,
--   or guidance for reading emails); a manager approves it before the agent
--   follows it. Nothing is deleted: a rule is retired, with who and when.
-- collections_agent_settings: per company, which AI reads emails and rules
--   (LOCAL = a model on the company's own server, OPENAI = OpenAI).
--
-- Two new tables; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE IF NOT EXISTS collections_rules (
  id              INT AUTO_INCREMENT PRIMARY KEY,
  rule_text       TEXT NOT NULL,
  status          VARCHAR(12) NOT NULL DEFAULT 'DRAFT',   -- DRAFT, APPROVED, RETIRED
  kind            VARCHAR(12) DEFAULT NULL,              -- SETTING, GUIDANCE, LOCKED, UNCLEAR (the agent's reading)
  setting_key     VARCHAR(60) DEFAULT NULL,
  setting_value   VARCHAR(60) DEFAULT NULL,
  understood      TEXT DEFAULT NULL,                     -- the agent's own words: how it will apply the rule
  question        TEXT DEFAULT NULL,                     -- what the agent needs answered before it can follow it
  impact          TEXT DEFAULT NULL,                     -- JSON: counts only, on test accounts
  read_by         VARCHAR(80) DEFAULT NULL,              -- which AI model read it
  read_at         DATETIME DEFAULT NULL,
  created_by      VARCHAR(120) NOT NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  approved_by     VARCHAR(120) DEFAULT NULL,
  approved_at     DATETIME DEFAULT NULL,
  retired_by      VARCHAR(120) DEFAULT NULL,
  retired_at      DATETIME DEFAULT NULL,
  retired_why     VARCHAR(500) DEFAULT NULL,
  KEY ix_rules_status (status, setting_key)
);

CREATE TABLE IF NOT EXISTS collections_agent_settings (
  setting_key     VARCHAR(60) PRIMARY KEY,
  setting_value   VARCHAR(255) NOT NULL,
  updated_by      VARCHAR(120) NOT NULL,
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
);
