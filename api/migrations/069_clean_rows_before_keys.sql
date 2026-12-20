--
-- 069: clear the rows that stop 070 from putting the missing keys back.
--
-- The live import lost its keys (see 067). Since then:
--   * Without AUTO_INCREMENT, every new row in eight tables was saved with id 0.
--     They get real, unused numbers here.
--   * Without its unique key on esid, customer_forecast_dates kept the old row
--     when a newer upload came in, so those customers counted twice in portfolio
--     load. The older row is removed, which is what the upload itself does when
--     the key exists (ON DUPLICATE KEY UPDATE).
--   * ercot_load_history has some hours stored twice with the same values. Only
--     exact copies are removed, and one of each is kept.
--
-- Deletes rows, so TAKE A BACKUP FIRST (mysqldump). Run it right before 070 at a
-- quiet time: until 070 is in, new rows get id 0 again. Safe to run again.
-- All of it is one transaction: after an error nothing is changed.

SET @old_sql_mode = @@SESSION.sql_mode;
SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_AUTO_VALUE_ON_ZERO';

DROP TEMPORARY TABLE IF EXISTS fix069_newest;
DROP TEMPORARY TABLE IF EXISTS fix069_hours;
DROP TEMPORARY TABLE IF EXISTS fix069_contracts;
DROP TEMPORARY TABLE IF EXISTS fix069_report;
CREATE TEMPORARY TABLE fix069_report (step INT PRIMARY KEY, what VARCHAR(90), rows_changed INT);

START TRANSACTION;

-- 1. Customers in the forecast twice: the row saved without a number is the newer one.
CREATE TEMPORARY TABLE fix069_newest (INDEX (esid)) AS
  SELECT esid, MAX(updated_at) AS updated_at
    FROM customer_forecast_dates WHERE id = 0 GROUP BY esid;
DELETE t FROM customer_forecast_dates t
  JOIN fix069_newest n ON n.esid = t.esid
 WHERE t.id <> 0 AND t.updated_at <= n.updated_at;
INSERT INTO fix069_report VALUES (1, 'customer_forecast_dates: older copies removed', ROW_COUNT());

SET @n = (SELECT COALESCE(MAX(id), 0) FROM customer_forecast_dates);
UPDATE customer_forecast_dates SET id = (@n := @n + 1) WHERE id = 0;
INSERT INTO fix069_report VALUES (2, 'customer_forecast_dates: numbered', ROW_COUNT());

SET @n = (SELECT COALESCE(MAX(id), 0) FROM future_forecast_dates);
UPDATE future_forecast_dates SET id = (@n := @n + 1) WHERE id = 0;
INSERT INTO fix069_report VALUES (3, 'future_forecast_dates: numbered', ROW_COUNT());

-- 2. ERCOT load: number first, so that the copies can be told apart.
SET @n = (SELECT COALESCE(MAX(id), 0) FROM ercot_load_history);
UPDATE ercot_load_history SET id = (@n := @n + 1) WHERE id = 0
 ORDER BY oper_date, hour_ending;
INSERT INTO fix069_report VALUES (4, 'ercot_load_history: numbered', ROW_COUNT());

CREATE TEMPORARY TABLE fix069_hours (INDEX (oper_date, hour_ending)) AS
  SELECT MIN(id) AS keep_id, oper_date, hour_ending, dst_flag, coast, east, far_west,
         north, north_central, south_central, southern, west, ercot_total
    FROM ercot_load_history
   GROUP BY oper_date, hour_ending, dst_flag, coast, east, far_west,
            north, north_central, south_central, southern, west, ercot_total
  HAVING COUNT(*) > 1;
DELETE t FROM ercot_load_history t
  JOIN fix069_hours h
    ON h.oper_date = t.oper_date AND h.hour_ending = t.hour_ending
   AND h.dst_flag <=> t.dst_flag AND h.coast <=> t.coast AND h.east <=> t.east
   AND h.far_west <=> t.far_west AND h.north <=> t.north
   AND h.north_central <=> t.north_central AND h.south_central <=> t.south_central
   AND h.southern <=> t.southern AND h.west <=> t.west
   AND h.ercot_total <=> t.ercot_total
 WHERE t.id <> h.keep_id;
INSERT INTO fix069_report VALUES (5, 'ercot_load_history: exact copies removed', ROW_COUNT());

-- 3. Confirmations. Their audit rows also point at sid 0, so they are pointed at
--    the new number of the same contract (the latest one, if it was saved twice).
SET @first_new = (SELECT COALESCE(MAX(sid), 0) FROM confirmation_log);
SET @n = @first_new;
UPDATE confirmation_log SET sid = (@n := @n + 1) WHERE sid = 0;
INSERT INTO fix069_report VALUES (6, 'confirmation_log: numbered', ROW_COUNT());

CREATE TEMPORARY TABLE fix069_contracts AS
  SELECT CONVERT(contract_no USING utf8mb4) COLLATE utf8mb4_general_ci AS contract_no,
         MAX(sid) AS sid
    FROM confirmation_log
   WHERE sid > @first_new AND contract_no IS NOT NULL AND contract_no <> ''
   GROUP BY 1;
UPDATE confirmation_audit_log a
  JOIN fix069_contracts c
    ON c.contract_no = CONVERT(a.contract_no USING utf8mb4) COLLATE utf8mb4_general_ci
   SET a.sid = c.sid
 WHERE a.sid = 0;
INSERT INTO fix069_report VALUES (7, 'confirmation_audit_log: linked to its confirmation', ROW_COUNT());

SET @n = (SELECT COALESCE(MAX(log_id), 0) FROM confirmation_audit_log);
UPDATE confirmation_audit_log SET log_id = (@n := @n + 1) WHERE log_id = 0 ORDER BY action_at;
INSERT INTO fix069_report VALUES (8, 'confirmation_audit_log: numbered', ROW_COUNT());

-- 4. The rest.
SET @n = (SELECT COALESCE(MAX(sid), 0) FROM user_log);
UPDATE user_log SET sid = (@n := @n + 1) WHERE sid = 0;
INSERT INTO fix069_report VALUES (9, 'user_log: numbered', ROW_COUNT());

SET @n = (SELECT COALESCE(MAX(sid), 0) FROM enrollment_log);
UPDATE enrollment_log SET sid = (@n := @n + 1) WHERE sid = 0;
INSERT INTO fix069_report VALUES (10, 'enrollment_log: numbered', ROW_COUNT());

SET @n = (SELECT COALESCE(MAX(id), 0) FROM hedge_book);
UPDATE hedge_book SET id = (@n := @n + 1) WHERE id = 0;
INSERT INTO fix069_report VALUES (11, 'hedge_book: numbered', ROW_COUNT());

COMMIT;

SELECT * FROM fix069_report ORDER BY step;

DROP TEMPORARY TABLE fix069_newest;
DROP TEMPORARY TABLE fix069_hours;
DROP TEMPORARY TABLE fix069_contracts;
DROP TEMPORARY TABLE fix069_report;
SET SESSION sql_mode = @old_sql_mode;
