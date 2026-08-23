import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { authClient } from '@/api/auth-client';
import {
  BETTER_AUTH_INVALID_CREDENTIALS_CODES,
  SignInErrors,
} from '@/api/auth/entities/errors';
import { type SignInDto } from '@/api/auth/entities/request.entities';
import { useAuth } from '@/store/context/auth.context';
import { appUrl } from '@/utils/url';

const useSignIn = () => {
  const { refreshSession } = useAuth();
  const navigate = useNavigate();

  return useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case SignInErrors.invalidCredentials:
          toast.error('邮箱或密码不正确。');
          break;
        default:
          toast.error('出错了，请稍后重试。');
      }
    },
    onSuccess: () => {
      refreshSession();
      toast.success('已登录。');
      navigate('/');
    },
    promise: async (data: SignInDto) => {
      const { error } = await authClient.signIn.email({
        email: data.email,
        password: data.password,
        callbackURL: appUrl('/'),
      });
      if (error) {
        throw new Error(
          error.code !== undefined &&
          BETTER_AUTH_INVALID_CREDENTIALS_CODES.includes(error.code)
            ? SignInErrors.invalidCredentials
            : SignInErrors.signInFailed,
        );
      }
    },
  });
};

export { useSignIn };
