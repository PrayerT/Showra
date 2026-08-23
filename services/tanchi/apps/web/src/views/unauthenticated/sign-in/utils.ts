import { z } from 'zod';

export const signInSchema = z.object({
  email: z.email('邮箱无效。'),
  password: z.string().min(1, '密码必填。'),
});

export type SignInValues = z.infer<typeof signInSchema>;
