-- 058: ERCOT seven-day load forecast by model and weather zone (NP3-565-CD)
-- Loaded once a day by api/pull_ercot_model_forecast.py (last posting before 7 AM CT).
-- Shared reference data: needed in the source DB and every tenant DB.

CREATE TABLE IF NOT EXISTS ercot_lfc_model (
  id             BIGINT AUTO_INCREMENT PRIMARY KEY,
  publish_date   DATE         NOT NULL,
  publish_time   TIME         NOT NULL,
  delivery_date  DATE         NOT NULL,
  hour_ending    TINYINT      NOT NULL,
  model          VARCHAR(20)  NOT NULL,
  in_use         TINYINT(1)   NOT NULL DEFAULT 0,   -- 1 = the model ERCOT chose
  coast          DECIMAL(12,4) DEFAULT NULL,
  east           DECIMAL(12,4) DEFAULT NULL,
  far_west       DECIMAL(12,4) DEFAULT NULL,
  north          DECIMAL(12,4) DEFAULT NULL,
  north_central  DECIMAL(12,4) DEFAULT NULL,
  south_central  DECIMAL(12,4) DEFAULT NULL,
  southern       DECIMAL(12,4) DEFAULT NULL,
  west           DECIMAL(12,4) DEFAULT NULL,
  UNIQUE KEY uq_model_hour (delivery_date, hour_ending, model, publish_date, publish_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
