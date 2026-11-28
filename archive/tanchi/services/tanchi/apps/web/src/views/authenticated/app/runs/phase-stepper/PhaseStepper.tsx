import { Fragment } from 'react';
import {
  Check,
  FileSearch,
  Loader2,
  PenLine,
  Search,
  XCircle,
  type LucideIcon,
} from 'lucide-react';
import { cn } from '@/utils/lib/utils';
import type { EngineRunStatusDto } from '@/api/engine';
import {
  countForStep,
  stepsWithState,
  type StepKey,
  type StepState,
} from '../utils';

const STEP_ICONS: Readonly<Record<StepKey, LucideIcon>> = {
  sourcing: Search,
  profiling: FileSearch,
  drafting: PenLine,
};

type NodeProps = Readonly<{ state: StepState; icon: LucideIcon }>;

const Node = ({ state, icon: Icon }: NodeProps) => (
  <span
    className={cn(
      'flex size-[30px] items-center justify-center rounded-full border transition-colors',
      state === 'done' && 'border-brand-600 bg-brand-600 text-white',
      state === 'active' &&
        'border-brand-600 bg-brand-600/[0.12] text-brand-600 ring-4 ring-brand-600/15',
      state === 'error' && 'border-[#ef4444] bg-[#ef4444]/10 text-[#ef4444]',
      state === 'pending' && 'border-black/10 bg-black/[0.03] text-[#9a9583]',
    )}
  >
    {state === 'done' ? (
      <Check size={15} />
    ) : state === 'active' ? (
      <Loader2 size={15} className="animate-spin" />
    ) : state === 'error' ? (
      <XCircle size={15} />
    ) : (
      <Icon size={15} />
    )}
  </span>
);

type PhaseStepperProps = Readonly<{ status: EngineRunStatusDto | null }>;

const PhaseStepper = ({ status }: PhaseStepperProps) => {
  const steps = stepsWithState(status);
  return (
    <div className="flex items-start">
      {steps.map(({ def, state }, index) => {
        const Icon = STEP_ICONS[def.key];
        const count = countForStep(def.key, status);
        const prevDone = steps[index - 1]?.state === 'done';
        return (
          <Fragment key={def.key}>
            {index > 0 && (
              <div
                className={cn(
                  'mt-[14px] h-[2px] flex-1 rounded-full transition-colors',
                  prevDone ? 'bg-brand-600' : 'bg-black/[0.08]',
                )}
              />
            )}
            <div className="flex w-[92px] shrink-0 flex-col items-center gap-1.5">
              <Node state={state} icon={Icon} />
              <div className="text-[13px] font-medium text-[#1e1c17]">{def.label}</div>
              <div className="text-[12px] text-[#9a9583]">
                {count} {def.unit}
              </div>
            </div>
          </Fragment>
        );
      })}
    </div>
  );
};

export default PhaseStepper;
