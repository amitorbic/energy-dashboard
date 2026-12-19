--
-- 063: collections agent — history of the daily runs.
--
-- One row each time the day is run (by the schedule or from the Today page):
-- when, who started it, and what it did. `summary` is JSON: accounts checked,
-- letters drafted / released / refreshed, optional steps skipped because
-- nobody did them in time, and accounts that failed. Needs 061 and 062 first.
--
-- New table only; nothing existing is altered.

CREATE TABLE IF NOT EXISTS collections_agent_runs (
  id          INT AUTO_INCREMENT PRIMARY KEY,
  run_date    DATE         NOT NULL,
  run_trigger VARCHAR(20)  NOT NULL,              -- SCHEDULED | MANUAL
  started_by  VARCHAR(100) NOT NULL,
  status      VARCHAR(20)  NOT NULL,              -- RUNNING | DONE | FAILED
  started_at  DATETIME     NOT NULL,              -- UTC
  finished_at DATETIME     DEFAULT NULL,          -- UTC
  summary     MEDIUMTEXT   DEFAULT NULL,          -- JSON
  error       VARCHAR(500) DEFAULT NULL,
  KEY ix_agent_runs_date (run_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
