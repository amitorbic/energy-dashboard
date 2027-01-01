-- 108: shadow settlement: the supplier adder of 107 takes its contract name, Fixed AS adder.
--
-- Renames the row, where a REP has entered one, and every formula that uses it. The amount and
-- its dates stay as they are: they come from the signed supply contract.
-- Needs 107. Rows only; no table is altered.

UPDATE settlement_formulas SET name = 'Fixed AS adder' WHERE name = 'Supplier adder';

UPDATE settlement_formulas SET formula = REPLACE(formula, '{Supplier adder}', '{Fixed AS adder}')
 WHERE formula LIKE '%{Supplier adder}%';
