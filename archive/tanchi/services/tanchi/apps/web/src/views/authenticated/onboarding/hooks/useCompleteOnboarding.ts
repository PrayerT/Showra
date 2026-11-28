import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { completeOnboardingAxios } from '@/api/api';
import { CompleteOnboardingErrors } from '@/api/onboarding/entities/errors';
import { type CompleteOnboardingDto } from '@/api/onboarding/entities/request.entities';
import { useAuth } from '@/store/context/auth.context';

const useCompleteOnboarding = () => {
  const { dispatch } = useAuth();

  return useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case CompleteOnboardingErrors.noActiveOrganization:
          toast.error('未找到活跃组织。');
          break;
        case CompleteOnboardingErrors.invalidWebsite:
          toast.error('请输入有效的网站 URL。');
          break;
        case CompleteOnboardingErrors.tooManyIcps:
          toast.error('You can define at most 3 ideal client profiles.');
          break;
        case CompleteOnboardingErrors.invalidCompanyName:
        case CompleteOnboardingErrors.invalidResource:
        case CompleteOnboardingErrors.invalidIcp:
          toast.error('部分字段无效，请检查。');
          break;
        default:
          toast.error('出错了，请稍后重试。');
      }
    },
    onSuccess: () => {
      dispatch({ type: 'ONBOARDING_COMPLETED' });
      toast.success('设置完成。');
    },
    promise: (data: CompleteOnboardingDto) => completeOnboardingAxios(data),
  });
};

export { useCompleteOnboarding };
