--
-- 076: tester logins end on a date.
--
-- users.access_until: the last day a tester (role 9) may log in. NULL = no end
-- date (every other login). Set by scripts/create_tester.py; checked on every
-- request in utils/tester_access.py's closed_reason.
-- Testers that already exist get 14 days from the day this runs.
--
-- One new column; runs on MariaDB 10.4 and MySQL 8.

ALTER TABLE users ADD COLUMN access_until DATE NULL DEFAULT NULL;

UPDATE users SET access_until = CURDATE() + INTERVAL 14 DAY WHERE role = 9;
