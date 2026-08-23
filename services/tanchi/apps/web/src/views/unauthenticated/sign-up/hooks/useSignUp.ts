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
        case SignUpErrors.emailAlreadyExists:
          toast.error('该邮箱已注册。');
          break;
        case SignUpErrors.invalidEmail:
          toast.error('邮箱无效。');
          break;
        case SignUpErrors.invalidPassword:
          toast.error('Invalid password (at least 12 characters).');
          break;
        case SignUpErrors.invalidFirstName:
        case SignUpErrors.invalidLastName:
          toast.error('名称无效。');
          break;
        case SignUpErrors.invalidCompany:
          toast.error('公司名称无效。');
          break;
        case SignUpErrors.signupDisabled:
          toast.error('Sign-ups are disabled on this instance.');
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
