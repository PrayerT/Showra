import { z } from 'zod';

export const forgotPasswordSchema = z.object({
  email: z.email('邮箱无效。'),
});

export type ForgotPasswordValues = z.infer<typeof forgotPasswordSchema>;
