--
-- 065: collections agent — the language a customer speaks on calls.
--
-- NULL = not known yet, the agent opens in English. 'en' or 'es' is saved when
-- the confirmed customer changes the language during a call, so the next call
-- opens in it. Letters and emails are still English only.
--
-- One nullable column; nothing existing changes.

ALTER TABLE collections_accounts
  ADD COLUMN language CHAR(2) DEFAULT NULL;
