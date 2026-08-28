import type { BusinessLicenseFields } from "@shared/business-license-ocr";

export type RegistryStatus = "MATCHED" | "UNAVAILABLE" | "REVIEW_REQUIRED";
export type EnterpriseVerificationStatus =
  | "OCR_EXTRACTED"
  | "REGISTRY_MATCHED"
  | "REVIEW_REQUIRED";

export type LicenseChallenge = Readonly<{
  id: string;
  document_sha256: string;
  ocr_provider: string;
  ocr_model: string;
  extracted_fields: BusinessLicenseFields;
  registry_status: RegistryStatus;
  registry_snapshot: Readonly<Record<string, unknown>> | null;
}>;

export type PhoneChallenge = Readonly<{
  id: string;
  license_challenge_id: string;
  phone: string;
  code_digest: string;
  attempts: number;
  created_at: Date;
}>;

export type RegistrationProof = Readonly<{
  licenseChallenge: LicenseChallenge;
  phoneChallengeId: string;
  phone: string;
  phoneVerifiedAt: Date;
}>;

export type FinalizeRegistrationInput = Readonly<{
  proof: RegistrationProof;
  licenseTokenDigest: string;
  phoneVerificationTokenDigest: string;
  organizationId: string;
  userId: string;
  loginEmail: string;
  companyName: string;
  unifiedSocialCreditCode: string;
  legalRepresentative: string;
  registeredAddress: string;
  businessScope: string;
  enterpriseVerificationStatus: EnterpriseVerificationStatus;
}>;
