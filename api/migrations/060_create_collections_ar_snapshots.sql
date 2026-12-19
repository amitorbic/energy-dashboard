-- 060: weekly AR snapshots + saved AR sheet layouts.
--
-- collections_accounts holds only the latest state of each debt. Collections
-- learns from movement (who cured, who rolled to 61+, who paid partially),
-- which needs every week kept. One import = one as-of date; re-importing the
-- same date replaces that week's lines.
--
-- collections_ar_layouts: the approved column mapping per sheet layout
-- (fingerprint = hash of the normalized header set). A known layout is applied
-- without asking; a near match (stray column) only asks about what changed.
-- Replaces the single AR_SHEET row in column_mappings, which stays as a
-- fallback for older uploads.
--
-- All new tables; nothing existing is altered.

CREATE TABLE IF NOT EXISTS collections_ar_layouts (
  id           INT AUTO_INCREMENT PRIMARY KEY,
  fingerprint  CHAR(16)     NOT NULL,
  headers      TEXT         NOT NULL,   -- JSON list, as in the file
  mapping      TEXT         NOT NULL,   -- JSON {column: field}
  approved_by  VARCHAR(100) DEFAULT NULL,
  created_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at   DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_ar_layout_fp (fingerprint)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collections_ar_imports (
  id            INT AUTO_INCREMENT PRIMARY KEY,
  as_of         DATE          NOT NULL,   -- date the sheet describes
  source        VARCHAR(20)   NOT NULL DEFAULT 'UPLOAD',   -- UPLOAD | HISTORY
  filename      VARCHAR(255)  DEFAULT NULL,
  fingerprint   CHAR(16)      DEFAULT NULL,
  row_count     INT           NOT NULL DEFAULT 0,
  total_due     DECIMAL(14,2) NOT NULL DEFAULT 0,
  past_due      DECIMAL(14,2) NOT NULL DEFAULT 0,   -- total_due minus current
  created       INT           NOT NULL DEFAULT 0,   -- accounts created / updated
  updated       INT           NOT NULL DEFAULT 0,
  skipped       INT           NOT NULL DEFAULT 0,
  uploaded_by   VARCHAR(100)  DEFAULT NULL,
  created_at    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_ar_import_asof (as_of)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collections_ar_snapshot (
  id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
  import_id           INT           NOT NULL,
  as_of               DATE          NOT NULL,
  account_id          INT           DEFAULT NULL,   -- collections_accounts.id when linked
  account_number      VARCHAR(100)  NOT NULL,
  esiid               VARCHAR(30)   NOT NULL,
  customer_name       VARCHAR(255)  DEFAULT NULL,
  segment             VARCHAR(30)   DEFAULT NULL,   -- utils/customer_segment.py
  segment_confidence  DECIMAL(3,2)  DEFAULT NULL,
  status              VARCHAR(12)   DEFAULT NULL,   -- sheet's customer status (A/I/G...)
  track               VARCHAR(10)   DEFAULT NULL,   -- ACTIVE / INACTIVE derived from status
  total_due           DECIMAL(12,2) DEFAULT NULL,
  current_due         DECIMAL(12,2) DEFAULT NULL,
  aging_0_30          DECIMAL(12,2) DEFAULT NULL,
  aging_31_60         DECIMAL(12,2) DEFAULT NULL,
  aging_61_90         DECIMAL(12,2) DEFAULT NULL,
  aging_90_plus       DECIMAL(12,2) DEFAULT NULL,
  days_overdue        INT           DEFAULT NULL,
  last_payment_date   DATE          DEFAULT NULL,
  last_payment_amount DECIMAL(12,2) DEFAULT NULL,
  broker_name         VARCHAR(255)  DEFAULT NULL,
  category            VARCHAR(60)   DEFAULT NULL,   -- desk category if the sheet has one
  UNIQUE KEY uq_ar_snap_line (import_id, account_number, esiid),
  KEY idx_ar_snap_key (account_number, esiid, as_of),
  KEY idx_ar_snap_asof (as_of),
  KEY idx_ar_snap_account (account_id),
  CONSTRAINT fk_ar_snap_import FOREIGN KEY (import_id)
    REFERENCES collections_ar_imports (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
