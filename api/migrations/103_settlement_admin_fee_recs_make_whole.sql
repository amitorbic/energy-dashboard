-- 103: shadow settlement: three more shared charges, and Shared charges with them added.
--
--   Day-ahead make-whole   ERCOT's hourly market total, from the day-ahead (DAM) files, shared over
--                          ERCOT load like the other shared charges
--   ERCOT admin fee        ERCOT's published fee, one row per approved rate
--   RECs                   the REP's own rate. It starts at 0 because it is not an ERCOT figure;
--                          an admin enters it on the Formulas screen
-- All of them are rows an admin can change on the Formulas screen, like any other formula.
--
-- Shared charges is changed only where it is still the formula of 101, so an admin's own is kept.
-- Needs 101. Rows only; no table is altered.

INSERT INTO settlement_formulas (sort_order, name, description, unit, month_total, effective_from, effective_to, formula) VALUES
 (50, 'Day-ahead make-whole', 'Market total from the day-ahead files, shared over ERCOT load', '$/MWh', 'average', '2000-01-01', NULL, '-[DAMWAMTTOT]/[HRTAMLTOT]'),
 (51, 'ERCOT admin fee', 'ERCOT system administration fee', '$/MWh', 'average', '2016-01-01', '2023-12-31', '0.555'),
 (51, 'ERCOT admin fee', 'ERCOT system administration fee', '$/MWh', 'average', '2024-01-01', '2025-12-31', '0.63'),
 (51, 'ERCOT admin fee', 'ERCOT system administration fee', '$/MWh', 'average', '2026-01-01', NULL, '0.61'),
 (52, 'RECs', 'Renewable energy credits. Starts at 0: enter your own rate', '$/MWh', 'average', '2000-01-01', NULL, '0');

UPDATE settlement_formulas
   SET description = 'The shared charges above, together, with the admin fee and RECs',
       formula = '{Non-Spin}+{Regulation Down}+{Regulation Up}+{Responsive Reserve}+{Revenue neutrality}+{Black start}+{Base point deviation}+{Reliability deployment imbalance}+{Ancillary imbalance}+{Emergency energy}+{Day-ahead make-whole}+{ERCOT admin fee}+{RECs}'
 WHERE name = 'Shared charges'
   AND formula = '{Non-Spin}+{Regulation Down}+{Regulation Up}+{Responsive Reserve}+{Revenue neutrality}+{Black start}+{Base point deviation}+{Reliability deployment imbalance}+{Ancillary imbalance}+{Emergency energy}';
