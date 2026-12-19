-- 059: index the collections account key (customer id, ESIID).
--
-- The AR importer now keys accounts on (account_number, esiid) instead of
-- esiid alone: in 2015-2021 weekly AR history 1,144 premises were billed under
-- more than one customer id (the premise changed hands), and each is its own
-- debt. Every weekly import looks up each row by this pair.
--
-- Not UNIQUE on purpose: existing rows may already hold duplicates. Check with
--   SELECT account_number, esiid, COUNT(*) FROM collections_accounts
--   GROUP BY 1, 2 HAVING COUNT(*) > 1;
-- and make it unique in a later migration once that returns nothing.
--
-- Check first that it isn't already there:
--   SHOW INDEX FROM collections_accounts WHERE Key_name = 'idx_acct_esiid';

ALTER TABLE collections_accounts
  ADD INDEX idx_acct_esiid (account_number, esiid);
