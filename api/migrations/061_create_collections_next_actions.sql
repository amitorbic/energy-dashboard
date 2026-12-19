--
-- 061: collections playbook engine — one "next action" per open account.
--
-- The engine (api/utils/collections_playbook.py) reads each open account,
-- its latest AR line, the billing sheet (autopay, contact email) and payments
-- (bounces), and decides the next protocol step: what, through which channel,
-- to whom, by when, and why. It sends nothing; people act on the queue and
-- mark steps done, which is recorded on collections_timeline.
--
-- collections_accounts gains:
--   autopay_type / autopay_seen_on — copied from the billing sheet, because
--     billing_extract_raw is truncated on every billing upload.
--   state_code — which state's compliance profile applies (default TX).
--
-- collections_next_actions: the current decision per account (unique on
-- account_id; replaced on every run).

ALTER TABLE collections_accounts
  ADD COLUMN autopay_type    VARCHAR(20) DEFAULT NULL,
  ADD COLUMN autopay_seen_on DATE        DEFAULT NULL,
  ADD COLUMN state_code      CHAR(2)     NOT NULL DEFAULT 'TX';

CREATE TABLE IF NOT EXISTS collections_next_actions (
  id               INT AUTO_INCREMENT PRIMARY KEY,
  account_id       INT UNSIGNED NOT NULL,   -- matches collections_accounts.id
  step_key         VARCHAR(40)  NOT NULL,   -- playbook step, or WAIT_* / HOLD
  step_label       VARCHAR(200) NOT NULL,
  channel          VARCHAR(20)  NOT NULL,   -- EMAIL | CALL | LETTER | HANDOFF | NONE
  recipient        VARCHAR(20)  NOT NULL,   -- CUSTOMER | BROKER | OPERATIONS | MANAGER | NONE
  due_on           DATE         DEFAULT NULL,
  priority_score   INT          NOT NULL DEFAULT 0,
  red_flag         TINYINT(1)   NOT NULL DEFAULT 0,
  reasons          TEXT         NOT NULL,   -- JSON list of plain-language reasons
  holds            TEXT         NOT NULL,   -- JSON list of things blocking the step
  facts            TEXT         NOT NULL,   -- JSON: the inputs the decision used
  state_code       CHAR(2)      NOT NULL DEFAULT 'TX',
  playbook_version VARCHAR(20)  NOT NULL,
  decided_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_next_action_account (account_id),
  KEY ix_next_action_due (due_on),
  CONSTRAINT fk_next_action_account FOREIGN KEY (account_id)
    REFERENCES collections_accounts (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
