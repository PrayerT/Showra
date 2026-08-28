import { useState, type DragEvent } from 'react';
import { Ban, Info, Navigation, RotateCcw, Sparkles } from 'lucide-react';
import { type Stage } from '@/api/shared/enums';
import { type ProspectDto } from '@/api/prospects/entities/response.entities';
import { ChannelIcon } from '@/components/ChannelIcon';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import { ageLabel, followUpLabel, fullName } from '@/utils/format';
import { cn } from '@/utils/lib/utils';
import ExcludeDialog from '../exclude-dialog/ExcludeDialog';

type ContactRowProps = Readonly<{
  prospect: ProspectDto;
  dragging: boolean;
  onOpen: () => void;
  onDragStart: (event: DragEvent<HTMLDivElement>) => void;
  onDragEnd: () => void;
  onQualify: (stage: Stage) => void;
  onExcluded: () => void;
}>;

const ContactRow = ({
  prospect,
  dragging,
  onOpen,
  onDragStart,
  onDragEnd,
  onQualify,
  onExcluded,
}: ContactRowProps) => {
  const [excludeOpen, setExcludeOpen] = useState(false);
  const follow = followUpLabel(prospect.nextFollowUpAt);
  const name = fullName(prospect.firstName, prospect.lastName);
  const displayName = name !== '' ? name : '联系人';
  const skipped = prospect.verdict === 'skip';

  return (
    <div
      draggable
      onClick={onOpen}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      style={{ opacity: dragging ? 0.4 : skipped ? 0.6 : 1 }}
      className={cn(
        'group cursor-pointer rounded-lg border border-white/60 bg-white/55 px-2.5 py-2 transition-colors',
        skipped ? 'saturate-0' : 'hover:border-brand-500/50 hover:bg-white/85',
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <ChannelIcon channel={prospect.channel} size={13} className="text-glass-dim" />
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span className="truncate text-[13px] tracking-tight text-[#17211b]">
                {displayName}
              </span>
              {prospect.hot && (
                <span
                  className="size-1.5 shrink-0 rounded-full bg-brand-500"
                  style={{ boxShadow: '0 0 0 3px rgba(16,185,129,0.18)' }}
                />
              )}
            </div>
            {prospect.role !== null && prospect.role !== '' && (
              <div className="truncate text-[11px] text-[#92a095]">{prospect.role}</div>
            )}
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            title="排除"
            aria-label="排除联系人"
            onClick={(event) => {
              event.stopPropagation();
              setExcludeOpen(true);
            }}
            className="flex size-[18px] items-center justify-center rounded-md text-[#92a095] opacity-0 transition-all hover:bg-white/70 hover:text-[#e11d48] focus-visible:opacity-100 group-hover:opacity-100"
          >
            <Ban size={12} />
          </button>
          <span
            title={prospect.origin === 'auto' ? '自动移动' : '你移动的'}
            className="flex size-[18px] items-center justify-center rounded-md"
            style={{
              background:
                prospect.origin === 'auto'
                  ? 'rgba(5,150,105,0.16)'
                  : 'rgba(255,255,255,0.55)',
            }}
          >
            {prospect.origin === 'auto' ? (
              <Sparkles size={11} className="text-brand-600" fill="currentColor" />
            ) : (
              <Navigation size={11} className="text-glass-dim" />
            )}
          </span>
        </div>
      </div>

      <div className="mt-1.5 flex items-center gap-[7px]">
        <span className="max-w-[140px] truncate rounded-md border border-white/70 bg-white/55 px-[7px] py-[2px] text-[10.5px] text-[#5d6b62]">
          {prospect.icp}
        </span>
        {skipped && (
          <span className="flex shrink-0 items-center gap-1">
            <span className="rounded-md bg-black/[0.08] px-[6px] py-[2px] text-[10.5px] font-medium text-[#5d6b62]">
              已跳过
            </span>
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="flex size-[15px] cursor-help items-center justify-center rounded-full border border-[#92a095]/60 text-[#5d6b62]">
                  <Info size={9} />
                </span>
              </TooltipTrigger>
              <TooltipContent>{prospect.blockReason ?? '已跳过'}</TooltipContent>
            </Tooltip>
          </span>
        )}
        <span className="ml-auto whitespace-nowrap text-[11px] text-[#92a095]">
          {ageLabel(prospect.createdAt)}
        </span>
      </div>

      {follow &&
        (prospect.stage === 'contacted' || prospect.stage === 'following-up') && (
          <div
            className="mt-2 flex items-center gap-1 text-[11px]"
            style={{ color: follow === '逾期' ? '#d97706' : follow === '今天' ? '#059669' : '#92a095' }}
          >
            <RotateCcw size={11} /> 下次跟进 {follow}
          </div>
        )}

      {prospect.stage === 'replied' && (
        <div
          className="mt-2 flex gap-1.5 border-t border-black/8 pt-2"
          onClick={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            onClick={() => onQualify('meeting')}
            className="h-7 flex-1 cursor-pointer rounded-md border border-brand-500/40 bg-brand-600/[0.14] text-[11px] font-medium text-brand-700"
          >
            正面
          </button>
          <button
            type="button"
            onClick={() => onQualify('not-interested')}
            className="h-7 flex-1 cursor-pointer rounded-md border border-white/70 bg-white/55 text-[11px] text-[#5d6b62]"
          >
            负面
          </button>
          <button
            type="button"
            onClick={() => onQualify('snoozed')}
            className="h-7 flex-1 cursor-pointer rounded-md border border-white/70 bg-white/55 text-[11px] text-[#5d6b62]"
          >
            稍后
          </button>
        </div>
      )}

      {excludeOpen && (
        <ExcludeDialog
          open
          onClose={() => setExcludeOpen(false)}
          prospectId={prospect.id}
          name={displayName}
          company={prospect.company}
          onExcluded={() => {
            setExcludeOpen(false);
            onExcluded();
          }}
        />
      )}
    </div>
  );
};

export default ContactRow;
