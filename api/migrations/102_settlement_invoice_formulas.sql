-- 102: shadow settlement: starting formulas for the supplier's resettlement invoice.
--
-- Volumes are load against the deals in Hedging and DAM; {Supply LZ Houston}, {Supply HB Houston} ...
-- are given by the app and are not formulas. The supplier's own terms are NOT here. Each REP adds
-- them on the Formulas screen, by these names, with their dates:
--     Excess adder <zone>       $/MWh on top of price and shared charges when we sell back
--     Deficiency adder <zone>   $/MWh on top of price and shared charges when we buy more
--     Credit fee rate           $/MWh of excess
--     Sleeve fees, Previous payments, LZ/HUB differential   optional: the month's $ (month figure: average)
--
-- Needs 101. Rows only; no table is altered.

INSERT INTO settlement_formulas (sort_order, name, description, unit, month_total, formula) VALUES
 (70, 'Excess volume Houston', 'Load above our deals in the zone and its hub', 'MWh', 'sum', 'MAX({Load Houston}-{Supply LZ Houston}-{Supply HB Houston}, 0)'),
 (71, 'Excess volume North', 'Load above our deals in the zone and its hub', 'MWh', 'sum', 'MAX({Load North}-{Supply LZ North}-{Supply HB North}, 0)'),
 (72, 'Excess volume South', 'Load above our deals in the zone and its hub', 'MWh', 'sum', 'MAX({Load South}-{Supply LZ South}-{Supply HB South}, 0)'),
 (73, 'Excess volume West', 'Load above our deals in the zone and its hub', 'MWh', 'sum', 'MAX({Load West}-{Supply LZ West}-{Supply HB West}, 0)'),
 (74, 'Deficiency volume Houston', 'Load below our deals in the zone and its hub (minus)', 'MWh', 'sum', 'MIN({Load Houston}-{Supply LZ Houston}-{Supply HB Houston}, 0)'),
 (75, 'Deficiency volume North', 'Load below our deals in the zone and its hub (minus)', 'MWh', 'sum', 'MIN({Load North}-{Supply LZ North}-{Supply HB North}, 0)'),
 (76, 'Deficiency volume South', 'Load below our deals in the zone and its hub (minus)', 'MWh', 'sum', 'MIN({Load South}-{Supply LZ South}-{Supply HB South}, 0)'),
 (77, 'Deficiency volume West', 'Load below our deals in the zone and its hub (minus)', 'MWh', 'sum', 'MIN({Load West}-{Supply LZ West}-{Supply HB West}, 0)'),
 (80, 'Excess amount Houston', 'Excess at real-time price, shared charges and the supplier adder', '$', 'sum', '{Excess volume Houston}*({Price LZ Houston}+{Shared charges}+{Excess adder Houston})'),
 (81, 'Excess amount North', 'Excess at real-time price, shared charges and the supplier adder', '$', 'sum', '{Excess volume North}*({Price LZ North}+{Shared charges}+{Excess adder North})'),
 (82, 'Excess amount South', 'Excess at real-time price, shared charges and the supplier adder', '$', 'sum', '{Excess volume South}*({Price LZ South}+{Shared charges}+{Excess adder South})'),
 (83, 'Excess amount West', 'Excess at real-time price, shared charges and the supplier adder', '$', 'sum', '{Excess volume West}*({Price LZ West}+{Shared charges}+{Excess adder West})'),
 (84, 'Deficiency amount Houston', 'Deficiency at real-time price, shared charges and the supplier adder', '$', 'sum', '{Deficiency volume Houston}*({Price LZ Houston}+{Shared charges}+{Deficiency adder Houston})'),
 (85, 'Deficiency amount North', 'Deficiency at real-time price, shared charges and the supplier adder', '$', 'sum', '{Deficiency volume North}*({Price LZ North}+{Shared charges}+{Deficiency adder North})'),
 (86, 'Deficiency amount South', 'Deficiency at real-time price, shared charges and the supplier adder', '$', 'sum', '{Deficiency volume South}*({Price LZ South}+{Shared charges}+{Deficiency adder South})'),
 (87, 'Deficiency amount West', 'Deficiency at real-time price, shared charges and the supplier adder', '$', 'sum', '{Deficiency volume West}*({Price LZ West}+{Shared charges}+{Deficiency adder West})'),
 (90, 'Ancillary amount Houston', 'Shared charges on our deals', '$', 'sum', '({Supply LZ Houston}+{Supply HB Houston})*{Shared charges}'),
 (91, 'Ancillary amount North', 'Shared charges on our deals', '$', 'sum', '({Supply LZ North}+{Supply HB North})*{Shared charges}'),
 (92, 'Ancillary amount South', 'Shared charges on our deals', '$', 'sum', '({Supply LZ South}+{Supply HB South})*{Shared charges}'),
 (93, 'Ancillary amount West', 'Shared charges on our deals', '$', 'sum', '({Supply LZ West}+{Supply HB West})*{Shared charges}'),
 (95, 'Credit fee', 'Excess of the four zones x the credit fee rate', '$', 'sum', '({Excess volume Houston}+{Excess volume North}+{Excess volume South}+{Excess volume West})*{Credit fee rate}');
