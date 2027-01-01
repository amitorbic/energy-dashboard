-- 106: the sleeve fee of a deal, in $/MWh (a supplier's sheet may call it the block fee).
--
-- NULL = not entered, 0 = the deal has none. It is kept apart from the price, so prices, MTM and position do not
-- change; the settlement invoice works out the dollars as fee x MWh. Existing deals start with none entered.
-- Needs 104.

ALTER TABLE hedge_book ADD COLUMN sleeve_fee DECIMAL(10,4) NULL;
ALTER TABLE dam_purchases ADD COLUMN sleeve_fee DECIMAL(10,4) NULL;
ALTER TABLE deal_load_lines ADD COLUMN sleeve_fee DECIMAL(10,4) NULL;
