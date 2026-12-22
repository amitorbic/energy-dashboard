--
-- 077: account balance ledger, and balance fields on invoices.
--
-- account_ledger: every money event on one account (customer + ESI ID), the
-- master's own meter included. amount is signed: + owed, - credit. An
-- account's balance is the sum of its 'posted' rows. 'pending' rows can be
-- edited or voided; 'posted' rows are never changed, only corrected by a new
-- row (corrects_entry_id).
--
-- billed_invoice_id: the invoice whose bill picked the row up. A payment or
-- adjustment is picked up by the account's next invoice after it posts.
-- Code: controllers/account_ledger.py.
--
-- invoices gets previous_balance / payments_total / adjustments_total /
-- amount_due and account_number. total_amount stays the current charges
-- (tax included). Rule: amount_due = previous_balance + total_amount
--                                   + adjustments_total - payments_total.
--
-- New table + additive columns; runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE IF NOT EXISTS account_ledger (
  id                 INT            NOT NULL AUTO_INCREMENT,
  entry_no           VARCHAR(20)    NOT NULL,
  account_number     VARCHAR(100)   NULL DEFAULT NULL,
  esi_id             VARCHAR(30)    NOT NULL,
  entry_type         ENUM('opening_balance','invoice','payment','returned_payment',
                          'adjustment','transfer','rebill') NOT NULL,
  amount             DECIMAL(12,2)  NOT NULL,
  tax_amount         DECIMAL(12,2)  NOT NULL DEFAULT 0.00,
  reference          VARCHAR(100)   NULL DEFAULT NULL,
  description        VARCHAR(255)   NULL DEFAULT NULL,
  entry_date         DATE           NOT NULL,
  posted_date        DATE           NULL DEFAULT NULL,
  status             ENUM('pending','posted','void') NOT NULL DEFAULT 'pending',
  invoice_id         INT            NULL DEFAULT NULL,
  billed_invoice_id  INT            NULL DEFAULT NULL,
  payment_id         INT            NULL DEFAULT NULL,
  corrects_entry_id  INT            NULL DEFAULT NULL,
  transfer_group     VARCHAR(20)    NULL DEFAULT NULL,
  entry_source       ENUM('manual','system') NOT NULL DEFAULT 'system',
  entered_by         VARCHAR(100)   NOT NULL,
  modified_by        VARCHAR(100)   NULL DEFAULT NULL,
  modified_at        DATETIME       NULL DEFAULT NULL,
  plan_group         VARCHAR(20)    NULL DEFAULT NULL,
  utility_name       VARCHAR(100)   NULL DEFAULT NULL,
  market             VARCHAR(50)    NULL DEFAULT NULL,
  operating_company  VARCHAR(255)   NULL DEFAULT NULL,
  created_at         TIMESTAMP      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_entry_no (entry_no),
  UNIQUE KEY uq_payment_type (payment_id, entry_type),
  UNIQUE KEY uq_invoice_row (invoice_id),
  INDEX idx_account (esi_id, account_number),
  INDEX idx_billed (billed_invoice_id),
  INDEX idx_status (status),
  INDEX idx_transfer (transfer_group)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE invoices
  ADD COLUMN account_number    VARCHAR(100)  NULL DEFAULT NULL AFTER esi_id,
  ADD COLUMN previous_balance  DECIMAL(12,2) NOT NULL DEFAULT 0.00 AFTER tax_total,
  ADD COLUMN payments_total    DECIMAL(12,2) NOT NULL DEFAULT 0.00 AFTER previous_balance,
  ADD COLUMN adjustments_total DECIMAL(12,2) NOT NULL DEFAULT 0.00 AFTER payments_total,
  ADD COLUMN amount_due        DECIMAL(12,2) NOT NULL DEFAULT 0.00 AFTER adjustments_total;
