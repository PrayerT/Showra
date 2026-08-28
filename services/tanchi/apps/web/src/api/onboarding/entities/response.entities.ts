import { type CompleteOnboardingDto } from './request.entities';

export type SignedUpUserDto = Readonly<{
  id: string;
  email: string;
  firstName: string;
  lastName: string;
  name: string;
}>;

export type SignedUpOrganizationDto = Readonly<{
  id: string;
  name: string;
  slug: string;
}>;

export type SignedUpDto = Readonly<{
  user: SignedUpUserDto;
  organization: SignedUpOrganizationDto;
}>;

export type RegistryStatus = 'MATCHED' | 'UNAVAILABLE' | 'REVIEW_REQUIRED';

export type RecognizedBusinessLicenseDto = Readonly<{
  licenseToken: string;
  fields: Readonly<{
    companyName: string;
    unifiedSocialCreditCode: string;
    legalRepresentative: string;
    registeredAddress: string;
    businessScope: string;
    suggestedMailboxLocalPart: string;
    confidence: number;
  }>;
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

export type OnboardingStatus = 'in_progress' | 'completed';

export type OnboardingStateDto = Readonly<{
  status: OnboardingStatus;
  step: number;
  draft: CompleteOnboardingDto;
}>;
