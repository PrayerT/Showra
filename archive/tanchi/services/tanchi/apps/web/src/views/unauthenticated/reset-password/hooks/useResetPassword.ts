import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { authClient } from '@/api/auth-client';
import { PasswordResetErrors } from '@/api/auth/entities/errors';

type ResetPasswordInput = Readonly<{ newPassword: string; token: string }>;

const useResetPassword = () => {
  const navigate = useNavigate();

  return useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case PasswordResetErrors.invalidToken:
          toast.error('重置链接无效或已过期。');
          break;
        case PasswordResetErrors.rateLimited:
          toast.error('请稍后再试。');
          break;
        default:
          toast.error('出错了，请稍后重试。');
      }
    },
    onSuccess: () => {
      toast.success('密码已更新，现在可以登录。');
      navigate('/sign-in');
    },
    promise: async ({ newPassword, token }: ResetPasswordInput) => {
      const { error } = await authClient.resetPassword({ newPassword, token });
      if (error) {
        throw new Error(
          error.code === 'INVALID_TOKEN'
            ? PasswordResetErrors.invalidToken
            : error.status === 429
              ? PasswordResetErrors.rateLimited
              : PasswordResetErrors.resetFailed,
        );
      }
    },
  });
};

export { useResetPassword };
export default useResetPassword;
