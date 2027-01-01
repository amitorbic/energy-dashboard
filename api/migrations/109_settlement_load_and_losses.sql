-- 109: shadow settlement: net metered load and losses as named figures.
--
--   Net metered load      the load before losses, under the name people ask for it by
--   Distribution losses   what ERCOT adds to the metered load first
--   Transmission losses   what it adds next
--   UFE                   unaccounted-for energy, added last; it can be minus
--   Total losses          the three together: Load total less Net metered load
--
-- New figures only: no existing formula or amount changes. An admin can change them on the
-- Formulas screen. Needs 101. Rows only; no table is altered.

INSERT INTO settlement_formulas (sort_order, name, description, unit, month_total, formula) VALUES
 (16, 'Net metered load', 'Our load at the meter, before losses and UFE, every zone', 'MWh', 'sum', '{Load before losses}'),
 (17, 'Distribution losses', 'Distribution losses ERCOT adds to our metered load', 'MWh', 'sum', '[LSEGDL_*]-[LSEGUNADJ_*]'),
 (18, 'Transmission losses', 'Transmission losses ERCOT adds after distribution losses', 'MWh', 'sum', '[LSEGTL_*]-[LSEGDL_*]'),
 (18, 'UFE', 'Our share of unaccounted-for energy; can be minus', 'MWh', 'sum', '[LSEGUFE_*]-[LSEGTL_*]'),
 (19, 'Total losses', 'Distribution losses, transmission losses and UFE together', 'MWh', 'sum', '{Load total}-{Net metered load}');
