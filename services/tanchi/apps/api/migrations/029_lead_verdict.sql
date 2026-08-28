ALTER TABLE leads
  ADD COLUMN IF NOT EXISTS verdict TEXT;

ALTER TABLE leads
  ADD COLUMN IF NOT EXISTS block_reason TEXT;

ALTER TABLE leads DROP CONSTRAINT IF EXISTS leads_verdict_check;

ALTER TABLE leads
  ADD CONSTRAINT leads_verdict_check
  CHECK (verdict IN ('contact', 'skip'));
