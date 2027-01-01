-- 104: deal entry (a load of deals is read, approved by a person, and can be undone as a whole),
--      with the corrections it needs in Hedging and DAM.
--
--   hedge_book       + 2x16 blocks, + buy_sell (deals already there become Buy), + load_id
--   dam_purchases    + load_id; several deals can now share a location and hour. The old key allowed one row
--                    per date, hour and zone, so a second deal overwrote the first
--   deal_loads       one row per file or text given to deal entry, with who approved or undid it
--   deal_load_lines  what was read from it, before approval; kept afterwards
--   deal_history     every add, change, delete and undo in Hedging and DAM, with the values before and after
--
-- ALTERs two existing tables: check the live schema first (SHOW CREATE TABLE). No existing row is lost:
-- the new dam_purchases key is wider than the old one.

ALTER TABLE hedge_book
  MODIFY block_type ENUM('7x8','7x16','5x16','7x24','HOURLY','2x16') NOT NULL,
  ADD COLUMN buy_sell ENUM('Buy','Sell') NOT NULL DEFAULT 'Buy',
  ADD COLUMN load_id INT NULL,
  ADD KEY idx_hedge_load (load_id);

ALTER TABLE dam_purchases
  ADD COLUMN load_id INT NULL,
  DROP KEY uq_dam,
  ADD UNIQUE KEY uq_dam_deal (oper_date, hour_ending, location, deal_number, buy_sell),
  ADD KEY idx_dam_load (load_id);

CREATE TABLE deal_loads (
  id           INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind         ENUM('BLOCKS','HOURLY','CONFIRMATION') NOT NULL,
  source_name  VARCHAR(255) NOT NULL,
  fingerprint  CHAR(64) NOT NULL,                      -- of the content, so the same file is not loaded twice
  status       ENUM('PENDING','APPROVED','DECLINED','UNDONE') NOT NULL DEFAULT 'PENDING',
  note         VARCHAR(500) NULL,
  made_by      VARCHAR(100) NOT NULL,
  made_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  decided_by   VARCHAR(100) NULL,                      -- approved or declined
  decided_at   DATETIME NULL,
  undone_by    VARCHAR(100) NULL,
  undone_at    DATETIME NULL,
  KEY idx_deal_load_fingerprint (fingerprint, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE deal_load_lines (
  id               BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  load_id          INT NOT NULL,
  line_no          INT NOT NULL,                       -- row in the file
  deal_key         INT NOT NULL,                       -- lines of one deal share it, also before it has a number
  left_out         TINYINT NOT NULL DEFAULT 0,
  deal_number      VARCHAR(50) NULL,
  trade_date       DATE NULL,
  delivery_start   DATE NULL,
  delivery_end     DATE NULL,
  block_type       VARCHAR(10) NULL,
  oper_date        DATE NULL,
  hour_ending      TINYINT NULL,
  location         VARCHAR(30) NULL,
  volume_mw        DECIMAL(10,4) NULL,
  price            DECIMAL(10,4) NULL,
  buy_sell         VARCHAR(4) NULL,
  instrument_type  VARCHAR(12) NULL,
  hr_value         DECIMAL(8,4) NULL,
  gas_price        DECIMAL(8,4) NULL,
  counterparty     VARCHAR(100) NULL,
  source           VARCHAR(10) NULL,
  notes            VARCHAR(500) NULL,
  unread           TEXT NULL,                          -- JSON: field -> why its value could not be used
  KEY idx_deal_load_line (load_id, deal_key),
  CONSTRAINT fk_deal_load_line FOREIGN KEY (load_id) REFERENCES deal_loads (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE deal_history (
  id           BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  book         ENUM('HEDGE','DAM') NOT NULL,
  row_id       INT NOT NULL,
  deal_number  VARCHAR(50) NULL,
  action       ENUM('ADDED','CHANGED','DELETED','UNDONE') NOT NULL,
  before_json  LONGTEXT NULL,
  after_json   LONGTEXT NULL,
  load_id      INT NULL,
  who          VARCHAR(100) NOT NULL,
  at           DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_deal_history_row (book, row_id),
  KEY idx_deal_history_deal (deal_number),
  KEY idx_deal_history_load (load_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
