--
-- 066: collections agent — customer email replies the agent read.
--
-- One row per reply: what the customer wrote (without the quoted mail and long
-- numbers), what the agent understood, and what it did. For now these are only
-- made-up replies on DEMO accounts; no mailbox is connected. handoff_kind is set
-- when a person has to take over; the account is held while a LEGAL handoff
-- (lawyer, bankruptcy) is not marked handled, as with calls (064).
-- Needs 062 first.
--
-- New table only; nothing existing is altered.

CREATE TABLE IF NOT EXISTS collections_replies (
  id             INT AUTO_INCREMENT PRIMARY KEY,
  account_id     INT UNSIGNED NOT NULL,           -- matches collections_accounts.id
  is_test        TINYINT(1)   NOT NULL DEFAULT 1, -- typed on the page, not from a mailbox
  from_address   VARCHAR(255) DEFAULT NULL,       -- NULL = the address on the account
  body           TEXT         NOT NULL,           -- what the customer wrote, cleaned
  language       VARCHAR(5)   NOT NULL DEFAULT 'en', -- en | es | other
  understood     TEXT         NOT NULL,           -- JSON: what the AI read in it
  outcome        VARCHAR(30)  NOT NULL,           -- PROMISED | PLAN | MANAGER | ANSWERED | HANDOFF | NOTHING
  summary        TEXT         NOT NULL,           -- plain-language result
  outbox_id      INT          DEFAULT NULL,       -- the drafted answer (collections_outbox.id)
  handoff_kind   VARCHAR(30)  DEFAULT NULL,       -- see HANDOFFS in utils/collections_reply.py
  stop_calls     TINYINT(1)   NOT NULL DEFAULT 0, -- asked us to stop calling
  entered_by     VARCHAR(100) NOT NULL,
  handled_at     DATETIME     DEFAULT NULL,       -- UTC
  handled_by     VARCHAR(100) DEFAULT NULL,
  created_at     DATETIME     NOT NULL,           -- UTC
  KEY ix_replies_account (account_id, id),
  CONSTRAINT fk_replies_account FOREIGN KEY (account_id)
    REFERENCES collections_accounts (id) ON DELETE CASCADE,
  CONSTRAINT fk_replies_outbox FOREIGN KEY (outbox_id)
    REFERENCES collections_outbox (id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
