-- 101: shadow settlement: what ERCOT sends, kept as it is, and the formulas that use it.
--
-- settlement_codes:    one row per item ERCOT names in a HEADER file. New items are added by
--   themselves when a file brings them, so a new ERCOT charge needs no code or table change.
--     file_set    ERCOT's own label: CODE = the REP's own extract, MODE = market-wide
--     family      the file it came in: LLSOUTPUT, DAIOUTPUT, MKTINPUT, RTMOUTPUT ...
--     ercot_id    ERCOT's number for the item inside that family
--     header_row  the whole header line as ERCOT sent it
-- settlement_data:     one row per item, operating day and settlement run.
--     duns             the REP's DUNS for its own extract; blank for market-wide data
--     interval_values  ERCOT's values as a JSON list, in time order. A list and not 96 columns,
--                      because hourly items have 24, clock-change days 92 or 100
--     interval_seconds 900, 3600 ...; NULL = one single value for start_time to stop_time
--     status           ERCOT's status marks for the intervals, where it sent any
--   Loading a file again replaces that day and run.
-- settlement_formulas: how a charge is worked out from the codes. Kept as data, so users add or
--   change one on the screen. A change over time is a second row with its own dates.
--     [CODE]     an ERCOT item; * stands for anything, and then all matches are added up
--     {Name}     the result of another formula
--     Worked out for every 15 minutes; an hourly item has the same value in its four quarters.
--     month_total  how the month figure is made: sum, or average of the 15-minute values
--
-- Three new tables; nothing else is altered (ercot_dai*/ercot_lls* stay as they are).
-- Runs on MariaDB 10.4 and MySQL 8.

