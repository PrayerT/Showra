import {
  Activity,
  CheckCircle2,
  FileSearch,
  Flag,
  PenLine,
  Play,
  Search,
  Send,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import type { ActivityItemDto } from '@/api/activity/entities/response.entities';
import type {
  EngineRunPhase,
  EngineRunState,
  EngineRunStatusDto,
} from '@/api/engine';

export type StepKey = 'sourcing' | 'profiling' | 'drafting';

export type StepState = 'done' | 'active' | 'pending' | 'error';

export type StepDef = Readonly<{
  key: StepKey;
  label: string;
  unit: string;
}>;

export type StepWithState = Readonly<{
  def: StepDef;
  state: StepState;
}>;

export type RunTone = 'idle' | 'running' | 'complete' | 'failed';

export type RunDescription = Readonly<{
  label: string;
  sub: string;
  tone: RunTone;
}>;

const STEPS: ReadonlyArray<StepDef> = [
  { key: 'sourcing', label: '找企业', unit: '家' },
  { key: 'profiling', label: '调研', unit: '人' },
  { key: 'drafting', label: '写草稿', unit: '条' },
];

const PHASE_INDEX: Readonly<Record<EngineRunPhase, number>> = {
  sourcing: 0,
  profiling: 1,
  drafting: 2,
  complete: -1,
  failed: -1,
};

export const countForStep = (
  key: StepKey,
  status: EngineRunStatusDto | null,
): number => {
  const counts = status?.counts;
  if (counts === undefined) return 0;
  if (key === 'sourcing') return counts.sourced;
  if (key === 'profiling') return counts.profiled;
  return counts.drafted;
};

export const stepsWithState = (
  status: EngineRunStatusDto | null,
): ReadonlyArray<StepWithState> => {
  const state = status?.state ?? 'idle';
  const activeIndex = status?.phase === null || status?.phase === undefined
    ? -1
    : PHASE_INDEX[status.phase];

  return STEPS.map((def, index) => {
    const stepState = resolveStepState(state, activeIndex, index, def.key, status);
    return { def, state: stepState };
  });
};

function resolveStepState(
  runState: EngineRunState,
  activeIndex: number,
  index: number,
  key: StepKey,
  status: EngineRunStatusDto | null,
): StepState {
  if (runState === 'complete') return 'done';
  if (runState === 'failed') {
    if (activeIndex === index) return 'error';
    if (activeIndex === -1) {
      return countForStep(key, status) > 0 ? 'done' : 'pending';
    }
    return index < activeIndex ? 'done' : 'pending';
  }
  if (runState === 'running') {
    if (activeIndex === index) return 'active';
    return index < activeIndex ? 'done' : 'pending';
  }
  return 'pending';
}

export const describeRun = (
  status: EngineRunStatusDto | null,
): RunDescription => {
  const state = status?.state ?? 'idle';
  if (state === 'running') {
    const sub =
      status?.phase === 'sourcing'
        ? '正在找企业…'
        : status?.phase === 'profiling'
          ? '正在调研企业…'
          : '正在写草稿…';
    return { label: '正在运行', sub, tone: 'running' };
  }
  if (state === 'complete') {
    const counts = status?.counts;
    return {
      label: '本轮已完成',
      sub: `发现 ${counts?.sourced ?? 0} · 调研 ${counts?.profiled ?? 0} · 草稿 ${counts?.drafted ?? 0}`,
      tone: 'complete',
    };
  }
  if (state === 'failed') {
    return { label: '运行失败', sub: '请点击左下角「立即运行」重试', tone: 'failed' };
  }
  return { label: '待命', sub: '点击左下角「立即运行」开始第一轮', tone: 'idle' };
};

export const nextRunLabel = (iso: string): string => {
  const date = new Date(iso);
  const now = new Date();
  const time = date.toLocaleTimeString('zh-CN', {
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
  const isToday = date.toDateString() === now.toDateString();
  return isToday ? `今天 ${time}` : `明天 ${time}`;
};

export type EventMeta = Readonly<{ icon: LucideIcon; color: string }>;

const EVENT_META: Readonly<Record<string, EventMeta>> = {
  run_started: { icon: Play, color: '#059669' },
  run_done: { icon: Flag, color: '#16a34a' },
  run_failed: { icon: XCircle, color: '#ef4444' },
  sourced: { icon: Search, color: '#3b82f6' },
  profiled: { icon: FileSearch, color: '#f59e0b' },
  drafted: { icon: PenLine, color: '#8b5cf6' },
  sent: { icon: Send, color: '#16a34a' },
  reply: { icon: CheckCircle2, color: '#16a34a' },
};

const DEFAULT_EVENT_META: EventMeta = { icon: Activity, color: '#9a9583' };

export const eventMetaFor = (item: ActivityItemDto): EventMeta =>
  EVENT_META[item.type] ?? DEFAULT_EVENT_META;
