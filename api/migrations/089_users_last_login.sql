-- 089: when each login last signed in successfully.
-- Set by controllers/auth.py on every successful password login; NULL = never
-- signed in since this column was added. Shown by `scripts.create_tester list`.
-- Additive only; nothing else changes.
ALTER TABLE users ADD COLUMN last_login DATETIME NULL DEFAULT NULL;
