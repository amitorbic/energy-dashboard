-- 082: utility (TDSP) outage phone numbers, printed on the bill
-- ("For Outages / Emergencies Call: <utility> <phone>").
--
-- Keyed by the TDSP DUNS the 867 carries (edi_867_usage.tdsp_duns). The bill
-- leaves the phone off when the utility has no row here.
-- Numbers checked on each utility's own outage page, 2026-12-22.
-- Additive.

CREATE TABLE IF NOT EXISTS tdsp_contacts (
  tdsp_duns     VARCHAR(20)  NOT NULL PRIMARY KEY,
  bill_name     VARCHAR(100) NOT NULL,
  outage_phone  VARCHAR(30)  NULL,
  updated_at    TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO tdsp_contacts (tdsp_duns, bill_name, outage_phone) VALUES
  ('957877905',     'CenterPoint',       '1-800-332-7143'),
  ('1039940674000', 'Oncor',             '1-888-313-4747'),
  ('007924772',     'AEP Texas Central', '1-866-223-8508'),
  ('007923311',     'AEP Texas North',   '1-866-223-8508'),
  ('007929441',     'TNMP',              '1-888-866-7456');
