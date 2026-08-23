import { z } from 'zod';

export const resetPasswordSchema = z
  .object({
    newPassword: z
      .string()
      .min(12, 'At least 12 characters.')
      .regex(/[A-Z]/, '请包含大写字母。')
      .regex(/[0-9]/, '请输入数字。'),
    confirmPassword: z.string(),
  })
  .refine((values) => values.newPassword === values.confirmPassword, {
    error: '两次密码不一致。',
    path: ['confirmPassword'],
  });

export type ResetPasswordValues = z.infer<typeof resetPasswordSchema>;
