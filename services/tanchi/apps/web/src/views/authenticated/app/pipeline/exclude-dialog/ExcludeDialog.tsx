import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { Building2, User } from 'lucide-react';
import { Modal } from '@/components/ui/modal';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { cn } from '@/utils/lib/utils';
import { type ExclusionScope } from '@/api/shared/enums';
import { type ExcludeProspectDto } from '@/api/prospects/entities/request.entities';
import useDeleteProspect from '../hooks/useDeleteProspect';
import {
  DEFAULT_EXCLUDE_VALUES,
  excludeSchema,
  REASON_MAX_LENGTH,
  type ExcludeFormValues,
} from './utils';

type ExcludeDialogProps = Readonly<{
  open: boolean;
  onClose: () => void;
  prospectId: string;
  name: string;
  company: string;
  onExcluded: () => void;
}>;

const OPTIONS: ReadonlyArray<{ value: ExclusionScope; icon: typeof User; label: string }> = [
  { value: 'person', icon: User, label: '排除此人' },
  { value: 'company', icon: Building2, label: '排除整家公司' },
];

const ExcludeDialog = ({
  open,
  onClose,
  prospectId,
  name,
  company,
  onExcluded,
}: ExcludeDialogProps) => {
  const form = useForm<ExcludeFormValues>({
    resolver: zodResolver(excludeSchema),
    mode: 'onChange',
    defaultValues: DEFAULT_EXCLUDE_VALUES,
  });

  const { onFetch: exclude, isLoading: excluding } = useDeleteProspect({
    onExcluded: () => {
      form.reset(DEFAULT_EXCLUDE_VALUES);
      onExcluded();
    },
  });

  const scope = useWatch({ control: form.control, name: 'scope' });
  const reason = useWatch({ control: form.control, name: 'reason' });
  const reasonLength = reason?.length ?? 0;

  const submit = (values: ExcludeFormValues) => {
    const dto: ExcludeProspectDto = {
      scope: values.scope,
      ...(values.reason.trim().length > 0 ? { reason: values.reason.trim() } : {}),
    };
    exclude({ id: prospectId, dto });
  };

  const optionHint =
    scope === 'company'
      ? `把 ${company} 的所有联系人从看板中移除。`
      : `${name} 将不再被发现或联系。`;

  return (
    <Modal open={open} onClose={onClose} title={`排除 ${name}`}>
      <form onSubmit={form.handleSubmit(submit)} className="flex flex-col gap-4">
        <div className="grid grid-cols-1 gap-2">
          {OPTIONS.map(({ value, icon: Icon, label }) => (
            <button
              key={value}
              type="button"
              onClick={() => form.setValue('scope', value, { shouldValidate: true })}
              className={cn(
                'flex items-center gap-3 rounded-[12px] border px-3.5 py-3 text-left transition-colors',
                scope === value
                  ? 'border-brand-500/60 bg-brand-600/[0.12]'
                  : 'border-white/70 bg-white/45 hover:bg-white/70',
              )}
            >
              <Icon
                size={17}
                className={scope === value ? 'text-brand-600' : 'text-glass-dim'}
              />
              <span
                className={cn(
                  'text-[13px] font-medium',
                  scope === value ? 'text-[#1e1c17]' : 'text-[#6b6757]',
                )}
              >
                {label}
              </span>
            </button>
          ))}
        </div>

        <p className="text-xs leading-relaxed text-[#9a9583]">{optionHint}</p>

        <div className="flex flex-col gap-1.5">
          <Textarea
            rows={3}
            placeholder="原因？（公司太大、时机不对、画像不符…）"
            {...form.register('reason')}
          />
          <div className="flex items-center justify-between gap-3 px-0.5">
            <span className="text-xs text-danger">
              {form.formState.errors.reason?.message}
            </span>
            <span
              className={cn(
                'shrink-0 text-xs tabular-nums text-[#9a9583]',
                reasonLength > REASON_MAX_LENGTH && 'text-danger',
              )}
            >
              {reasonLength}/{REASON_MAX_LENGTH}
            </span>
          </div>
        </div>

        <p className="text-xs leading-relaxed text-[#9a9583]">
          AI 将不再推荐他们。可随时在「排除」页恢复。
        </p>

        <div className="flex items-center justify-end gap-2.5">
          <Button type="button" variant="ghost" onClick={onClose}>
            取消
          </Button>
          <Button
            type="submit"
            variant="destructive"
            isLoading={excluding}
            disabled={!form.formState.isValid}
          >
            排除
          </Button>
        </div>
      </form>
    </Modal>
  );
};

export default ExcludeDialog;
