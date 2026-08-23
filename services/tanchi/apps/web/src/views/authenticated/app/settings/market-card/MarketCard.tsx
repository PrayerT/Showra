import { type ReactNode, useState } from 'react';
import { type Control, useWatch } from 'react-hook-form';
import { ChevronDown, ChevronRight, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { SelectNative } from '@/components/ui/select-native';
import {
  FormControl,
  FormField,
  FormItem,
  FormMessage,
} from '@/components/ui/form';
import IcpEditor from '../icp-editor/IcpEditor';
import { type SettingsFormValues } from '../utils';

type MarketCardProps = Readonly<{
  control: Control<SettingsFormValues>;
  index: number;
  canRemove: boolean;
  onRemove: () => void;
}>;

const FieldLabel = ({ children }: Readonly<{ children: ReactNode }>) => (
  <div className="mb-2 text-[11px] uppercase tracking-[0.06em] text-[#9a9583]">{children}</div>
);

const RUNS_PER_DAY = [1, 2, 3, 4] as const;

const runTimesLabel = (runs: number): string => {
  const times: Readonly<Record<number, string>> = {
    1: '09:00',
    2: '09:00、15:00',
    3: '08:00、14:00、20:00',
    4: '08:00、12:00、16:00、20:00',
  };
  return times[runs] ?? '';
};

const MarketCard = ({ control, index, canRemove, onRemove }: MarketCardProps) => {
  const [expanded, setExpanded] = useState(true);
  const name = useWatch({ control, name: `markets.${index}.name` });
  const runsPerDay = useWatch({ control, name: `markets.${index}.runsPerDay` });

  return (
    <div className="rounded-[18px] border border-black/[0.07] bg-[#ffffff]">
      <div className="flex items-center gap-2.5 px-5 py-4">
        <button
          type="button"
          onClick={() => setExpanded((previous) => !previous)}
          className="flex size-7 shrink-0 items-center justify-center rounded-md text-[#6b6757] hover:bg-black/5"
          aria-label={expanded ? '收起市场' : '展开市场'}
        >
          {expanded ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
        </button>
        <FormField
          control={control}
          name={`markets.${index}.name`}
          render={({ field }) => (
            <FormItem className="flex-1">
              <FormControl>
                <Input className="h-[38px] font-medium" placeholder="市场名称" {...field} />
              </FormControl>
            </FormItem>
          )}
        />
        {canRemove && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-8 shrink-0"
            onClick={onRemove}
            aria-label="删除市场"
          >
            <Trash2 size={16} />
          </Button>
        )}
      </div>

      {expanded && (
        <div className="flex flex-col gap-5 border-t border-black/[0.07] px-5 py-5">
          <div className="grid grid-cols-2 gap-5">
            <div>
              <FieldLabel>地区范围</FieldLabel>
              <FormField
                control={control}
                name={`markets.${index}.region`}
                render={({ field }) => (
                  <FormItem>
                    <FormControl>
                      <Input
                        className="h-11 max-w-xs"
                        placeholder="如 江苏、长三角、全国"
                        {...field}
                      />
                    </FormControl>
                    <FormMessage />
                  </FormItem>
                )}
              />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <FieldLabel>每天企业数</FieldLabel>
                <FormField
                  control={control}
                  name={`markets.${index}.leadsPerDay`}
                  render={({ field }) => (
                    <FormItem>
                      <FormControl>
                        <Input
                          type="number"
                          min={1}
                          max={200}
                          className="h-11"
                          value={field.value}
                          onChange={(event) => field.onChange(event.target.valueAsNumber)}
                        />
                      </FormControl>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              </div>
              <div>
                <FieldLabel>每天运行次数</FieldLabel>
                <FormField
                  control={control}
                  name={`markets.${index}.runsPerDay`}
                  render={({ field }) => (
                    <FormItem>
                      <FormControl>
                        <SelectNative
                          className="h-11"
                          value={String(field.value)}
                          onChange={(event) => field.onChange(Number(event.target.value))}
                        >
                          {RUNS_PER_DAY.map((n) => (
                            <option key={n} value={n}>
                              {n} 次
                            </option>
                          ))}
                        </SelectNative>
                      </FormControl>
                      <p className="mt-1.5 text-xs text-[#9a9583]">
                        {runTimesLabel(Number(runsPerDay ?? 1))}
                      </p>
                      <FormMessage />
                    </FormItem>
                  )}
                />
              </div>
            </div>
          </div>

          <div>
            <FieldLabel>目标客户{name === '' ? '' : ` — ${name}`}</FieldLabel>
            <IcpEditor control={control} marketIndex={index} />
          </div>
        </div>
      )}
    </div>
  );
};

export default MarketCard;
