CREATE TABLE IF NOT EXISTS registration_license_challenge (
  id UUID PRIMARY KEY,
  token_digest TEXT NOT NULL UNIQUE,
  document_sha256 TEXT NOT NULL,
  ocr_provider TEXT NOT NULL,
  ocr_model TEXT NOT NULL,
  extracted_fields JSONB NOT NULL,
  registry_status TEXT NOT NULL
    CHECK (registry_status IN ('MATCHED', 'UNAVAILABLE', 'REVIEW_REQUIRED')),
  registry_snapshot JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  consumed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS registration_license_challenge_expiry_idx
  ON registration_license_challenge (expires_at)
  WHERE consumed_at IS NULL;

CREATE TABLE IF NOT EXISTS registration_phone_challenge (
  id UUID PRIMARY KEY,
  license_challenge_id UUID NOT NULL
    REFERENCES registration_license_challenge(id) ON DELETE CASCADE,
  phone TEXT NOT NULL,
  code_digest TEXT NOT NULL,
  attempts INT NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  expires_at TIMESTAMPTZ NOT NULL,
  verified_at TIMESTAMPTZ,
  verification_token_digest TEXT UNIQUE,
  token_expires_at TIMESTAMPTZ,
  consumed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS registration_phone_challenge_phone_idx
  ON registration_phone_challenge (phone, created_at DESC);

CREATE TABLE IF NOT EXISTS organization_registration_identity (
  organization_id UUID PRIMARY KEY REFERENCES organization(id) ON DELETE CASCADE,
  user_id UUID NOT NULL UNIQUE REFERENCES "user"(id) ON DELETE CASCADE,
  phone TEXT NOT NULL UNIQUE,
  phone_verified_at TIMESTAMPTZ NOT NULL,
  login_email TEXT NOT NULL UNIQUE,
  reserved_sender_email TEXT NOT NULL UNIQUE,
  sender_status TEXT NOT NULL DEFAULT 'RESERVED'
    CHECK (sender_status IN ('RESERVED', 'ACTIVE', 'PAUSED', 'REVOKED')),
  enterprise_verification_status TEXT NOT NULL
    CHECK (enterprise_verification_status IN (
      'OCR_EXTRACTED', 'REGISTRY_MATCHED', 'REVIEW_REQUIRED', 'AUTHORIZED'
    )),
  authorization_status TEXT NOT NULL DEFAULT 'PENDING'
    CHECK (authorization_status IN ('PENDING', 'AUTHORIZED', 'REJECTED')),
  company_name TEXT NOT NULL,
  unified_social_credit_code TEXT NOT NULL,
  legal_representative TEXT,
  registered_address TEXT,
  business_scope TEXT,
  document_sha256 TEXT NOT NULL,
  evidence JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS organization_registration_identity_uscc_idx
  ON organization_registration_identity (unified_social_credit_code);
