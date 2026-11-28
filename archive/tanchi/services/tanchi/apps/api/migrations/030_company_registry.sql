ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS credit_code TEXT;

ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS business_scope TEXT;

ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS registered_address TEXT;

ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS business_status TEXT;

ALTER TABLE companies
  ADD COLUMN IF NOT EXISTS industry TEXT;

CREATE INDEX IF NOT EXISTS companies_credit_code_org_idx
  ON companies (organization_id, credit_code)
  WHERE credit_code IS NOT NULL;
