import { Play } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { useAppStatus } from '../../store/app-status.context';
import useRunEngine from './hooks/useRunEngine';

const EnginePreparationCard = () => {
  const { notifyRunStarted, refetch } = useAppStatus();
  const { onFetch, isLoading } = useRunEngine({ onDone: refetch });

  const run = () => {
    notifyRunStarted();
    onFetch();
  };

  return (
    <div className="glass rounded-xl p-3">
      <div className="mb-2 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">下次准备</div>
      <div className="text-[13px] leading-snug text-[#5d6b62]">
        引擎将自动发现新企业并起草外联。
      </div>
      <Button
        variant="outline"
        size="sm"
        className="mt-2.5 w-full"
        isLoading={isLoading}
        onClick={run}
      >
        {!isLoading && <Play size={12} />}
        立即运行
      </Button>
    </div>
  );
};

export default EnginePreparationCard;
