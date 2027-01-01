-- 110: questions asked to the portfolio agent, and what it answered.
--
-- portfolio_agent_questions: one row per question. kind is ANSWER, ASK (it asked
--   back because a word can mean two things), NOT_HELD (the system does not have
--   it) or MISSING (the month or run is not loaded, or a figure cannot be worked
--   out). details is JSON text: the figures given and what the next question may
--   build on ("and June?").
--
-- One new table; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE portfolio_agent_questions (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  question        VARCHAR(500) NOT NULL,
  asked_by        VARCHAR(200) NOT NULL,
  asked_at        DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  kind            VARCHAR(10) NOT NULL,
  answer          TEXT NOT NULL,
  month           CHAR(7) NULL,                           -- 2021-07
  settlement_run  VARCHAR(30) NULL,
  days_loaded     INT NULL,
  days_in_month   INT NULL,
  read_by         VARCHAR(10) NOT NULL,                   -- WORDS (no AI used), SERVER, CLOUD
  details         MEDIUMTEXT NOT NULL,
  KEY ix_portfolio_questions (asked_by, asked_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
