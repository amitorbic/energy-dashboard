-- 097: one payment for a master account, posted to several meters.
--
-- payment_split_parts:    one row per meter that got a share of a payment. Each
--   share is its own row in `payments` (payment_id) and in the account ledger;
--   waiting_id is the one payment they came from. Written when the payment is
--   posted, removed when it is unposted (payments_history keeps what it was),
--   kept when it bounces or is reversed.
-- payment_split_credits:  a meter's credit moved to a meter that owes, posted
--   together with the payment: the two account_ledger rows of that transfer.
--   They are only ever taken back together with the payment.
--
-- Two new tables; nothing else is altered. Safe with existing rows. Needs 094 and 096.
-- Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE payment_split_parts (
  id           INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  waiting_id   INT NOT NULL,
  payment_id   INT NOT NULL,
  customer_id  VARCHAR(50) NOT NULL,
  esi_id       VARCHAR(50) NOT NULL,
  owed         DECIMAL(12,2) NOT NULL,                 -- just before posting
  amount       DECIMAL(10,2) NOT NULL,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_payment (payment_id),
  UNIQUE KEY uq_meter (waiting_id, customer_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE payment_split_credits (
  id             INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  waiting_id     INT NOT NULL,
  credit_entry_id INT NOT NULL,                        -- the meter that had the credit: goes up
  owed_entry_id  INT NOT NULL,                         -- the meter that owes: goes down
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_credit_entry (credit_entry_id),
  UNIQUE KEY uq_owed_entry (owed_entry_id),
  KEY idx_waiting (waiting_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
