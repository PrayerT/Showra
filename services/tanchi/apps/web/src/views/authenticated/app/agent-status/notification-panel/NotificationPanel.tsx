import {
  Activity,
  Check,
  MessageSquare,
  PenLine,
  Play,
  Search,
  Send,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import { type ActivityItemDto } from '@/api/activity/entities/response.entities';
import { relativeTime } from '@/utils/format';

type ActivityMeta = Readonly<{ icon: LucideIcon; color: string }>;

const TYPE_META: Readonly<Record<string, ActivityMeta>> = {
  run_started: { icon: Play, color: '#059669' },
  run_done: { icon: Check, color: '#16a34a' },
  run_failed: { icon: XCircle, color: '#e11d48' },
  sourced: { icon: Search, color: '#059669' },
  profiled: { icon: Search, color: '#0d9488' },
  drafted: { icon: PenLine, color: '#0891b2' },
  sent: { icon: Send, color: '#16a34a' },
  reply: { icon: MessageSquare, color: '#16a34a' },
};

const DEFAULT_META: ActivityMeta = { icon: Activity, color: '#92a095' };

type NotificationPanelProps = Readonly<{
  items: ReadonlyArray<ActivityItemDto>;
  onOpenLead: (leadId: string) => void;
}>;

const NotificationPanel = ({ items, onOpenLead }: NotificationPanelProps) => (
  <div className="glass-strong absolute right-0 top-[46px] z-20 w-[340px] overflow-hidden rounded-2xl">
    <div className="border-b border-white/70 px-4 py-3 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
      活动
    </div>
    <div className="max-h-[380px] overflow-y-auto">
      {items.length === 0 && (
        <div className="px-4 py-8 text-center text-[13px] text-[#92a095]">
          还没有活动记录。
        </div>
      )}
      {items.map((item) => {
        const meta = TYPE_META[item.type] ?? DEFAULT_META;
        const Icon = meta.icon;
        return (
          <button
            key={item.id}
            type="button"
            disabled={item.leadId === null}
            onClick={() => item.leadId && onOpenLead(item.leadId)}
            className="flex w-full items-start gap-3 border-b border-white/60 px-4 py-3 text-left last:border-0 enabled:cursor-pointer enabled:hover:bg-white/40"
          >
            <span
              className="mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-lg"
              style={{ background: `${meta.color}1f`, color: meta.color }}
            >
              <Icon size={13} />
            </span>
            <div className="min-w-0 flex-1">
              <div className="text-[13px] text-[#17211b]">{item.title}</div>
              <div className="text-[11px] text-[#92a095]">{relativeTime(item.createdAt)}</div>
            </div>
          </button>
        );
      })}
    </div>
  </div>
);

export default NotificationPanel;
