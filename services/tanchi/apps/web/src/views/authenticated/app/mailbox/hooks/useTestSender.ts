import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { testOneSenderAxios } from '@/api/api';

type UseTestSenderProps = Readonly<{ onDone: () => void }>;

const useTestSender = ({ onDone }: UseTestSenderProps) =>
  useAsyncEvent({
    onError: () => toast.error('连接测试失败，请检查主机、端口和密码。'),
    onSuccess: () => {
      onDone();
      toast.success('邮箱已验证。');
    },
    promise: (id: string) => testOneSenderAxios(id),
  });

export default useTestSender;
