import type { BusinessLicenseFields } from "@shared/business-license-ocr";
import type { RegistryStatus } from "../../registration/registration.entities.ts";

export type RecognizedBusinessLicenseDto = Readonly<{
  licenseToken: string;
  fields: BusinessLicenseFields;
  registryStatus: RegistryStatus;
  outreachEmailDomain: string;
  expiresAt: string;
}>;

export type PhoneChallengeDto = Readonly<{
  challengeId: string;
  expiresAt: string;
}>;

export type VerifiedPhoneDto = Readonly<{
  phoneVerificationToken: string;
  expiresAt: string;
}>;
