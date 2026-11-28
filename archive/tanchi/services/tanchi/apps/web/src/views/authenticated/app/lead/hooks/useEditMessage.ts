import { toast } from 'sonner';
import { useAsyncEvent } from '@/hooks/useAsyncEvent';
import { editMessageAxios } from '@/api/api';
import { MessageErrors } from '@/api/messages/entities/errors';
import { type EditMessageDto } from '@/api/messages/entities/request.entities';
import { type EditMessageResultDto } from '@/api/messages/entities/response.entities';

type UseEditMessageProps = Readonly<{ onSaved: (result: EditMessageResultDto) => void }>;

type EditMessagePayload = Readonly<{ id: string; dto: EditMessageDto }>;

const useEditMessage = ({ onSaved }: UseEditMessageProps) =>
  useAsyncEvent({
    onError: ({ error }) => {
      switch (error.message) {
        case MessageErrors.notEditable:
          toast.error('This message was already sent — it can no longer be edited.');
          break;
        case MessageErrors.invalidBody:
          toast.error('消息正文不能为空。');
          break;
        case MessageErrors.invalidSubject:
          toast.error('主题过长。');
          break;
        case MessageErrors.inexistingMessage:
          toast.error('该消息已不存在。');
          break;
        default:
          toast.error("Couldn't save the message, please try again.");
      }
    },
    onSuccess: ({ returnedData }) => {
      onSaved(returnedData);
      toast.success('草稿已保存，你的修改会持续训练 AI。');
    },
    promise: ({ id, dto }: EditMessagePayload) => editMessageAxios(id, dto),
  });

export default useEditMessage;
