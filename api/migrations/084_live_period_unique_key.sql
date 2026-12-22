-- 084: put back "one live row per ESI + service period", in a form that
-- leaves room for cancelled history.
--
-- 078 dropped uq_esi_period on edi_867_usage and billing_periods, because a
-- cancelled row and its replacement share the same ESI + dates. Since then
-- only the code stopped double rows, and new-tenant setup
-- (scripts/provision_tenant.py) refused a database without 070's key.
--
-- A partial ("unique only where ...") index works on neither MySQL 8 (live)
-- nor MariaDB 10.4 (local), so each table gets a stored column is_live: 1 for
-- a row in force, NULL otherwise. NULLs never collide in a unique key, so
-- cancelled history can repeat while two live rows cannot.
--   edi_867_usage:   live = unmatched, matched or no_contract
--                    (not cancelled, cancel or held)
--   billing_periods: live = any status except cancelled
--
-- provision_tenant.py accepts uq_esi_period_live in place of 070's
-- uq_esi_period for these two tables.
--
-- Needs 078 first; run 078 then 084 at the same database stop. Fails if two
-- live rows already share an ESI + period (find them with the SELECTs in
-- docs/DB_MIGRATIONS.md); nothing is changed then.

ALTER TABLE edi_867_usage
  ADD COLUMN is_live TINYINT GENERATED ALWAYS AS
    (IF(status IN ('unmatched', 'matched', 'no_contract'), 1, NULL)) STORED,
  ADD UNIQUE KEY uq_esi_period_live (esi_id, service_start, service_end, is_live);

ALTER TABLE billing_periods
  ADD COLUMN is_live TINYINT GENERATED ALWAYS AS
    (IF(status <> 'cancelled', 1, NULL)) STORED,
  ADD UNIQUE KEY uq_esi_period_live (esi_id, service_start, service_end, is_live);
