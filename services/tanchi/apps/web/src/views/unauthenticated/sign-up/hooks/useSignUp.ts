import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { signUpAxios } from '@/api/api';
import { SignUpErrors } from '@/api/onboarding/entities/errors';
import { type SignUpDto } from '@/api/onboarding/entities/request.entities';
import { useAuth } from '@/store/context/auth.context';

const useSignUp = () => {
  const { refreshSession } = useAuth();

  return useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case SignUpErrors.invalidPassword:
          toast.error('密码至少 12 位，并包含大写字母和数字。');
          break;
        case SignUpErrors.invalidContactName:
          toast.error('请输入联系人姓名。');
          break;
        case SignUpErrors.invalidCompany:
          toast.error('公司名称无效。');
          break;
        case SignUpErrors.invalidCreditCode:
          toast.error('统一社会信用代码无效。');
          break;
        case SignUpErrors.invalidMailbox:
          toast.error('邮箱简称只能包含小写字母、数字和连字符。');
          break;
        case SignUpErrors.invalidRegistrationProof:
          toast.error('注册验证已过期，请重新上传营业执照。');
          break;
        case SignUpErrors.mailboxTaken:
          toast.error('这个企业邮箱已被使用，请更换简称。');
          break;
        case SignUpErrors.signupDisabled:
          toast.error('该实例已禁用注册。');
          break;
        default:
          toast.error('出错了，请稍后重试。');
      }
    },
    onSuccess: () => {
      refreshSession();
      toast.success('账号已创建。');
    },
    promise: (data: SignUpDto) => signUpAxios(data),
  });
};

export { useSignUp };
