import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import {
  Building2,
  Check,
  ChevronLeft,
  Eye,
  EyeOff,
  FileCheck2,
  Lock,
  Mail,
  Phone,
  ShieldCheck,
  UploadCloud,
  UserRound,
} from 'lucide-react';
import { toast } from 'sonner';
import { captureFunnelPageview } from '@/analytics/posthog';
import { AuthShell } from '@/components/auth/AuthShell';
import { GlassField } from '@/components/auth/GlassField';
import { Button } from '@/components/ui/button';
import {
  Form,
  FormControl,
  FormField,
  FormItem,
  FormLabel,
  FormMessage,
} from '@/components/ui/form';
import {
  recognizeBusinessLicenseAxios,
  requestPhoneVerificationAxios,
  verifyPhoneAxios,
} from '@/api/api';
import { BusinessRegistrationErrors } from '@/api/onboarding/entities/errors';
import type { RecognizedBusinessLicenseDto } from '@/api/onboarding/entities/response.entities';
import { businessSignUpSchema, type BusinessSignUpValues } from './utils';
import { useSignUp } from './hooks/useSignUp';
import {
  registrationReturnUrl,
  registrationSource,
  registrationSourceLabel,
} from '@/utils/registration-return';

type Step = 1 | 2 | 3;

const MAX_LICENSE_BYTES = 10 * 1024 * 1024;
const STEP_LABELS = ['识别营业执照', '确认企业与手机', '设置统一账号'] as const;

function registrationErrorMessage(error: unknown): string {
  const code = error instanceof Error ? error.message : '';
  switch (code) {
    case BusinessRegistrationErrors.invalidImage:
      return '请上传 10MB 以内的 JPG、PNG、WebP 或 HEIC 图片。';
    case BusinessRegistrationErrors.ocrUnavailable:
      return '营业执照识别服务尚未配置，请联系 Showra。';
    case BusinessRegistrationErrors.recognitionFailed:
      return '没有识别出有效营业执照，请换一张清晰、完整的照片。';
    case BusinessRegistrationErrors.invalidPhone:
      return '请输入有效的中国大陆手机号。';
    case BusinessRegistrationErrors.invalidLicenseToken:
      return '营业执照识别结果已过期，请重新上传。';
    case BusinessRegistrationErrors.smsUnavailable:
      return '短信验证服务尚未配置，请联系 Showra。';
    case BusinessRegistrationErrors.resendTooSoon:
      return '验证码发送过于频繁，请一分钟后重试。';
    case BusinessRegistrationErrors.sendFailed:
      return '验证码发送失败，请稍后重试。';
    case BusinessRegistrationErrors.invalidCode:
      return '验证码错误或已过期。';
    case BusinessRegistrationErrors.tooManyAttempts:
      return '验证码错误次数过多，请重新发送。';
    case BusinessRegistrationErrors.signupDisabled:
      return '该实例已暂停新企业注册。';
    default:
      return '操作失败，请稍后重试。';
  }
}

function FieldLabel({ children }: Readonly<{ children: string }>) {
  return (
    <FormLabel className="mb-1.5 block px-0.5 text-xs font-medium text-ink-soft">
      {children}
    </FormLabel>
  );
}

