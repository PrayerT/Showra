import { z } from "zod";
import { PhoneVerificationErrors } from "../../onboarding.errors.ts";

export const RequestPhoneVerificationDto = z.object({
  licenseToken: z
    .string({ error: PhoneVerificationErrors.invalidLicenseToken })
    .min(32, { message: PhoneVerificationErrors.invalidLicenseToken })
    .max(256, { message: PhoneVerificationErrors.invalidLicenseToken }),
  phone: z
    .string({ error: PhoneVerificationErrors.invalidPhone })
    .regex(/^1[3-9]\d{9}$/, { message: PhoneVerificationErrors.invalidPhone }),
});

export type RequestPhoneVerificationDto = z.infer<
  typeof RequestPhoneVerificationDto
>;
