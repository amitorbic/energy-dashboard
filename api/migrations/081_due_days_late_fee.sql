-- 081: due days and late fee (billing engine step 3).
--
-- contract_renewal.due_days / late_fee_pct: the customer's own terms, set at
-- enrollment on the contract. NULL = the company default (BILL_DUE_DAYS,
-- default 16; LATE_FEE_PCT, default 5). late_fee_pct 0 = no late fee.
--
-- account_ledger: new entry type 'late_fee'. A daily run charges it once the
-- due date has passed, on the bill's unpaid amount; late fees themselves are
-- never charged a late fee. late_fee_invoice_id = the bill the fee is for;
-- unique, so a bill gets one late fee at most.
--
-- invoices.due_date already exists (never filled until now).
-- Additive; needs 077 first.

ALTER TABLE contract_renewal
  ADD COLUMN due_days     SMALLINT     NULL DEFAULT NULL,
  ADD COLUMN late_fee_pct DECIMAL(5,2) NULL DEFAULT NULL;

ALTER TABLE account_ledger
  MODIFY COLUMN entry_type ENUM('opening_balance','invoice','payment','returned_payment',
                                'adjustment','transfer','rebill','late_fee') NOT NULL,
  ADD COLUMN late_fee_invoice_id INT NULL DEFAULT NULL AFTER invoice_id,
  ADD UNIQUE KEY uq_late_fee_invoice (late_fee_invoice_id);
