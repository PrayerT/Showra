import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { runEngineAxios } from '@/api/api';
import { EngineErrors, type EngineRunSummaryDto } from '@/api/engine';

type UseRunEngineProps = Readonly<{ onDone: () => void }>;

const useRunEngine = ({ onDone }: UseRunEngineProps) =>
  useAsyncEvent<EngineRunSummaryDto, void>({
    onError: ({ error }) => {
      switch (error.message) {
        case EngineErrors.noIcps:
          toast.error('请先在设置里配置至少一个目标客户。');
          break;
        case EngineErrors.subscriptionExpired:
          toast.error('试用期已结束，请在设置里订阅以继续。');
          break;
        default:
          toast.error('无法运行引擎，请重试。');
      }
    },
    onSuccess: () => {
      onDone();
      toast.success('引擎已启动，完成后会通知你。');
    },
    promise: () => runEngineAxios(),
  });

export default useRunEngine;
