import { useEffect, useRef, useState } from 'react';
import { BookOpen, Check, Sparkles } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { SelectNative } from '@/components/ui/select-native';
import { ChannelIcon } from '@/components/ChannelIcon';
import { type Stage } from '@/api/shared/enums';
import { type LeadDetailDto } from '@/api/prospects/entities/response.entities';
import { type SenderDto } from '@/api/senders/entities/response.entities';
import { CHANNEL_META } from '@/utils/prospect-display';
import { timelineDotColor } from '@/utils/format';
import useEditMessage from '../hooks/useEditMessage';
import {
  BODY_MAX_LENGTH,
  CLOSED_COPY,
  SUBJECT_MAX_LENGTH,
  isClosedStage,
  timeAgo,
} from '../utils';

type LeadConversationProps = Readonly<{
  lead: LeadDetailDto;
  senders: ReadonlyArray<SenderDto>;
  sending: boolean;
  onSend: (senderId: string | undefined) => void;
  onQualify: (stage: Stage) => void;
  onEdited: () => void;
}>;

const isPendingDraft = (lead: LeadDetailDto): boolean =>
  lead.message !== null &&
  (lead.message.status === 'draft' || lead.message.status === 'edited');

const isWaiting = (lead: LeadDetailDto): boolean =>
  (lead.stage === 'contacted' || lead.stage === 'following-up') &&
  !isPendingDraft(lead);

