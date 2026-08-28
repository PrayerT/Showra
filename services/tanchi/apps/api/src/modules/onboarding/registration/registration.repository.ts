import type { BusinessLicenseFields } from "@shared/business-license-ocr";
import type {
  FinalizeRegistrationInput,
  LicenseChallenge,
  PhoneChallenge,
  RegistrationProof,
  RegistryStatus,
} from "./registration.entities.ts";
import type { RegistrationPostgres } from "./registration.postgres.ts";

export class RegistrationRepository {
  constructor(private readonly postgres: RegistrationPostgres) {}

  createLicenseChallenge(input: Readonly<{
    id: string;
    tokenDigest: string;
    documentSha256: string;
    ocrProvider: string;
    ocrModel: string;
    fields: BusinessLicenseFields;
    registryStatus: RegistryStatus;
    registrySnapshot: Readonly<Record<string, unknown>> | null;
    expiresAt: Date;
  }>): Promise<void> {
    return this.postgres.createLicenseChallenge(input);
  }

  getLicenseByTokenDigest(tokenDigest: string): Promise<LicenseChallenge | null> {
    return this.postgres.getLicenseByTokenDigest(tokenDigest);
  }

  getRecentPhoneChallenge(phone: string): Promise<PhoneChallenge | null> {
    return this.postgres.getRecentPhoneChallenge(phone);
  }

  getPhoneChallengeById(id: string): Promise<PhoneChallenge | null> {
    return this.postgres.getPhoneChallengeById(id);
  }

  createPhoneChallenge(input: Readonly<{
    id: string;
    licenseChallengeId: string;
    phone: string;
    codeDigest: string;
    expiresAt: Date;
  }>): Promise<void> {
    return this.postgres.createPhoneChallenge(input);
  }

  verifyPhoneChallenge(input: Readonly<{
    id: string;
    suppliedCodeDigest: string;
    verificationTokenDigest: string;
    tokenExpiresAt: Date;
  }>): Promise<Readonly<{ matched: boolean; attempts: number }> | null> {
    return this.postgres.verifyPhoneChallenge(input);
  }

  getRegistrationProof(
    licenseTokenDigest: string,
    phoneVerificationTokenDigest: string
  ): Promise<RegistrationProof | null> {
    return this.postgres.getRegistrationProof(
      licenseTokenDigest,
      phoneVerificationTokenDigest
    );
  }

  finalizeRegistration(input: FinalizeRegistrationInput): Promise<boolean> {
    return this.postgres.finalizeRegistration(input);
  }
}
