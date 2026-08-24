import { useNavigate } from 'react-router-dom';
import { AppScreen } from '../AppScreen';
import PhaseStepper from './phase-stepper/PhaseStepper';
import RunTimeline from './run-timeline/RunTimeline';
import useRetrieveRunStatus from './hooks/useRetrieveRunStatus';
import { describeRun, nextRunLabel } from './utils';
import { relativeTime } from '@/utils/format';
import { cn } from '@/utils/lib/utils';

const TONE_DOT: Readonly<Record<string, string>> = {
  idle: '#9a9583',
  running: '#059669',
  complete: '#16a34a',
  failed: '#ef4444',
};

const Runs = () => {
  const navigate = useNavigate();
  const { status, activity, today, loaded } = useRetrieveRunStatus();
  const description = describeRun(status);
  const running = status?.state === 'running';
  const dotColor = TONE_DOT[description.tone] ?? '#9a9583';

  return (
    <AppScreen title="运行">
      <div className="h-full overflow-y-auto px-[30px] py-7">
        <div className="mx-auto flex max-w-[760px] flex-col gap-4">
          <div className="rounded-[16px] border border-black/[0.07] bg-[#ffffff] p-6">
            <div className="flex items-start justify-between gap-4">
              <div className="flex items-center gap-3">
                <span
                  className={cn(
                    'size-3 rounded-full',
                    running && 'animate-pulse',
                  )}
                  style={{
                    background: dotColor,
                    boxShadow: running ? `0 0 0 6px ${dotColor}22` : 'none',
                  }}
                />
                <div>
                  <div className="text-[20px] font-semibold tracking-tight text-[#1e1c17]">
                    {description.label}
                  </div>
                  <div className="mt-0.5 text-[13px] text-[#6b6757]">
                    {description.sub}
                  </div>
                </div>
              </div>
              <div className="shrink-0 text-right text-[12px] leading-relaxed text-[#9a9583]">
                {loaded && status?.lastRunAt !== null && status?.lastRunAt !== undefined && (
                  <div>上次运行 {relativeTime(status.lastRunAt)}</div>
                )}
                {loaded && status !== null && (
                  <div>下次运行 {nextRunLabel(status.nextRunAt)}</div>
                )}
              </div>
            </div>

            <div className="mt-7 border-t border-black/[0.05] pt-6">
              <PhaseStepper status={status} />
            </div>
          </div>

          {loaded && today !== null && (
            <div className="grid grid-cols-4 gap-2.5">
              <StatCard label="今日已调研" value={today.researched} />
              <StatCard label="今日已写草稿" value={today.drafted} />
              <StatCard label="今日已发送" value={today.sent} />
              <StatCard label="收到回复" value={today.replies} />
            </div>
          )}

          <RunTimeline
            items={activity}
            running={running}
            onOpenLead={(leadId) => navigate(`/app/lead/${leadId}`)}
          />
        </div>
      </div>
    </AppScreen>
  );
};

type StatCardProps = Readonly<{ label: string; value: number }>;

const StatCard = ({ label, value }: StatCardProps) => (
  <div className="rounded-[14px] border border-black/[0.07] bg-[#ffffff] px-4 py-3.5">
    <div className="text-[22px] font-semibold tabular-nums text-[#1e1c17]">
      {value}
    </div>
    <div className="mt-0.5 text-[12px] text-[#9a9583]">{label}</div>
  </div>
);

export default Runs;