CREATE TABLE settlement_codes (
  id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  file_set    VARCHAR(10) NOT NULL,
  family      VARCHAR(30) NOT NULL,
  ercot_id    BIGINT NOT NULL,
  code        VARCHAR(160) NOT NULL,
  header_row  TEXT NOT NULL,
  first_seen  DATE NOT NULL,
  last_seen   DATE NOT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_settlement_code (file_set, family, ercot_id, code),
  KEY idx_settlement_code (code)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE settlement_data (
  id                BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  code_id           BIGINT NOT NULL,
  oper_date         DATE NOT NULL,
  settlement_run    VARCHAR(30) NOT NULL,
  duns              VARCHAR(20) NOT NULL DEFAULT '',
  start_time        DATETIME NOT NULL,
  stop_time         DATETIME NOT NULL,
  interval_seconds  INT NULL,
  interval_count    INT NOT NULL,
  uom               VARCHAR(20) NULL,
  interval_values   MEDIUMTEXT NOT NULL,
  status            VARCHAR(300) NULL,
  source_file       VARCHAR(255) NOT NULL,
  loaded_at         DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_settlement_data (oper_date, settlement_run, duns, code_id),
  KEY idx_settlement_data_code (code_id, oper_date),
  CONSTRAINT fk_settlement_data_code FOREIGN KEY (code_id) REFERENCES settlement_codes (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE settlement_formulas (
  id              INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name            VARCHAR(100) NOT NULL,
  description     VARCHAR(500) NULL,
  unit            VARCHAR(20) NOT NULL,
  formula         TEXT NOT NULL,
  month_total     ENUM('sum','average') NOT NULL DEFAULT 'sum',
  effective_from  DATE NOT NULL DEFAULT '2000-01-01',
  effective_to    DATE NULL,
  sort_order      INT NOT NULL DEFAULT 0,
  updated_by      VARCHAR(100) NULL,
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_settlement_formula (name, effective_from)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO settlement_formulas (sort_order, name, description, unit, month_total, formula) VALUES
 (10, 'Load Houston', 'Our load with losses and UFE', 'MWh', 'sum', '[LSEGUFE_*_LZ_HOUSTON_*]'),
 (11, 'Load North',   'Our load with losses and UFE', 'MWh', 'sum', '[LSEGUFE_*_LZ_NORTH_*]'),
 (12, 'Load South',   'Our load with losses and UFE', 'MWh', 'sum', '[LSEGUFE_*_LZ_SOUTH_*]'),
 (13, 'Load West',    'Our load with losses and UFE', 'MWh', 'sum', '[LSEGUFE_*_LZ_WEST_*]'),
 (14, 'Load total',   'Our load with losses and UFE, every zone', 'MWh', 'sum', '[LSEGUFE_*]'),
 (15, 'Load before losses', 'Our load without losses and UFE, every zone', 'MWh', 'sum', '[LSEGUNADJ_*]'),
 (20, 'Price LZ Houston', 'Real-time load zone price', '$/MWh', 'average', '[RTSPP_LZ_HOUSTON]'),
 (21, 'Price LZ North',   'Real-time load zone price', '$/MWh', 'average', '[RTSPP_LZ_NORTH]'),
 (22, 'Price LZ South',   'Real-time load zone price', '$/MWh', 'average', '[RTSPP_LZ_SOUTH]'),
 (23, 'Price LZ West',    'Real-time load zone price', '$/MWh', 'average', '[RTSPP_LZ_WEST]'),
 (24, 'Price HB Houston', 'Real-time hub price', '$/MWh', 'average', '[RTSPP_HB_HOUSTON]'),
 (25, 'Price HB North',   'Real-time hub price', '$/MWh', 'average', '[RTSPP_HB_NORTH]'),
 (26, 'Price HB South',   'Real-time hub price', '$/MWh', 'average', '[RTSPP_HB_SOUTH]'),
 (27, 'Price HB West',    'Real-time hub price', '$/MWh', 'average', '[RTSPP_HB_WEST]'),
 (30, 'Load at real-time price', 'Load of the four zones at their real-time price', '$', 'sum',
      '{Load Houston}*{Price LZ Houston} + {Load North}*{Price LZ North} + {Load South}*{Price LZ South} + {Load West}*{Price LZ West}'),
 (40, 'Non-Spin', 'Price x quantity bought and self-arranged, shared over ERCOT load', '$/MWh', 'average', '[NSPR]*([NSQTOT]+[SANSQTOT])/[HRTAMLTOT]'),
 (41, 'Regulation Down', 'Price x quantity bought and self-arranged, shared over ERCOT load', '$/MWh', 'average', '[RDPR]*([RDQTOT]+[SARDQTOT])/[HRTAMLTOT]'),
 (42, 'Regulation Up', 'Price x quantity bought and self-arranged, shared over ERCOT load', '$/MWh', 'average', '[RUPR]*([RUQTOT]+[SARUQTOT])/[HRTAMLTOT]'),
 (43, 'Responsive Reserve', 'Price x quantity bought and self-arranged, shared over ERCOT load', '$/MWh', 'average', '[RRPR]*([RRQTOT]+[SARRQTOT])/[HRTAMLTOT]'),
 (44, 'Revenue neutrality', 'Market total shared over ERCOT load; the two CRR totals are hourly', '$/MWh', 'average',
      '-([RTEIAMTTOT]+[RTCCAMTTOT]+[BLTRAMTTOT]+[RTDCIMPAMTTOT]+[RTDCEXPAMTTOT]+([RTOBLAMTTOT]+[RTOBLLOAMTTOT])/4)/[RTAMLTOT]'),
 (45, 'Black start', 'Market total shared over ERCOT load', '$/MWh', 'average', '-[BSSAMTTOT]/[HRTAMLTOT]'),
 (46, 'Base point deviation', 'Market total shared over ERCOT load', '$/MWh', 'average', '-[BPDAMTTOT]/[RTAMLTOT]'),
 (47, 'Reliability deployment imbalance', 'Market total shared over ERCOT load', '$/MWh', 'average', '-[RTRDASIAMTTOT]/[RTAMLTOT]'),
 (48, 'Ancillary imbalance', 'Market total shared over ERCOT load', '$/MWh', 'average', '-[RTASIAMTTOT]/[RTAMLTOT]'),
 (49, 'Emergency energy', 'Market total shared over ERCOT load; ERCOT leaves it out on some days', '$/MWh', 'average', '-OPT([EMREAMTTOT])/[RTAMLTOT]'),
 (60, 'Shared charges', 'The shared ERCOT charges above, together', '$/MWh', 'average',
      '{Non-Spin}+{Regulation Down}+{Regulation Up}+{Responsive Reserve}+{Revenue neutrality}+{Black start}+{Base point deviation}+{Reliability deployment imbalance}+{Ancillary imbalance}+{Emergency energy}'),
 (61, 'Shared charges on our load', 'Shared charges x our load', '$', 'sum', '{Shared charges}*{Load total}');
