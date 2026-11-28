import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { authClient } from '@/api/auth-client';
import { VerificationErrors } from '@/api/auth/entities/errors';
import { appUrl } from '@/utils/url';

const useResendVerificationEmail = () =>
  useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case VerificationErrors.rateLimited:
          toast.error('请稍后再请求发送邮件。');
          break;
        default:
          toast.error('无法发送邮件，请稍后重试。');
      }
    },
    onSuccess: () => toast.success('验证邮件已发送。'),
    promise: async (email: string) => {
      const { error } = await authClient.sendVerificationEmail({
        email,
        callbackURL: appUrl('/'),
      });
      if (error) {
        throw new Error(
          error.status === 429
            ? VerificationErrors.rateLimited
            : VerificationErrors.sendFailed,
        );
      }
    },
  });

export { useResendVerificationEmail };
export default useResendVerificationEmail;
