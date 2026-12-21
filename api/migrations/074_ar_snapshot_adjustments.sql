--
-- 074: weekly AR sheet: keep the debit and credit adjustment columns.
--
-- The sheet has DEBIT ADJ and CREDIT ADJ. The agent uses them to tell a
-- customer who paid the bill but left a late fee or an adjustment apart from
-- one who did not pay: the first keeps getting reminders but never a
-- disconnect notice. Sheets loaded before this have NULL here, which means
-- "no adjustments known" (the old rule applies). Needs 060 first.
--
-- Two new nullable columns on collections_ar_snapshot; nothing else is altered.

ALTER TABLE collections_ar_snapshot
  ADD COLUMN debit_adj  DECIMAL(12,2) DEFAULT NULL AFTER last_payment_amount,
  ADD COLUMN credit_adj DECIMAL(12,2) DEFAULT NULL AFTER debit_adj;
