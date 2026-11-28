import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { createOneSenderAxios } from '@/api/api';
import { SenderErrors } from '@/api/senders/entities/errors';
import { type CreateSenderDto } from '@/api/senders/entities/request.entities';

type UseCreateSenderProps = Readonly<{ onCreated: () => void }>;

const useCreateSender = ({ onCreated }: UseCreateSenderProps) =>
  useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case SenderErrors.invalidFromEmail:
          toast.error('发件邮箱无效。');
          break;
        case SenderErrors.invalidHost:
          toast.error('Invalid SMTP/IMAP host.');
          break;
        case SenderErrors.invalidPort:
          toast.error('端口无效。');
          break;
        case SenderErrors.invalidSecret:
          toast.error('密码无效。');
          break;
        default:
          toast.error("Couldn't connect the mailbox, check the fields.");
      }
    },
    onSuccess: () => {
      onCreated();
      toast.success('邮箱已连接，测试通过后启用。');
    },
    promise: (dto: CreateSenderDto) => createOneSenderAxios(dto),
  });

export default useCreateSender;
