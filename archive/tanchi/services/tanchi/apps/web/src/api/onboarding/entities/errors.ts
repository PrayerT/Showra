export enum SignUpErrors {
  invalidPassword = 'invalidPassword',
  invalidContactName = 'invalidContactName',
  invalidCompany = 'invalidCompany',
  invalidCreditCode = 'invalidCreditCode',
  invalidMailbox = 'invalidMailbox',
  invalidRegistrationProof = 'invalidRegistrationProof',
  mailboxTaken = 'mailboxTaken',
  signUpFailed = 'signUpFailed',
  organizationCreationFailed = 'organizationCreationFailed',
  signupDisabled = 'signupDisabled',
}

export enum BusinessRegistrationErrors {
  invalidImage = 'invalidImage',
  ocrUnavailable = 'ocrUnavailable',
  recognitionFailed = 'recognitionFailed',
  invalidPhone = 'invalidPhone',
  invalidLicenseToken = 'invalidLicenseToken',
  smsUnavailable = 'smsUnavailable',
  resendTooSoon = 'resendTooSoon',
  sendFailed = 'sendFailed',
  invalidCode = 'invalidCode',
  tooManyAttempts = 'tooManyAttempts',
  signupDisabled = 'signupDisabled',
}

export enum CompleteOnboardingErrors {
  noActiveOrganization = 'noActiveOrganization',
  invalidCompanyName = 'invalidCompanyName',
  invalidWebsite = 'invalidWebsite',
  invalidResource = 'invalidResource',
  invalidIcp = 'invalidIcp',
  tooManyIcps = 'tooManyIcps',
  onboardingFailed = 'onboardingFailed',
}

export enum OnboardingProgressErrors {
  stateFetchFailed = 'stateFetchFailed',
  saveFailed = 'saveFailed',
}
