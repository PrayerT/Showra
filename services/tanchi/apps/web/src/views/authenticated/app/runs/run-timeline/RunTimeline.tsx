import type { ActivityItemDto } from '@/api/activity/entities/response.entities';
import { relativeTime } from '@/utils/format';
import { cn } from '@/utils/lib/utils';
import { eventMetaFor } from '../utils';

type RunTimelineProps = Readonly<{
  items: ReadonlyArray<ActivityItemDto>;
  running: boolean;
  onOpenLead: (leadId: string) => void;
}>;

const RunTimeline = ({ items, running, onOpenLead }: RunTimelineProps) => (
  <div className="rounded-[16px] border border-black/[0.07] bg-[#ffffff] p-6">
    <div className="mb-5 flex items-center justify-between">
      <h2 className="text-[15px] font-semibold text-[#1e1c17]">时间轴</h2>
      {running && (
        <span className="flex items-center gap-1.5 text-[12px] font-medium text-brand-600">
          <span className="size-[7px] animate-pulse rounded-full bg-brand-600" />
          实时更新中
        </span>
      )}
    </div>

    {items.length === 0 ? (
      <div className="py-10 text-center text-[13px] text-[#9a9583]">
        还没有运行记录，点击左下角「立即运行」开始。
      </div>
    ) : (
      <ol>
        {items.map((item, index) => {
          const meta = eventMetaFor(item);
          const Icon = meta.icon;
          const isLast = index === items.length - 1;
          const isLive = running && index === 0;
          return (
            <li key={item.id} className="relative flex gap-3 pb-5 last:pb-0">
              {!isLast && (
                <span className="absolute left-3 top-8 bottom-0 w-px -translate-x-1/2 bg-black/[0.08]" />
              )}
              <span
                className={cn(
                  'relative z-10 mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full',
                  isLive && 'ring-4 ring-brand-600/15',
                )}
                style={{ background: `${meta.color}1f`, color: meta.color }}
              >
                <Icon size={13} />
              </span>
              <div className="min-w-0 flex-1">
                <button
                  type="button"
                  disabled={item.leadId === null}
                  onClick={() => item.leadId !== null && onOpenLead(item.leadId)}
                  className="text-left text-[13.5px] leading-snug text-[#1e1c17] enabled:hover:underline disabled:cursor-default"
                >
                  {item.title}
                </button>
                <div className="mt-0.5 text-[11.5px] text-[#9a9583]">
                  {relativeTime(item.createdAt)}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
    )}
  </div>
);

export default RunTimeline;