const SignUp = () => {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const source = registrationSource(searchParams.get('return_to'));
  const [step, setStep] = useState<Step>(1);
  const [recognition, setRecognition] =
    useState<RecognizedBusinessLicenseDto | null>(null);
  const [selectedFileName, setSelectedFileName] = useState('');
  const [recognizing, setRecognizing] = useState(false);
  const [sendingCode, setSendingCode] = useState(false);
  const [verifyingCode, setVerifyingCode] = useState(false);
  const [phoneChallengeId, setPhoneChallengeId] = useState('');
  const [phoneVerificationToken, setPhoneVerificationToken] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const { onFetch, isLoading } = useSignUp();

  useEffect(() => {
    captureFunnelPageview();
  }, []);

  const form = useForm<BusinessSignUpValues>({
    resolver: zodResolver(businessSignUpSchema),
    mode: 'onChange',
    defaultValues: {
      companyName: '',
      unifiedSocialCreditCode: '',
      legalRepresentative: '',
      registeredAddress: '',
      businessScope: '',
      phone: '',
      code: '',
      contactName: '',
      mailboxLocalPart: '',
      password: '',
    },
  });

  const mailboxLocalPart = useWatch({
    control: form.control,
    name: 'mailboxLocalPart',
  })
    .trim()
    .toLowerCase();
  const generatedEmail =
    recognition === null || mailboxLocalPart === ''
      ? ''
      : `${mailboxLocalPart}@${recognition.outreachEmailDomain}`;

  const recognize = async (file: File) => {
    if (file.size > MAX_LICENSE_BYTES || !file.type.startsWith('image/')) {
      toast.error('请上传 10MB 以内的营业执照图片。');
      return;
    }
    setRecognizing(true);
    setSelectedFileName(file.name);
    try {
      const result = await recognizeBusinessLicenseAxios(file);
      setRecognition(result);
      form.setValue('companyName', result.fields.companyName, { shouldValidate: true });
      form.setValue(
        'unifiedSocialCreditCode',
        result.fields.unifiedSocialCreditCode,
        { shouldValidate: true },
      );
      form.setValue('legalRepresentative', result.fields.legalRepresentative);
      form.setValue('registeredAddress', result.fields.registeredAddress);
      form.setValue('businessScope', result.fields.businessScope);
      form.setValue('mailboxLocalPart', result.fields.suggestedMailboxLocalPart, {
        shouldValidate: true,
      });
      setStep(2);
      toast.success('营业执照已识别，请核对企业信息。');
    } catch (error) {
      toast.error(registrationErrorMessage(error));
    } finally {
      setRecognizing(false);
    }
  };

  const sendCode = async () => {
    if (recognition === null || !(await form.trigger('phone'))) return;
    setSendingCode(true);
    try {
      const result = await requestPhoneVerificationAxios({
        licenseToken: recognition.licenseToken,
        phone: form.getValues('phone'),
      });
      setPhoneChallengeId(result.challengeId);
      setPhoneVerificationToken('');
      form.setValue('code', '');
      toast.success('验证码已发送，5 分钟内有效。');
    } catch (error) {
      toast.error(registrationErrorMessage(error));
    } finally {
      setSendingCode(false);
    }
  };

  const verifyCode = async () => {
    if (phoneChallengeId === '' || !(await form.trigger('code'))) return;
    setVerifyingCode(true);
    try {
      const result = await verifyPhoneAxios({
        challengeId: phoneChallengeId,
        code: form.getValues('code'),
      });
      setPhoneVerificationToken(result.phoneVerificationToken);
      toast.success('手机号验证成功。');
    } catch (error) {
      toast.error(registrationErrorMessage(error));
    } finally {
      setVerifyingCode(false);
    }
  };

  const continueToAccount = async () => {
    const valid = await form.trigger([
      'companyName',
      'unifiedSocialCreditCode',
      'phone',
      'code',
    ]);
    if (!valid) return;
    if (phoneVerificationToken === '') {
      toast.error('请先完成手机号验证。');
      return;
    }
    setStep(3);
  };

  const submit = (values: BusinessSignUpValues) => {
    if (recognition === null || phoneVerificationToken === '') return;
    onFetch(
      {
        licenseToken: recognition.licenseToken,
        phoneVerificationToken,
        contactName: values.contactName,
        password: values.password,
        mailboxLocalPart: values.mailboxLocalPart,
        company: {
          name: values.companyName,
          unifiedSocialCreditCode: values.unifiedSocialCreditCode,
          legalRepresentative: values.legalRepresentative,
          registeredAddress: values.registeredAddress,
          businessScope: values.businessScope,
        },
      },
      {
        onSuccess: () => {
          if (source === null) {
            navigate('/');
            return;
          }
          window.location.assign(registrationReturnUrl(source, generatedEmail));
        },
      },
    );
  };

  return (
    <AuthShell
      glyph={<FileCheck2 size={18} className="text-ink" strokeWidth={1.7} />}
      title="创建企业账号"
      subtitle="上传营业执照，系统识别企业信息并生成统一账号。"
      footerText="已有账号？"
      footerLinkLabel="登录"
      footerTo={`/sign-in${source === null ? '' : `?return_to=${source}`}`}
    >
      <ol className="mb-5 grid grid-cols-3 gap-2" aria-label="注册进度">
        {STEP_LABELS.map((label, index) => {
          const number = (index + 1) as Step;
          const complete = number < step;
          const active = number === step;
          return (
            <li key={label} className="flex min-w-0 flex-col items-center gap-1.5 text-center">
              <span
                className={`flex size-8 items-center justify-center rounded-full border text-xs font-semibold transition-colors ${
                  complete || active
                    ? 'border-brand-600 bg-brand-600 text-white'
                    : 'border-sand-300 bg-white text-ink-faint'
                }`}
                aria-current={active ? 'step' : undefined}
              >
                {complete ? <Check size={16} aria-hidden="true" /> : number}
              </span>
              <span className={active ? 'text-xs text-ink' : 'text-xs text-ink-faint'}>
                {label}
              </span>
            </li>
          );
        })}
      </ol>

      {source !== null && (
        <p className="mb-4 rounded-lg border border-brand-200 bg-brand-50 px-3 py-2 text-center text-xs leading-5 text-ink-soft">
          注册完成后将返回 {registrationSourceLabel(source)}
        </p>
      )}

      <Form {...form}>
        <form onSubmit={form.handleSubmit(submit)} className="flex flex-col gap-4">
          {step === 1 && (
            <section aria-labelledby="license-step-title" className="flex flex-col gap-4">
              <div className="rounded-xl border border-sand-200 bg-white/70 p-4">
                <h2 id="license-step-title" className="text-sm font-semibold text-ink">
                  上传营业执照正面照片
                </h2>
                <p className="mt-1 text-xs leading-5 text-ink-soft">
                  请保证四角完整、文字清晰、没有强烈反光。图片仅用于本次识别，不保存原图。
                </p>
              </div>
              <label className="flex min-h-36 cursor-pointer flex-col items-center justify-center rounded-xl border border-dashed border-brand-300 bg-brand-50 px-5 py-6 text-center transition-colors hover:bg-brand-100 focus-within:ring-3 focus-within:ring-brand-600/30">
                <UploadCloud size={28} className="text-brand-700" aria-hidden="true" />
                <span className="mt-3 text-sm font-semibold text-ink">
                  {selectedFileName || '拍照或选择营业执照图片'}
                </span>
                <span className="mt-1 text-xs text-ink-soft">JPG、PNG、WebP、HEIC，最大 10MB</span>
                <input
                  type="file"
                  accept="image/jpeg,image/png,image/webp,image/heic,image/heif"
                  capture="environment"
                  className="sr-only"
                  disabled={recognizing}
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file !== undefined) void recognize(file);
                    event.target.value = '';
                  }}
                />
              </label>
              {recognizing && (
                <p className="text-center text-xs text-ink-soft" role="status">
                  正在识别企业名称和统一社会信用代码…
                </p>
              )}
            </section>
          )}

          {step === 2 && recognition !== null && (
            <section aria-labelledby="company-step-title" className="flex flex-col gap-3">
              <div className="flex items-start gap-2 rounded-lg border border-brand-200 bg-brand-50 px-3 py-2.5">
                <ShieldCheck className="mt-0.5 shrink-0 text-brand-700" size={18} />
                <div>
                  <h2 id="company-step-title" className="text-xs font-semibold text-ink">
                    {recognition.registryStatus === 'MATCHED'
                      ? '执照信息已与工商数据匹配'
                      : recognition.registryStatus === 'REVIEW_REQUIRED'
                        ? '工商信息存在差异，账号将进入人工复核'
                        : '已完成 OCR，工商核验暂不可用'}
                  </h2>
                  <p className="mt-0.5 text-xs leading-5 text-ink-soft">
                    请逐项核对。当前不代表上传人已获得企业外发授权。
                  </p>
                </div>
              </div>

              <FormField control={form.control} name="companyName" render={({ field }) => (
                <FormItem><FieldLabel>企业名称</FieldLabel><FormControl><GlassField icon={<Building2 size={18} />} autoComplete="organization" {...field} /></FormControl><FormMessage /></FormItem>
              )} />
              <FormField control={form.control} name="unifiedSocialCreditCode" render={({ field }) => (
                <FormItem><FieldLabel>统一社会信用代码</FieldLabel><FormControl><GlassField icon={<FileCheck2 size={18} />} autoCapitalize="characters" {...field} /></FormControl><FormMessage /></FormItem>
              )} />
              <FormField control={form.control} name="legalRepresentative" render={({ field }) => (
                <FormItem><FieldLabel>法定代表人</FieldLabel><FormControl><GlassField icon={<UserRound size={18} />} {...field} /></FormControl><FormMessage /></FormItem>
              )} />
              <FormField control={form.control} name="registeredAddress" render={({ field }) => (
                <FormItem><FieldLabel>注册地址</FieldLabel><FormControl><GlassField icon={<Building2 size={18} />} {...field} /></FormControl><FormMessage /></FormItem>
              )} />
              <FormField control={form.control} name="businessScope" render={({ field }) => (
                <FormItem>
                  <FieldLabel>经营范围</FieldLabel>
                  <FormControl>
                    <textarea
                      rows={3}
                      className="w-full resize-y rounded-xl border border-sand-200 bg-white/70 px-4 py-3 text-sm leading-5 text-ink outline-none transition-shadow focus:border-brand-600 focus:ring-3 focus:ring-brand-600/20"
                      {...field}
                    />
                  </FormControl>
                  <FormMessage />
                </FormItem>
              )} />
              <FormField control={form.control} name="phone" render={({ field }) => (
                <FormItem>
                  <FieldLabel>经办人手机号</FieldLabel>
                  <div className="flex gap-2">
                    <FormControl>
                      <GlassField
                        icon={<Phone size={18} />}
                        inputMode="tel"
                        autoComplete="tel"
                        disabled={phoneVerificationToken !== ''}
                        {...field}
                        onChange={(event) => {
                          field.onChange(event);
                          setPhoneChallengeId('');
                          setPhoneVerificationToken('');
                        }}
                      />
                    </FormControl>
                    <Button type="button" variant="outline" className="h-[52px] shrink-0 px-3" isLoading={sendingCode} disabled={phoneVerificationToken !== ''} onClick={() => void sendCode()}>
                      {phoneChallengeId === '' ? '发送验证码' : '重新发送'}
                    </Button>
                  </div>
                  <FormMessage />
                </FormItem>
              )} />
              {phoneChallengeId !== '' && (
                <FormField control={form.control} name="code" render={({ field }) => (
                  <FormItem>
                    <FieldLabel>短信验证码</FieldLabel>
                    <div className="flex gap-2">
                      <FormControl><GlassField icon={<ShieldCheck size={18} />} inputMode="numeric" autoComplete="one-time-code" disabled={phoneVerificationToken !== ''} {...field} /></FormControl>
                      <Button type="button" className="h-[52px] shrink-0 px-4" isLoading={verifyingCode} disabled={phoneVerificationToken !== ''} onClick={() => void verifyCode()}>
                        {phoneVerificationToken === '' ? '验证' : <><Check size={17} />已验证</>}
                      </Button>
                    </div>
                    <FormMessage />
                  </FormItem>
                )} />
              )}
              <div className="mt-1 flex gap-2">
                <Button type="button" variant="ghost" size="lg" className="h-[48px]" onClick={() => setStep(1)}>
                  <ChevronLeft size={18} />重新上传
                </Button>
                <Button type="button" size="lg" className="h-[48px] flex-1" onClick={() => void continueToAccount()}>
                  下一步
                </Button>
              </div>
            </section>
          )}

          {step === 3 && recognition !== null && (
            <section aria-labelledby="account-step-title" className="flex flex-col gap-3">
              <div className="rounded-lg border border-sand-200 bg-white/70 px-3 py-2.5">
                <h2 id="account-step-title" className="text-xs font-semibold text-ink">
                  设置管理员与统一账号
                </h2>
                <p className="mt-0.5 text-xs leading-5 text-ink-soft">
                  生成的邮箱同时作为登录账号和未来外联地址；目前只预留，不会自动发信。
                </p>
              </div>
              <FormField control={form.control} name="contactName" render={({ field }) => (
                <FormItem><FieldLabel>联系人姓名</FieldLabel><FormControl><GlassField icon={<UserRound size={18} />} autoComplete="name" {...field} /></FormControl><FormMessage /></FormItem>
              )} />
              <FormField control={form.control} name="mailboxLocalPart" render={({ field }) => (
                <FormItem>
                  <FieldLabel>企业邮箱简称</FieldLabel>
                  <FormControl><GlassField icon={<Mail size={18} />} autoCapitalize="none" spellCheck={false} {...field} /></FormControl>
                  <p className="px-0.5 text-xs text-ink-soft">{generatedEmail || `简称@${recognition.outreachEmailDomain}`}</p>
                  <FormMessage />
                </FormItem>
              )} />
              <FormField control={form.control} name="password" render={({ field }) => (
                <FormItem>
                  <FieldLabel>设置密码</FieldLabel>
                  <FormControl>
                    <GlassField
                      icon={<Lock size={18} />}
                      type={showPassword ? 'text' : 'password'}
                      autoComplete="new-password"
                      {...field}
                      suffix={
                        <button type="button" onClick={() => setShowPassword((value) => !value)} className="flex size-11 cursor-pointer items-center justify-center text-glass-dim" aria-label={showPassword ? '隐藏密码' : '显示密码'}>
                          {showPassword ? <EyeOff size={18} /> : <Eye size={18} />}
                        </button>
                      }
                    />
                  </FormControl>
                  {form.formState.errors.password ? <FormMessage /> : <p className="px-0.5 text-xs text-ink-soft">至少 12 位，包含一个大写字母和一个数字。</p>}
                </FormItem>
              )} />
              <div className="mt-1 flex gap-2">
                <Button type="button" variant="ghost" size="lg" className="h-[52px]" onClick={() => setStep(2)}>
                  <ChevronLeft size={18} />上一步
                </Button>
                <Button type="submit" size="lg" className="h-[52px] flex-1" isLoading={isLoading}>
                  创建统一账号
                </Button>
              </div>
            </section>
          )}
        </form>
      </Form>
    </AuthShell>
  );
};

export default SignUp;
