import { z } from 'zod';

export const businessSignUpSchema = z.object({
  companyName: z.string().trim().min(1, '请确认企业名称。').max(200),
  unifiedSocialCreditCode: z
    .string()
    .trim()
    .toUpperCase()
    .regex(/^[0-9A-HJ-NPQRTUWXY]{18}$/, '请输入 18 位统一社会信用代码。'),
  legalRepresentative: z.string().trim().max(100),
  registeredAddress: z.string().trim().max(500),
  businessScope: z.string().trim().max(4_000),
  phone: z.string().regex(/^1[3-9]\d{9}$/, '请输入有效的中国大陆手机号。'),
  code: z.string().regex(/^\d{6}$/, '请输入 6 位验证码。'),
  contactName: z.string().trim().min(1, '请输入联系人姓名。').max(100),
  mailboxLocalPart: z
    .string()
    .trim()
    .toLowerCase()
    .regex(/^[a-z0-9][a-z0-9-]{2,39}$/, '只能使用小写字母、数字和连字符。'),
  password: z
    .string()
    .min(12, '密码至少需要 12 位。')
    .regex(/[A-Z]/, '请包含大写字母。')
    .regex(/[0-9]/, '请包含数字。'),
});

export type BusinessSignUpValues = z.infer<typeof businessSignUpSchema>;
