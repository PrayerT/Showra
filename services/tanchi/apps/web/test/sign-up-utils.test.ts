import { describe, expect, test } from 'bun:test';

import { businessSignUpSchema } from '../src/views/unauthenticated/sign-up/utils';

const validRegistration = {
  companyName: '宁波示例制造有限公司',
  unifiedSocialCreditCode: '91330211MA2G12345X',
  legalRepresentative: '张三',
  registeredAddress: '浙江省宁波市镇海区示例路 1 号',
  businessScope: '粉末冶金制品制造与销售',
  phone: '13800138000',
  code: '123456',
  contactName: '张三',
  mailboxLocalPart: 'ningbo-example',
  password: 'ShowraFactory2026',
};

describe('businessSignUpSchema', () => {
  test('accepts a confirmed Chinese business registration', () => {
    expect(businessSignUpSchema.safeParse(validRegistration).success).toBe(true);
  });

  test('rejects invalid enterprise, phone, mailbox, and password fields', () => {
    const result = businessSignUpSchema.safeParse({
      ...validRegistration,
      unifiedSocialCreditCode: '123',
      phone: '01012345678',
      mailboxLocalPart: 'Factory@Showra',
      password: 'short',
    });

    expect(result.success).toBe(false);
    if (result.success) return;

    const paths = result.error.issues.map((issue) => issue.path[0]);
    expect(paths).toContain('unifiedSocialCreditCode');
    expect(paths).toContain('phone');
    expect(paths).toContain('mailboxLocalPart');
    expect(paths).toContain('password');
  });
});
