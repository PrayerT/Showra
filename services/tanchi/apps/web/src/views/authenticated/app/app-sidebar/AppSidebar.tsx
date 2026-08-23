import { NavLink } from 'react-router-dom';
import {
  Ban,
  BarChart3,
  GraduationCap,
  History,
  LogOut,
  MessageSquare,
  Server,
  Settings,
  type LucideIcon,
} from 'lucide-react';
import { cn } from '@/utils/lib/utils';
import { useAuth } from '@/store/context/auth.context';
import EnginePreparationCard from './engine-preparation-card/EnginePreparationCard';

type NavEntry = Readonly<{ to: string; label: string; icon: LucideIcon; end?: boolean }>;

const NAV: ReadonlyArray<NavEntry> = [
  { to: '/app', label: '企业', icon: BarChart3, end: true },
  { to: '/app/chat', label: '助手', icon: MessageSquare },
  { to: '/app/messages', label: '草稿', icon: History },
  { to: '/app/learnings', label: '学习', icon: GraduationCap },
  { to: '/app/exclusions', label: '排除', icon: Ban },
  { to: '/app/mailbox', label: '邮箱', icon: Server },
  { to: '/app/settings', label: '设置', icon: Settings },
];

const initialsFromName = (name: string): string =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? '')
    .join('');

const AppSidebar = () => {
  const { state, signOut } = useAuth();
  const name = state.user?.name ?? '你';

  return (
    <aside className="bg-night-800/60 flex w-[236px] shrink-0 flex-col gap-1 border-r border-black/8 px-4 py-5 backdrop-blur-md">
      <div className="mb-5 flex items-center gap-2.5 px-3">
        <svg
          width="24"
          height="24"
          viewBox="0 0 120 120"
          fill="none"
          xmlns="http://www.w3.org/2000/svg"
          aria-hidden="true"
          className="text-glass-fg"
        >
          <circle cx="60" cy="60" r="46" stroke="currentColor" strokeWidth="6" />
          <circle
            cx="60"
            cy="60"
            r="28"
            stroke="currentColor"
            strokeWidth="5"
            strokeOpacity="0.6"
          />
          <circle cx="60" cy="60" r="10" fill="currentColor" />
        </svg>
        <span className="text-glass-fg text-[15px] font-semibold tracking-[-0.04em]">Showra 获客</span>
      </div>

      <nav className="flex flex-col gap-0.5">
        {NAV.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) =>
              cn(
                'relative flex h-10 items-center gap-3 rounded-[9px] px-3 text-sm tracking-tight transition-colors',
                isActive
                  ? 'bg-brand-600/[0.16] text-[#1e1c17] font-medium'
                  : 'text-[#6b6757] hover:bg-black/5',
              )
            }
          >
            {({ isActive }) => (
              <>
                <span
                  className={cn(
                    'absolute left-0 top-2.5 bottom-2.5 w-[2.5px] rounded-full',
                    isActive ? 'bg-brand-400' : 'bg-transparent',
                  )}
                />
                <Icon size={17} className={isActive ? 'text-brand-400' : 'text-glass-dim'} />
                {label}
              </>
            )}
          </NavLink>
        ))}
      </nav>

      <div className="mt-auto">
        <EnginePreparationCard />
      </div>

      <div className="mt-3.5 flex items-center gap-2.5 px-1 py-1.5">
        <div className="bg-brand-600/[0.22] text-brand-300 flex size-[30px] items-center justify-center rounded-full text-xs font-medium">
          {initialsFromName(name)}
        </div>
        <div className="min-w-0 flex-1">
          <div className="text-glass-fg truncate text-[13px] tracking-tight">{name}</div>
          <div className="truncate text-[11px] text-[#9a9583]">{state.user?.email}</div>
        </div>
        <button
          type="button"
          onClick={signOut}
          title="退出"
          className="flex p-1 text-[#9a9583] transition-colors hover:text-white"
        >
          <LogOut size={16} />
        </button>
      </div>
    </aside>
  );
};

export default AppSidebar;
