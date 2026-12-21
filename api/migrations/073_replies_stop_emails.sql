--
-- 073: collections agent: a customer can ask us to stop writing.
--
-- "Stop writing to me" pauses emails and letters only when the email came
-- from the address on the account (collections_replies.from_address, which 066
-- already has, compared with collections_accounts.customer_email). From any
-- other address it goes to a person and nothing is paused. Calls go on; a
-- disconnect notice the rules require is still given by Operations.
-- Needs 066 first.
--
-- One new column on collections_replies; nothing else is altered.

ALTER TABLE collections_replies
  ADD COLUMN stop_emails TINYINT(1) NOT NULL DEFAULT 0 AFTER stop_calls;  -- asked us to stop writing, from the email on record
