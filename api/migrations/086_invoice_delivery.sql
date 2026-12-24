-- 086: how each posted bill went out: printed, mailed, emailed.
--
-- The bill goes out by the bill mode on the customer's home
-- (enrollment_masterroll.bill_mode, added by enrollment): email, print or
-- printemail; blank = email. The mode used is copied onto the invoice when
-- the bill is first printed or emailed, so a later change to the home does
-- not rewrite what happened.
--
-- A bill becomes 'sent' (sent_at set) once every part of its mode is done:
--   email      -> emailed
--   print      -> printed and mailed
--   printemail -> printed, mailed and emailed
--
-- print_batch: the name of the ZIP of PDFs the bill was printed in.
-- emailed_to: the address the email actually went to (while testing, the
-- test address, not the customer's).
-- delivery_error: the last refusal or send failure, cleared when it works.
--
-- Existing table changed: check the live columns first (SHOW CREATE TABLE invoices).

ALTER TABLE invoices
  ADD COLUMN bill_mode      VARCHAR(20)  NULL,
  ADD COLUMN printed_at     DATETIME     NULL,
  ADD COLUMN print_batch    VARCHAR(60)  NULL,
  ADD COLUMN mailed_at      DATETIME     NULL,
  ADD COLUMN emailed_at     DATETIME     NULL,
  ADD COLUMN emailed_to     VARCHAR(500) NULL,
  ADD COLUMN delivery_error VARCHAR(500) NULL,
  ADD KEY idx_print_batch (print_batch);
