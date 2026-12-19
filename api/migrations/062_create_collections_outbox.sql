--
-- 062: collections letters — the local outbox and per-template send mode.
--
-- collections_outbox: every drafted letter, email or notice (rendered from
-- api/utils/collections_letters.py). Nothing is emailed: "SENT_LOCAL" means
-- the letter was released to this outbox and recorded on the timeline. A
-- real mail connection is a later step.
--
-- collections_letter_modes: per template, REVIEW (a person reads it first)
-- or AUTO (released straight away when every compliance check passes).
-- No row = REVIEW. Placeholder wording and manager letters are always REVIEW.
--
-- New tables only; nothing existing is altered.

CREATE TABLE IF NOT EXISTS collections_outbox (
  id                INT AUTO_INCREMENT PRIMARY KEY,
  account_id        INT UNSIGNED NOT NULL,   -- matches collections_accounts.id
  template_key      VARCHAR(40)  NOT NULL,
  templates_version VARCHAR(20)  NOT NULL,
  step_key          VARCHAR(40)  DEFAULT NULL, -- playbook step it was drafted for (NULL = situation letter)
  approval_id       INT          DEFAULT NULL, -- collections_approval_queue.id for a DNP notice
  channel           VARCHAR(20)  NOT NULL,   -- EMAIL | LETTER
  audience          VARCHAR(20)  NOT NULL,   -- CUSTOMER | BROKER
  to_address        VARCHAR(255) DEFAULT NULL,
  subject           VARCHAR(300) NOT NULL,
  body              MEDIUMTEXT   NOT NULL,
  status            VARCHAR(20)  NOT NULL,   -- NEEDS_REVIEW | SENT_LOCAL | DISCARDED
  needs_manager     TINYINT(1)   NOT NULL DEFAULT 0,
  checks            TEXT         DEFAULT NULL, -- JSON list of {level, message}
  edited            TINYINT(1)   NOT NULL DEFAULT 0,
  created_by        VARCHAR(100) NOT NULL,
  created_at        DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  reviewed_by       VARCHAR(100) DEFAULT NULL,
  reviewed_at       DATETIME     DEFAULT NULL,
  sent_at           DATETIME     DEFAULT NULL,
  KEY idx_outbox_status (status, created_at),
  KEY idx_outbox_account (account_id),
  CONSTRAINT fk_outbox_account FOREIGN KEY (account_id)
    REFERENCES collections_accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS collections_letter_modes (
  template_key VARCHAR(40)  NOT NULL PRIMARY KEY,
  mode         VARCHAR(10)  NOT NULL,        -- REVIEW | AUTO
  updated_by   VARCHAR(100) NOT NULL,
  updated_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
