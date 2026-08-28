import { z } from "zod";
import { PhoneVerificationErrors } from "../../onboarding.errors.ts";

export const VerifyPhoneDto = z.object({
  challengeId: z.uuid({ error: PhoneVerificationErrors.invalidCode }),
  code: z
    .string({ error: PhoneVerificationErrors.invalidCode })
    .regex(/^\d{6}$/, { message: PhoneVerificationErrors.invalidCode }),
});

export type VerifyPhoneDto = z.infer<typeof VerifyPhoneDto>;
