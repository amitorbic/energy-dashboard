-- 078: Cancel / rebill.
--
-- A utility can cancel a usage (867) or charge (810) document it already
-- sent, and send a replacement. The engine now keeps the cancelled rows for
-- history, marks them cancelled, and builds a new billing period for the
-- replacement. A posted invoice for a cancelled period is marked cancelled
-- and gets a credit row in account_ledger (entry_type 'rebill') that the next
-- bill picks up.
--
-- 1. purpose on edi_867_usage / edi_810_line_items: field 3 of the D-row
--    (ORIGINAL, ORIGINAL_FINAL seen in the samples; cancels/replaces kept as
--    sent).
-- 2. New statuses: 'cancelled' (this row was cancelled), 'cancel' (this row
--    is the cancel instruction itself), 'held' (purpose not recognised, or a
--    cancel that matched nothing -- waits for a person).
-- 3. The UNIQUE (esi_id, service_start, service_end) keys on edi_867_usage
--    and billing_periods are replaced by plain indexes: after a cancel the
--    same ESI + period comes again. "One live row per ESI + period" is now
--    checked in code (rows that are not cancelled).
-- 4. billing_periods / invoices get cancel bookkeeping columns, and
--    invoices.status gets 'cancelled'.
--
-- Run by hand. Check first that no row would break the new enums (they only
-- add values, so none can).

ALTER TABLE edi_867_usage
  ADD COLUMN purpose VARCHAR(20) NOT NULL DEFAULT 'ORIGINAL' AFTER document_tracking_number,
  MODIFY COLUMN status ENUM('unmatched','matched','no_contract','cancelled','cancel','held')
    NOT NULL DEFAULT 'unmatched',
  ADD COLUMN cancelled_by_id INT DEFAULT NULL AFTER billing_period_id,
  DROP INDEX uq_esi_period,
  ADD INDEX idx_esi_period (esi_id, service_start, service_end);

ALTER TABLE edi_810_line_items
  ADD COLUMN purpose VARCHAR(20) NOT NULL DEFAULT 'ORIGINAL' AFTER original_document_id,
  MODIFY COLUMN status ENUM('unmapped','mapped','excluded','cancelled','cancel','held')
    NOT NULL DEFAULT 'unmapped',
  ADD COLUMN cancelled_by_id INT DEFAULT NULL AFTER billing_period_id;

ALTER TABLE billing_periods
  MODIFY COLUMN status ENUM('draft','reviewed','approved','invoiced','cancelled')
    NOT NULL DEFAULT 'draft',
  ADD COLUMN replaces_billing_period_id INT DEFAULT NULL AFTER edi_867_id,
  ADD COLUMN cancelled_at DATETIME DEFAULT NULL,
  ADD COLUMN cancelled_by VARCHAR(100) DEFAULT NULL,
  ADD COLUMN cancel_reason VARCHAR(255) DEFAULT NULL,
  DROP INDEX uq_esi_period,
  ADD INDEX idx_esi_period (esi_id, service_start, service_end),
  ADD INDEX idx_replaces (replaces_billing_period_id);

ALTER TABLE invoices
  MODIFY COLUMN status ENUM('draft','posted','sent','paid','void','cancelled')
    NOT NULL DEFAULT 'draft',
  ADD COLUMN cancelled_at DATETIME DEFAULT NULL,
  ADD COLUMN cancel_reason VARCHAR(255) DEFAULT NULL,
  ADD COLUMN credit_entry_id INT DEFAULT NULL;
