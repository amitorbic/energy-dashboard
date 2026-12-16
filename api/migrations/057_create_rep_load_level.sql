-- 057: REP volume level (company settled load / shape x ERCOT actual, recent days)
-- Written daily by api/refresh_company_shape.py together with rep_load_shape.
-- Used by get_forecast_data() to scale the next-7-days forecast to the company's current volume.

CREATE TABLE IF NOT EXISTS rep_load_level (
  id           BIGINT AUTO_INCREMENT PRIMARY KEY,
  rep_id       VARCHAR(50)    NOT NULL DEFAULT 'default',
  zone         VARCHAR(10)    NOT NULL,
  level        DECIMAL(10,6)  NOT NULL,            -- 1.0 = same volume as the shape
  window_from  DATE           NOT NULL,
  window_to    DATE           NOT NULL,            -- last settled day used
  days_used    SMALLINT       NOT NULL,
  built_at     DATETIME       DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_level (rep_id, zone)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
