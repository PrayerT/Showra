import { z } from 'zod';

export const signUpSchema = z.object({
  fullName: z
    .string()
    .trim()
    .refine((value) => value.split(/\s+/).filter(Boolean).length >= 2, {
      error: '请输入姓名。',
    }),
  company: z.string().trim().min(1, '公司名称为必填。'),
  email: z.email('邮箱无效。'),
  password: z
    .string()
    .min(12, 'At least 12 characters.')
    .regex(/[A-Z]/, '请包含大写字母。')
    .regex(/[0-9]/, '请输入数字。'),
});

export type SignUpValues = z.infer<typeof signUpSchema>;

export const splitFullName = (
  fullName: string,
): Readonly<{ firstName: string; lastName: string }> => {
  const parts = fullName.trim().split(/\s+/).filter(Boolean);
  const [firstName, ...rest] = parts;
  return { firstName: firstName ?? '', lastName: rest.join(' ') };
};
