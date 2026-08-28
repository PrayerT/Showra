import { useState, type DragEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { Sparkles } from 'lucide-react';
import { type Stage } from '@/api/shared/enums';
import { type ProspectDto } from '@/api/prospects/entities/response.entities';
import {
  BOARD_STAGES,
  EMPTY_HINT,
  SIDE_STAGES,
} from '@/utils/prospect-display';
import { isDueToday } from '@/utils/format';
import { cn } from '@/utils/lib/utils';
import { AppScreen } from '../AppScreen';
import { AppEmpty, AppError, AppLoader } from '@/components/AsyncState';
import PipelineColumn from './pipeline-column/PipelineColumn';
import CollapsibleStage from './collapsible-stage/CollapsibleStage';
import useRetrieveProspects from './hooks/useRetrieveProspects';
import useMoveStage from './hooks/useMoveStage';
import { needsTonight } from './utils';

const Pipeline = () => {
  const navigate = useNavigate();
  const { data, status, refetch } = useRetrieveProspects();
  const { onFetch: move } = useMoveStage({ onMoved: refetch });

  const [tonight, setTonight] = useState(false);
  const [marketFilter, setMarketFilter] = useState<string | null>(null);
  const [draggingId, setDraggingId] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState<Stage | null>(null);

  if (status === 'loading') {
    return (
      <AppScreen title="企业">
        <AppLoader />
      </AppScreen>
    );
  }
  if (status === 'error') {
    return (
      <AppScreen title="企业">
        <AppError onRetry={refetch} />
      </AppScreen>
    );
  }

  const prospects = data ?? [];

  if (prospects.length === 0) {
    return (
      <AppScreen title="企业">
        <AppEmpty
          icon={<Sparkles size={22} />}
          title="还没有企业"
          hint="Agent 会按你的目标客户发现新企业。点侧边栏「立即运行」即可在此查看。"
        />
      </AppScreen>
    );
  }

  const inBoard = (prospect: ProspectDto): boolean =>
    tonight ? needsTonight(prospect) : true;

  const marketNames = Array.from(
    new Set(prospects.map((prospect) => prospect.market).filter((market) => market !== '')),
  );
  const visibleProspects =
    marketFilter === null
      ? prospects
      : prospects.filter((prospect) => prospect.market === marketFilter);

  const drop = (stage: Stage) => {
    if (draggingId !== null) move({ id: draggingId, stage, origin: 'manual' });
    setDraggingId(null);
    setDragOver(null);
  };

  const allowDrop = (stage: Stage) => (event: DragEvent) => {
    event.preventDefault();
    if (dragOver !== stage) setDragOver(stage);
  };

  const open = (id: string) => navigate(`/app/lead/${id}`);

  return (
    <AppScreen title="企业">
      <div className="flex h-full flex-col gap-3 px-[22px] pb-[18px] pt-4">
        <div className="flex shrink-0 items-center gap-2.5">
          <button
            type="button"
            onClick={() => setTonight((value) => !value)}
            className={cn(
              'flex h-[34px] cursor-pointer items-center gap-2 rounded-[10px] border px-3.5 text-[13px] font-medium transition-all',
              tonight
                ? 'border-brand-500/50 bg-brand-600/[0.14] text-brand-700'
                : 'border-white/70 bg-white/45 text-[#5d6b62] hover:bg-white/75',
            )}
          >
            <span
              className={cn('size-[7px] rounded-full', tonight ? 'bg-brand-500' : 'bg-[#92a095]')}
            />
            今晚要处理
          </button>
          <span className="text-xs text-[#92a095]">
            {tonight ? '今晚到期的草稿、回复与跟进' : '全部阶段'}
          </span>
          {marketNames.length > 1 && (
            <div className="ml-auto flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setMarketFilter(null)}
                className={cn(
                  'flex h-[34px] cursor-pointer items-center rounded-[10px] border px-3 text-[13px] font-medium transition-all',
                  marketFilter === null
                    ? 'border-brand-500/50 bg-brand-600/[0.14] text-brand-700'
                    : 'border-white/70 bg-white/45 text-[#5d6b62] hover:bg-white/75',
                )}
              >
                全部市场
              </button>
              {marketNames.map((name) => (
                <button
                  key={name}
                  type="button"
                  onClick={() => setMarketFilter(name)}
                  className={cn(
                    'flex h-[34px] cursor-pointer items-center rounded-[10px] border px-3 text-[13px] font-medium transition-all',
                    marketFilter === name
                      ? 'border-brand-500/50 bg-brand-600/[0.14] text-brand-700'
                      : 'border-white/70 bg-white/45 text-[#5d6b62] hover:bg-white/75',
                  )}
                >
                  {name}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="flex min-h-0 flex-1 gap-3 overflow-x-auto pb-0.5">
          {BOARD_STAGES.map((stage) => (
            <PipelineColumn
              key={stage}
              stage={stage}
              cards={visibleProspects.filter(
                (prospect) => prospect.stage === stage && inBoard(prospect),
              )}
              due={
                stage === 'following-up'
                  ? visibleProspects.filter(
                      (prospect) =>
                        prospect.stage === 'following-up' &&
                        isDueToday(prospect.nextFollowUpAt),
                    ).length
                  : 0
              }
              over={dragOver === stage}
              emptyHint={tonight ? '这里没有要处理的' : EMPTY_HINT[stage]}
              draggingId={draggingId}
              onDragOver={allowDrop(stage)}
              onDrop={() => drop(stage)}
              onOpen={open}
              onDragStart={setDraggingId}
              onDragEnd={() => {
                setDraggingId(null);
                setDragOver(null);
              }}
              onQualify={(id, next) => move({ id, stage: next, origin: 'manual' })}
              onExcluded={refetch}
            />
          ))}
        </div>

        <div className="flex shrink-0 flex-col gap-2">
          {SIDE_STAGES.map((stage) => (
            <CollapsibleStage
              key={stage}
              stage={stage}
              prospects={visibleProspects.filter((prospect) => prospect.stage === stage)}
              over={dragOver === stage}
              onDragOver={allowDrop(stage)}
              onDrop={() => drop(stage)}
              onOpen={open}
              onMove={(id, next) => move({ id, stage: next, origin: 'manual' })}
              onExcluded={refetch}
            />
          ))}
        </div>
      </div>
    </AppScreen>
  );
};

export default Pipeline;
