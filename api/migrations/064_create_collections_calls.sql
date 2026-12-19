--
-- 064: collections agent — calls the agent makes.
--
-- One row per call: what was said, what the customer agreed to, and how it
-- ended. For now these are only test calls in the browser on DEMO accounts; no
-- phone is dialed. handoff_* is set when a person has to take over; the account
-- is held while a LEGAL handoff (lawyer, bankruptcy) is not marked handled.
-- Needs 061 first.
--
-- New table only; nothing existing is altered.

CREATE TABLE IF NOT EXISTS collections_calls (
  id             INT AUTO_INCREMENT PRIMARY KEY,
  account_id     INT UNSIGNED NOT NULL,           -- matches collections_accounts.id
  step_key       VARCHAR(40)  NOT NULL,           -- the playbook step the call is for
  is_test        TINYINT(1)   NOT NULL DEFAULT 1, -- browser call, no phone
  record_result  TINYINT(1)   NOT NULL DEFAULT 1, -- 0 = practice, the account is not touched
  started_by     VARCHAR(100) NOT NULL,
  status         VARCHAR(20)  NOT NULL,           -- ACTIVE | ENDED
  outcome        VARCHAR(30)  DEFAULT NULL,       -- PROMISED | TALKED | NOT_REACHED | WRONG_NUMBER | HANDOFF
  summary        TEXT         DEFAULT NULL,       -- plain-language result
  state          TEXT         NOT NULL,           -- JSON: what was agreed so far
  messages       MEDIUMTEXT   NOT NULL,           -- JSON: the conversation
  handoff_kind   VARCHAR(30)  DEFAULT NULL,       -- PERSON | LEGAL | STOP_CALLS | WRONG_NUMBER | HARDSHIP | BILLING | UNSURE
  handled_at     DATETIME     DEFAULT NULL,       -- UTC
  handled_by     VARCHAR(100) DEFAULT NULL,
  started_at     DATETIME     NOT NULL,           -- UTC
  ended_at       DATETIME     DEFAULT NULL,       -- UTC
  KEY ix_calls_account (account_id, id),
  CONSTRAINT fk_calls_account FOREIGN KEY (account_id)
    REFERENCES collections_accounts (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
