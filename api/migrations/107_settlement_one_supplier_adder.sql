-- 107: shadow settlement: one supplier adder for every zone, in place of one per zone.
--
--   Supplier adder   $/MWh on top of the real-time price and shared charges, for excess and
--                    deficiency in all four zones. It comes from the signed supply contract, so it
--                    is not entered here: an admin enters it on the Formulas screen with its start
--                    date, and a new contract gets its own dated row.
--
-- An amount is changed only where it is still the formula of 102, so an admin's own is kept.
-- Needs 102. Rows only; no table is altered.

UPDATE settlement_formulas SET formula = '{Excess volume Houston}*({Price LZ Houston}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Excess amount Houston'
   AND formula = '{Excess volume Houston}*({Price LZ Houston}+{Shared charges}+{Excess adder Houston})';

UPDATE settlement_formulas SET formula = '{Excess volume North}*({Price LZ North}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Excess amount North'
   AND formula = '{Excess volume North}*({Price LZ North}+{Shared charges}+{Excess adder North})';

UPDATE settlement_formulas SET formula = '{Excess volume South}*({Price LZ South}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Excess amount South'
   AND formula = '{Excess volume South}*({Price LZ South}+{Shared charges}+{Excess adder South})';

UPDATE settlement_formulas SET formula = '{Excess volume West}*({Price LZ West}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Excess amount West'
   AND formula = '{Excess volume West}*({Price LZ West}+{Shared charges}+{Excess adder West})';

UPDATE settlement_formulas SET formula = '{Deficiency volume Houston}*({Price LZ Houston}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Deficiency amount Houston'
   AND formula = '{Deficiency volume Houston}*({Price LZ Houston}+{Shared charges}+{Deficiency adder Houston})';

UPDATE settlement_formulas SET formula = '{Deficiency volume North}*({Price LZ North}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Deficiency amount North'
   AND formula = '{Deficiency volume North}*({Price LZ North}+{Shared charges}+{Deficiency adder North})';

UPDATE settlement_formulas SET formula = '{Deficiency volume South}*({Price LZ South}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Deficiency amount South'
   AND formula = '{Deficiency volume South}*({Price LZ South}+{Shared charges}+{Deficiency adder South})';

UPDATE settlement_formulas SET formula = '{Deficiency volume West}*({Price LZ West}+{Shared charges}+{Supplier adder})'
 WHERE name = 'Deficiency amount West'
   AND formula = '{Deficiency volume West}*({Price LZ West}+{Shared charges}+{Deficiency adder West})';
