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
          toast.error("Couldn't run the engine, please try again.");
      }
    },
    onSuccess: () => {
      onDone();
      toast.success(`Engine started, you will be notified when it's done.`);
    },
    promise: () => runEngineAxios(),
  });

export default useRunEngine;
