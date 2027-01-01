-- 105: the agent oversight log.
--
-- Who opened the oversight screen, who was refused, and which findings a
-- manager marked as looked at (or opened again), with their note. The code
-- only adds rows: nothing in it changes or deletes one. The oversight screen
-- does not open when this table is missing.
--
-- One new table; nothing else is altered. Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE oversight_log (
  id           BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  at_utc       DATETIME NOT NULL,
  username     VARCHAR(100) NOT NULL,
  user_id      INT NULL,
  action       VARCHAR(12) NOT NULL,          -- OPENED, REFUSED, LOOKED_AT, REOPENED
  check_key    VARCHAR(60) NULL,
  ref_id       BIGINT NULL,                   -- the record the finding is about
  fingerprint  CHAR(64) NULL,                 -- the finding as it was; it comes back when it changes
  note         VARCHAR(500) NULL,
  KEY ix_oversight_finding (check_key, ref_id, id),
  KEY ix_oversight_at (at_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
