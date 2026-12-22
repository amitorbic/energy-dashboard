-- 080: cancel/rebill bucket -- old charge amount.
--
-- For an 810 cancel/rebill the bucket already keeps the new charges as sent
-- (document_amount). This adds the total of the original charge lines it
-- points at, so the adjustment for a billed period is known on arrival:
--   adjustment = new charge amount - old charge amount
-- (as iSigma's "Posted Amount"; a cancel has no new charges, so -old).
-- 867 (usage) items keep kWh before/after only.
--
-- Needs 079 first. Local dev only until the user runs it on live.

ALTER TABLE cancel_rebill_queue
  ADD COLUMN old_charge_amount DECIMAL(12,2) NULL AFTER document_amount;
