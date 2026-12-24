-- 088: what the enrollment audit has looked at, kept by the audit itself.
--
-- Until now an audit approve/dismiss wrote confirmation_log.enroll_check,
-- which is also how the enrollment engine knows a confirmation is enrolled:
-- dismissing one in the audit removed it from Pending Enrollment.
--
-- kind 'confirmation': the audit is done with this confirmation (ref = its sid).
-- kind 'mismatch':     a person reviewed one difference and accepted it. The two
--                      values are part of it (fingerprint), so it comes back if
--                      either changes.
--
-- New table only; no existing table is changed.

CREATE TABLE enrollment_audit_marks (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind VARCHAR(20) NOT NULL,
  ref VARCHAR(150) NOT NULL,
  fingerprint VARCHAR(64) NULL,
  note VARCHAR(500) NULL,
  done_by VARCHAR(200) NOT NULL,
  done_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_audit_mark (kind, ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
