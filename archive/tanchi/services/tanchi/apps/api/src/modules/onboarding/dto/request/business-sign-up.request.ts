import { z } from "zod";
import { BusinessSignUpErrors } from "../../onboarding.errors.ts";
import {
  MAX_COMPANY_LENGTH,
  MAX_PASSWORD_LENGTH,
  MIN_PASSWORD_LENGTH,
} from "../../onboarding.constants.ts";

const proofToken = z
  .string({ error: BusinessSignUpErrors.invalidRegistrationProof })
  .min(32, { message: BusinessSignUpErrors.invalidRegistrationProof })
  .max(256, { message: BusinessSignUpErrors.invalidRegistrationProof });

export const BusinessSignUpDto = z.object({
  licenseToken: proofToken,
  phoneVerificationToken: proofToken,
  contactName: z
    .string({ error: BusinessSignUpErrors.invalidContactName })
    .trim()
    .min(1, { message: BusinessSignUpErrors.invalidContactName })
    .max(100, { message: BusinessSignUpErrors.invalidContactName }),
  password: z
    .string({ error: BusinessSignUpErrors.invalidPassword })
    .min(MIN_PASSWORD_LENGTH, { message: BusinessSignUpErrors.invalidPassword })
    .max(MAX_PASSWORD_LENGTH, { message: BusinessSignUpErrors.invalidPassword })
    .regex(/[A-Z]/, { message: BusinessSignUpErrors.invalidPassword })
    .regex(/[0-9]/, { message: BusinessSignUpErrors.invalidPassword }),
  mailboxLocalPart: z
    .string({ error: BusinessSignUpErrors.invalidMailbox })
    .trim()
    .toLowerCase()
    .regex(/^[a-z0-9][a-z0-9-]{2,39}$/, {
      message: BusinessSignUpErrors.invalidMailbox,
    }),
  company: z.object({
    name: z
      .string({ error: BusinessSignUpErrors.invalidCompany })
      .trim()
      .min(1, { message: BusinessSignUpErrors.invalidCompany })
      .max(MAX_COMPANY_LENGTH, { message: BusinessSignUpErrors.invalidCompany }),
    unifiedSocialCreditCode: z
      .string({ error: BusinessSignUpErrors.invalidCreditCode })
      .trim()
      .toUpperCase()
      .regex(/^[0-9A-HJ-NPQRTUWXY]{18}$/, {
        message: BusinessSignUpErrors.invalidCreditCode,
      }),
    legalRepresentative: z.string().trim().max(100).default(""),
    registeredAddress: z.string().trim().max(500).default(""),
    businessScope: z.string().trim().max(4_000).default(""),
  }),
});

export type BusinessSignUpDto = z.infer<typeof BusinessSignUpDto>;
