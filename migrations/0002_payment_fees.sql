-- Record the gateway fee on every payment. Existing payments are backfilled with the formula
-- in src/payflow/fees.py (2% + 300).
ALTER TABLE payments ADD COLUMN fee_paise bigint NOT NULL DEFAULT 0;
UPDATE payments SET fee_paise = amount_paise * 2 / 100 + 300;
