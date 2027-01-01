-- 099: payment audit, payment agent, and the rest of the payment gaps.
--
-- account_history columns     what an old system's file says about the kind of entry
-- cancel_rebill_closed        cancel/rebill items a person closed as "no adjustment needed"
-- adjustment_types columns    the group in the audit summary; which type is the returned payment fee
-- payment_audit_marks         a finding a person looked at (it opens again when the facts change)
-- payment_agent_rules         the agent's rulebook; only approved rules are followed
-- payment_agent_suggestions   what the agent found; nothing happens until a person confirms it
--
-- Needs 096 and 098. No existing row changes what a customer owes.

ALTER TABLE account_history
  ADD COLUMN trans_type   VARCHAR(50)   NULL,
  ADD COLUMN charge_code  VARCHAR(50)   NULL,
  ADD COLUMN charge_desc  VARCHAR(255)  NULL,
  ADD COLUMN tax_code     VARCHAR(50)   NULL,
  ADD COLUMN tax_desc     VARCHAR(255)  NULL,
  ADD COLUMN quantity     VARCHAR(50)   NULL;          -- as the file gives it

CREATE TABLE cancel_rebill_closed (
  cancel_rebill_id  INT NOT NULL PRIMARY KEY,
  reason            VARCHAR(500) NOT NULL,
  closed_by         VARCHAR(100) NOT NULL,
  closed_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE adjustment_types
  ADD COLUMN summary_group  VARCHAR(40) NOT NULL DEFAULT 'Miscellaneous',
  ADD COLUMN fee_for        VARCHAR(20) NULL,          -- RETURNED_PAYMENT: the agent suggests it after a bounce
  ADD COLUMN fee_since      DATETIME    NULL,          -- only payments returned after this get the suggestion
  ADD UNIQUE KEY uq_fee_for (fee_for);

UPDATE adjustment_types SET summary_group = 'Credit card'
 WHERE name IN ('CC Service Fee', 'CC Service Fee A', 'Declined CC');

-- Names only, from the June 2021 example file. Amounts are for the company to set.
INSERT IGNORE INTO adjustment_types (name, direction, summary_group, created_by) VALUES
  ('NSF Fee Refund', 'credit', 'Miscellaneous', 'system'),
  ('Declined CC Refund', 'credit', 'Credit card', 'system'),
  ('CC Service Fee Refund', 'credit', 'Credit card', 'system'),
  ('Disconnect for Non-Pay', 'charge', 'Disconnect/Reconnect', 'system'),
  ('Reconnection for Non-Pay', 'charge', 'Disconnect/Reconnect', 'system'),
  ('Disconnection Notice', 'charge', 'Disconnect/Reconnect', 'system'),
  ('Early Termination Fee', 'charge', 'Miscellaneous', 'system'),
  ('ETF Reversed: Settlement', 'credit', 'Miscellaneous', 'system'),
  ('ETF Reversed: Inadvertent Loss', 'credit', 'Miscellaneous', 'system'),
  ('Admin Fee', 'charge', 'Miscellaneous', 'system'),
  ('Default Contract Adjustment', 'either', 'Miscellaneous', 'system'),
  ('Deposit Refund', 'credit', 'Miscellaneous', 'system'),
  ('Refund Check Mailed', 'charge', 'Miscellaneous', 'system');

CREATE TABLE payment_audit_marks (
  id           INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  ref          VARCHAR(120) NOT NULL,                  -- check:what it is about
  fingerprint  CHAR(64) NOT NULL,                      -- the facts it was marked on
  note         VARCHAR(500) NOT NULL,
  done_by      VARCHAR(100) NOT NULL,
  done_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_ref (ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE payment_agent_rules (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  rule_text       TEXT NOT NULL,
  status          VARCHAR(12) NOT NULL DEFAULT 'DRAFT',   -- DRAFT, APPROVED, RETIRED
  kind            VARCHAR(12) NULL,                       -- SETTING, LOCKED, NO_SETTING, UNCLEAR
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
  KEY ix_rules (status, setting_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE payment_agent_suggestions (
  id               INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind             VARCHAR(20) NOT NULL,                  -- RETURNED, FEE
  source_key       VARCHAR(80) NOT NULL,                  -- one suggestion per source, also after a no
  payment_id       INT NULL,                              -- FEE: the returned payment; RETURNED: set when confirmed
  customer_id      VARCHAR(50) NULL,
  amount           DECIMAL(12,2) NULL,
  item_date        DATE NULL,
  reference        VARCHAR(100) NULL,
  reason           VARCHAR(255) NULL,
  status           VARCHAR(12) NOT NULL DEFAULT 'PENDING',  -- PENDING, CONFIRMED, DECLINED
  ledger_entry_id  INT NULL,                              -- FEE: the adjustment made from it
  created_by       VARCHAR(100) NOT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_by       VARCHAR(100) NULL,
  decided_at       DATETIME NULL,
  decided_note     VARCHAR(500) NULL,
  UNIQUE KEY uq_source (source_key),
  KEY ix_status (status, kind)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
