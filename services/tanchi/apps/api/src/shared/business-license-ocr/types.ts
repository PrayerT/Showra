export type BusinessLicenseFields = Readonly<{
  companyName: string;
  unifiedSocialCreditCode: string;
  legalRepresentative: string;
  registeredAddress: string;
  businessScope: string;
  suggestedMailboxLocalPart: string;
  confidence: number;
}>;

export type BusinessLicenseOcrResult = Readonly<{
  provider: "dashscope";
  model: string;
  fields: BusinessLicenseFields;
}>;

export interface BusinessLicenseOcr {
  recognize(image: Uint8Array, mimeType: string): Promise<BusinessLicenseOcrResult>;
}
