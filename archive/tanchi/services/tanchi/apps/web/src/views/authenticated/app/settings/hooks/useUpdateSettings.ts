import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { updateSettingsAxios } from '@/api/api';
import { SettingsErrors } from '@/api/settings/entities/errors';
import { type SettingsDto } from '@/api/settings/entities/settings.entities';

type UseUpdateSettingsProps = Readonly<{
  onSaved: (settings: SettingsDto) => void;
}>;

const useUpdateSettings = ({ onSaved }: UseUpdateSettingsProps) =>
  useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case SettingsErrors.invalidWebsite:
          toast.error('请输入有效的网站 URL。');
          break;
        case SettingsErrors.invalidLanguage:
          toast.error('外联语言无效。');
          break;
        case SettingsErrors.invalidResource:
          toast.error('资源 URL 无效。');
          break;
        case SettingsErrors.invalidFollowUp:
          toast.error('跟进节奏无效。');
          break;
        case SettingsErrors.invalidLeadsPerDay:
          toast.error('Leads per day must be between 1 and 200.');
          break;
        default:
          toast.error('部分字段无效，请检查。');
      }
    },
    onSuccess: ({ returnedData }) => {
      onSaved(returnedData);
      toast.success('设置已保存。');
    },
    promise: (dto: SettingsDto) => updateSettingsAxios(dto),
  });

export default useUpdateSettings;
