-- 100: ICE futures settlement prices, and the ERCOT heat rates worked out from them.
--
-- ice_settlements:  one row per trade date, contract code and delivery period, as
--   printed in ICE's end-of-day report. Blank in the report = NULL here (open interest
--   is blank until ICE publishes it the next business day).
--     contract        ICE's own label: 'Jan27' is a month, 'Jan-04-27' a single day
--     delivery_start  the first day of that delivery period
-- ice_heat_rates:   one row per trade date, delivery month and hub.
--     peak_price      ICE 5x16 contract: ERN, ERH, ERS, ERW
--     off_peak_price  ICE off-peak (wrap) contract: NEB, HEB, SEB, WEB
--     gas_price       Henry Hub settlement for that month on the trade date.
--                     NULL = no gas price that day, and then no heat rates either
--     factor_2x16     the monthly factor used: 2x16 = wrap x factor
--     hours_*         hours of the month used for the 7x8 and 7x24 rates
--     hr_*            heat rates (price / gas price)
--   The factor and the hours are kept on the row so an old result can be explained
--   even if they change later.
--
-- Two new tables; nothing else is altered (heat_rates and gas_strip, which pricing
-- uses, are not touched). Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE ice_settlements (
  id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  trade_date      DATE NOT NULL,
  code            VARCHAR(10) NOT NULL,
  contract_name   VARCHAR(150) NOT NULL,
  contract        VARCHAR(12) NOT NULL,
  delivery_start  DATE NOT NULL,
  open_price      DECIMAL(14,5) NULL,
  high_price      DECIMAL(14,5) NULL,
  low_price       DECIMAL(14,5) NULL,
  close_price     DECIMAL(14,5) NULL,
  price           DECIMAL(14,5) NOT NULL,
  price_change    DECIMAL(14,5) NULL,
  volume          INT NULL,
  oi              INT NULL,
  oi_change       INT NULL,
  efp             INT NULL,
  efs             INT NULL,
  block_volume    INT NULL,
  spread_volume   INT NULL,
  source_file     VARCHAR(255) NOT NULL,
  loaded_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_ice_settlement (trade_date, code, contract),
  KEY idx_ice_code_month (code, delivery_start)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ice_heat_rates (
  id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  trade_date      DATE NOT NULL,
  delivery_month  DATE NOT NULL,
  hub             VARCHAR(10) NOT NULL,                -- North, Houston, South, West
  peak_price      DECIMAL(14,5) NOT NULL,
  off_peak_price  DECIMAL(14,5) NOT NULL,
  gas_price       DECIMAL(10,4) NULL,
  factor_2x16     DECIMAL(6,4) NOT NULL,
  hours_5x16      SMALLINT NOT NULL,
  hours_2x16      SMALLINT NOT NULL,
  hours_7x8       SMALLINT NOT NULL,
  hr_5x16         DECIMAL(12,6) NULL,
  hr_wrap         DECIMAL(12,6) NULL,
  hr_2x16         DECIMAL(12,6) NULL,
  hr_7x8          DECIMAL(12,6) NULL,
  hr_7x24         DECIMAL(12,6) NULL,
  hr_7x16         DECIMAL(12,6) NULL,
  loaded_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_ice_heat_rate (trade_date, delivery_month, hub)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