const LeadConversation = ({
  lead,
  senders,
  sending,
  onSend,
  onQualify,
  onEdited,
}: LeadConversationProps) => {
  const channel = CHANNEL_META[lead.channel];
  const isEmail = lead.channel === 'email';
  const closed = CLOSED_COPY[lead.stage];
  const multipleSenders = senders.length > 1;
  const message = lead.message;

  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(message?.body ?? '');
  const [subject, setSubject] = useState(message?.subject ?? '');
  const [senderId, setSenderId] = useState(senders[0]?.id ?? '');

  const bodyRef = useRef<HTMLTextAreaElement>(null);

  const { onFetch: save, isLoading: saving } = useEditMessage({
    onSaved: (result) => {
      setDraft(result.body);
      setSubject(result.subject ?? '');
      setEditing(false);
      onEdited();
    },
  });

  useEffect(() => {
    const element = bodyRef.current;
    if (element === null) return;
    element.style.height = 'auto';
    element.style.height = `${element.scrollHeight}px`;
  }, [editing, draft]);

  const chosenSenderId = multipleSenders ? senderId : undefined;
  const normalizedSubject = isEmail && subject.trim() !== '' ? subject : null;
  const dirty =
    message !== null &&
    (draft !== message.body || (isEmail && normalizedSubject !== message.subject));
  const canSave =
    draft.trim().length > 0 && draft.length <= BODY_MAX_LENGTH && dirty;

  const send = () => onSend(chosenSenderId);

  const saveEdit = () => {
    if (message === null) return;
    save({
      id: message.id,
      dto: { body: draft, ...(isEmail ? { subject: normalizedSubject } : {}) },
    });
  };

  const cancelEdit = () => {
    setDraft(message?.body ?? '');
    setSubject(message?.subject ?? '');
    setEditing(false);
  };

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="glass rounded-2xl p-[20px_22px]">
        <div className="mb-3.5 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
          会话
        </div>

        {lead.timeline.length > 0 && (
          <div className="mb-1.5 flex flex-col">
            {lead.timeline.map((event, index) => (
              <div key={index} className="flex gap-3 pb-3.5">
                <div className="flex flex-col items-center pt-[3px]">
                  <span
                    className="size-2 rounded-full"
                    style={{ background: timelineDotColor(event.kind) }}
                  />
                  <span className="mt-[3px] w-px flex-1 bg-black/8" />
                </div>
                <div className="min-w-0 flex-1">
                  <div className="text-[13.5px] text-[#17211b]">{event.title}</div>
                  <div className="mt-px text-xs text-[#92a095]">{timeAgo(event.at)}</div>
                </div>
                <span className="h-fit rounded-md border border-white/70 bg-white/55 px-[7px] py-0.5 text-[10.5px] text-[#92a095]">
                  {event.origin === 'auto' ? '自动' : '你'}
                </span>
              </div>
            ))}
          </div>
        )}

        {isPendingDraft(lead) && message && (
          <>
            <div className="my-[6px] mb-2.5 flex items-center gap-1.5 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
              <ChannelIcon channel={lead.channel} size={13} /> 草稿
              {message.status === 'edited' && (
                <span className="ml-1 rounded-md bg-brand-600/[0.14] px-1.5 py-px text-[10px] font-medium normal-case tracking-normal text-brand-700">
                  已编辑
                </span>
              )}
            </div>

            {editing ? (
              <>
                {isEmail && (
                  <input
                    value={subject}
                    onChange={(event) => setSubject(event.target.value)}
                    placeholder="主题"
                    maxLength={SUBJECT_MAX_LENGTH}
                    className="mb-2 w-full rounded-xl border border-brand-600 bg-white/60 p-[12px_16px] text-sm text-[#17211b] outline-none"
                    style={{ boxShadow: '0 0 0 3px rgba(5,150,105,0.16)' }}
                  />
                )}
                <textarea
                  ref={bodyRef}
                  autoFocus
                  value={draft}
                  onChange={(event) => setDraft(event.target.value)}
                  maxLength={BODY_MAX_LENGTH}
                  className="min-h-[168px] w-full resize-none overflow-hidden rounded-xl border border-brand-600 bg-white/60 p-[15px_16px] text-sm leading-relaxed text-[#17211b] outline-none"
                  style={{ boxShadow: '0 0 0 3px rgba(5,150,105,0.16)' }}
                />
                <div className="mt-2 flex items-center gap-1.5 text-xs text-[#92a095]">
                  <Sparkles size={12} className="shrink-0 text-brand-600" />
                  你的修改会教会 AI 什么有效——每次修改都会让后续草稿更精准。
                </div>
                <div className="mt-3.5 flex items-center gap-2.5">
                  <Button
                    className="h-[42px]"
                    isLoading={saving}
                    disabled={!canSave}
                    onClick={saveEdit}
                  >
                    保存
                  </Button>
                  <Button variant="outline" className="h-[42px]" onClick={cancelEdit}>
                    取消
                  </Button>
                </div>
              </>
            ) : (
              <>
                {isEmail && subject !== '' && (
                  <div
                    onClick={() => setEditing(true)}
                    className="mb-2 cursor-text truncate rounded-xl border border-white/70 bg-white/60 px-4 py-2.5 text-[13px] text-[#5d6b62]"
                  >
                    <span className="text-[#92a095]">主题：</span>
                    {subject}
                  </div>
                )}
                <div
                  onClick={() => setEditing(true)}
                  className="cursor-text whitespace-pre-wrap rounded-xl border border-white/70 bg-white/60 p-[15px_16px] text-sm leading-relaxed text-[#17211b]"
                >
                  {draft}
                </div>
                {message.catalogRef !== null && (
                  <div className="mt-3 flex items-center gap-2 rounded-xl border border-white/70 bg-white/60 px-4 py-2.5">
                    <BookOpen size={14} className="shrink-0 text-brand-600" />
                    <span className="text-[13px] text-[#92a095]">产品图册</span>
                    <a
                      href={message.catalogRef}
                      target="_blank"
                      rel="noreferrer"
                      className="truncate text-[13px] text-brand-600 hover:underline"
                    >
                      {message.catalogRef}
                    </a>
                  </div>
                )}
                {multipleSenders && isEmail && (
                  <div className="mt-3">
                    <SelectNative
                      value={senderId}
                      onChange={(event) => setSenderId(event.target.value)}
                    >
                      {senders.map((sender) => (
                        <option key={sender.id} value={sender.id}>
                          从 {sender.fromEmail} 发送
                        </option>
                      ))}
                    </SelectNative>
                  </div>
                )}
                <div className="mt-4 flex items-center gap-2.5">
                  <Button className="h-[42px]" isLoading={sending} onClick={send}>
                    {!sending && <Check size={16} />}
                    {isEmail ? '校验并发送' : '校验草稿'}
                  </Button>
                  <Button
                    variant="outline"
                    className="h-[42px]"
                    onClick={() => setEditing(true)}
                  >
                    编辑
                  </Button>
                </div>
                <div className="mt-2.5 text-xs text-[#92a095]">
                  {isEmail
                    ? '验证后自动发送'
                    : `请手动通过 ${channel.label} 发送`}
                </div>
              </>
            )}
          </>
        )}

        {lead.stage === 'identified' && lead.message === null && (
          <div className="text-[13.5px] leading-relaxed text-[#5d6b62]">
            档案已就绪，Agent 正在准备消息。
          </div>
        )}

        {isWaiting(lead) && (
          <div className="text-[13.5px] leading-relaxed text-[#5d6b62]">
            已发送，等待回复——若无回复，Agent 会起草跟进。
          </div>
        )}

        {lead.stage === 'replied' && (
          <>
            {lead.reply && (
              <div className="mb-4 rounded-[10px] border border-white/70 border-l-2 border-l-brand-500 bg-white/55 p-[13px_15px] text-[13.5px] leading-relaxed text-[#17211b]">
                {lead.reply}
              </div>
            )}
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => onQualify('meeting')}
                className="h-10 flex-1 cursor-pointer rounded-[9px] border border-brand-500/40 bg-brand-600/[0.14] text-[13px] font-medium text-brand-700"
              >
                正面
              </button>
              <button
                type="button"
                onClick={() => onQualify('not-interested')}
                className="h-10 flex-1 cursor-pointer rounded-[9px] border border-white/70 bg-white/55 text-[13px] text-[#5d6b62]"
              >
                负面
              </button>
              <button
                type="button"
                onClick={() => onQualify('snoozed')}
                className="h-10 flex-1 cursor-pointer rounded-[9px] border border-white/70 bg-white/55 text-[13px] text-[#5d6b62]"
              >
                稍后
              </button>
            </div>
          </>
        )}

        {isClosedStage(lead) && closed && (
          <>
            <div className="mb-1.5 text-[15px] font-medium text-[#17211b]">
              {closed.title}
            </div>
            <div className="text-[13.5px] leading-relaxed text-[#5d6b62]">
              {closed.note}
            </div>
          </>
        )}
      </div>
    </div>
  );
};

export default LeadConversation;
