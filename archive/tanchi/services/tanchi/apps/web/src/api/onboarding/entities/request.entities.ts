export type SignUpDto = Readonly<{
  licenseToken: string;
  phoneVerificationToken: string;
  contactName: string;
  password: string;
  mailboxLocalPart: string;
  company: Readonly<{
    name: string;
    unifiedSocialCreditCode: string;
    legalRepresentative: string;
    registeredAddress: string;
    businessScope: string;
  }>;
}>;

export type RequestPhoneVerificationDto = Readonly<{
  licenseToken: string;
  phone: string;
}>;

export type VerifyPhoneDto = Readonly<{
  challengeId: string;
  code: string;
}>;

export type IcpDraft = Readonly<{
  name: string;
  archetype: string;
  description: string;
  perceivedValue: string;
  angle: string;
  goldenRule: string;
}>;

export type CompleteOnboardingDto = Readonly<{
  companyName: string;
  website: string;
  productPageUrl: string;
  salesDeckUrl: string;
  companyProfile: string;
  icps: ReadonlyArray<IcpDraft>;
}>;

export type GenerateProfileDto = Readonly<{
  companyName: string;
  website: string;
  productPageUrl: string;
  salesDeckUrl: string;
}>;

export type SaveOnboardingProgressDto = Readonly<{
  step: number;
  draft: CompleteOnboardingDto;
}>;
