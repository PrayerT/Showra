export enum SignUpErrors {
  invalidEmail = "invalidEmail",
  invalidPassword = "invalidPassword",
  invalidFirstName = "invalidFirstName",
  invalidLastName = "invalidLastName",
  invalidCompany = "invalidCompany",
  emailAlreadyExists = "emailAlreadyExists",
  signUpFailed = "signUpFailed",
  organizationCreationFailed = "organizationCreationFailed",
  signupDisabled = "signupDisabled",
}

export enum LicenseRecognitionErrors {
  invalidImage = "invalidImage",
  ocrUnavailable = "ocrUnavailable",
  recognitionFailed = "recognitionFailed",
  signupDisabled = "signupDisabled",
}

export enum PhoneVerificationErrors {
  invalidPhone = "invalidPhone",
  invalidLicenseToken = "invalidLicenseToken",
  smsUnavailable = "smsUnavailable",
  resendTooSoon = "resendTooSoon",
  sendFailed = "sendFailed",
  invalidCode = "invalidCode",
  tooManyAttempts = "tooManyAttempts",
  signupDisabled = "signupDisabled",
}

export enum BusinessSignUpErrors {
  invalidRegistrationProof = "invalidRegistrationProof",
  invalidPassword = "invalidPassword",
  invalidContactName = "invalidContactName",
  invalidCompany = "invalidCompany",
  invalidCreditCode = "invalidCreditCode",
  invalidMailbox = "invalidMailbox",
  mailboxTaken = "mailboxTaken",
  signupDisabled = "signupDisabled",
  signUpFailed = "signUpFailed",
  organizationCreationFailed = "organizationCreationFailed",
}

export enum OnboardingStateErrors {
  noActiveOrganization = "noActiveOrganization",
}

export enum SaveOnboardingProgressErrors {
  noActiveOrganization = "noActiveOrganization",
  invalidDraft = "invalidDraft",
}

export enum CompleteOnboardingErrors {
  noActiveOrganization = "noActiveOrganization",
  invalidCompanyName = "invalidCompanyName",
  invalidWebsite = "invalidWebsite",
  invalidResource = "invalidResource",
  invalidIcp = "invalidIcp",
  tooManyIcps = "tooManyIcps",
  onboardingFailed = "onboardingFailed",
}

export enum GenerateProfileErrors {
  invalidWebsite = "invalidWebsite",
  generationFailed = "generationFailed",
}
