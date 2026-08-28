import { useState } from 'react';
import { Check, Globe } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import { ChannelIcon, LinkedinGlyph } from '@/components/ChannelIcon';
import { type LeadDetailDto } from '@/api/prospects/entities/response.entities';
import { CHANNEL_META, STAGE_LABEL } from '@/utils/prospect-display';
import { fullName, initialsOf } from '@/utils/format';
import { cn } from '@/utils/lib/utils';
import { identityLine } from '../utils';
import { channelBadgeAction } from './utils';

type LeadSummaryProps = Readonly<{ lead: LeadDetailDto }>;

const LeadSummary = ({ lead }: LeadSummaryProps) => {
  const [scopeExpanded, setScopeExpanded] = useState(false);
  const channel = CHANNEL_META[lead.channel];
  const isEmail = lead.channel === 'email';
  const hasRegistry = lead.company.creditCode !== null;
  const badgeAction = channelBadgeAction(lead);
  const badgeBaseClass =
    'flex h-[30px] items-center gap-1.5 rounded-lg border border-white/70 bg-white/55 px-3';
  const badgeInner = (
    <>
      <ChannelIcon channel={lead.channel} size={14} style={{ color: channel.color }} />
      <span className="text-[13px] font-medium text-[#1e1c17]">{channel.label}</span>
    </>
  );

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="glass rounded-2xl p-[20px_22px]">
        <div className="flex items-start gap-3.5">
          <div className="flex size-[46px] items-center justify-center rounded-[13px] bg-brand-600/[0.14] text-[15px] font-medium text-brand-700">
            {initialsOf(lead.firstName, lead.lastName)}
          </div>
          <div className="min-w-0 flex-1">
            <div className="text-[19px] font-medium tracking-tighter text-[#17211b]">
              {fullName(lead.firstName, lead.lastName)}
            </div>
            <div className="mt-0.5 text-[13px] text-[#5d6b62]">
              {lead.role ? `${lead.role} · ` : ''}
              {lead.company.name}
            </div>
            {identityLine(lead) && (
              <div className="mt-1 text-xs leading-snug text-[#92a095]">{identityLine(lead)}</div>
            )}
          </div>
        </div>
        <div className="mt-[15px] flex flex-wrap items-center gap-2">
          <Tooltip>
            <TooltipTrigger asChild>
              {badgeAction.href !== null ? (
                <a
                  href={badgeAction.href}
                  target="_blank"
                  rel="noopener noreferrer"
                  className={cn(
                    badgeBaseClass,
                    'cursor-pointer no-underline transition-colors hover:bg-black/10',
                  )}
                >
                  {badgeInner}
                </a>
              ) : (
                <span className={badgeBaseClass}>{badgeInner}</span>
              )}
            </TooltipTrigger>
            <TooltipContent>{badgeAction.tooltip}</TooltipContent>
          </Tooltip>
          <span
            className="flex h-[30px] items-center rounded-lg px-[11px] text-xs font-medium"
            style={{
              background: isEmail ? 'rgba(5,150,105,0.14)' : 'rgba(217,119,6,0.14)',
              color: isEmail ? '#047857' : '#b45309',
            }}
          >
            {isEmail ? '自动发送' : '手动发送'}
          </span>
          {lead.hot && (
            <Badge>
              <span className="size-1.5 rounded-full bg-brand-500" /> 活跃信号
            </Badge>
          )}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-2">
          {lead.siteUrl && (
            <a
              href={lead.siteUrl}
              target="_blank"
              rel="noopener"
              className="flex items-center gap-1.5 rounded-md border border-white/70 bg-white/55 px-2 py-1 text-xs text-[#5d6b62] no-underline"
            >
              <Globe size={13} /> 官网
            </a>
          )}
          {lead.linkedinUrl && (
            <a
              href={lead.linkedinUrl}
              target="_blank"
              rel="noopener"
              className="flex items-center gap-1.5 rounded-md border border-white/70 bg-white/55 px-2 py-1 text-xs text-[#5d6b62] no-underline"
            >
              <LinkedinGlyph size={13} /> LinkedIn
            </a>
          )}
          <span className="whitespace-nowrap rounded-md border border-white/70 bg-white/55 px-2 py-1 text-xs text-[#92a095]">
            {lead.icp}
          </span>
          <span className="ml-auto whitespace-nowrap text-[11.5px] text-[#92a095]">
            {STAGE_LABEL[lead.stage]}
          </span>
        </div>
      </div>

      {hasRegistry && (
        <div className="glass rounded-2xl p-[20px_22px]">
          <div className="mb-3 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
            工商信息
          </div>
          <div className="flex flex-col gap-2.5">
            <div className="flex items-start gap-3">
              <span className="w-16 shrink-0 text-[12px] text-[#92a095]">信用代码</span>
              <span className="font-mono text-[13px] leading-relaxed text-[#17211b]">
                {lead.company.creditCode}
              </span>
            </div>
            {lead.company.businessStatus !== null && lead.company.businessStatus !== '' && (
              <div className="flex items-center gap-3">
                <span className="w-16 shrink-0 text-[12px] text-[#92a095]">经营状态</span>
                <span className="text-[13px] text-[#15803d]">{lead.company.businessStatus}</span>
              </div>
            )}
            {lead.company.industry !== null && lead.company.industry !== '' && (
              <div className="flex items-center gap-3">
                <span className="w-16 shrink-0 text-[12px] text-[#92a095]">行业</span>
                <span className="text-[13px] text-[#17211b]">{lead.company.industry}</span>
              </div>
            )}
            {lead.company.registeredAddress !== null &&
              lead.company.registeredAddress !== '' && (
                <div className="flex items-start gap-3">
                  <span className="w-16 shrink-0 text-[12px] text-[#92a095]">注册地址</span>
                  <span className="text-[13px] leading-relaxed text-[#5d6b62]">
                    {lead.company.registeredAddress}
                  </span>
                </div>
              )}
            {lead.company.businessScope !== null && lead.company.businessScope !== '' && (
              <div className="flex items-start gap-3">
                <span className="w-16 shrink-0 text-[12px] text-[#92a095]">经营范围</span>
                <div className="min-w-0 flex-1">
                  <p
                    className={cn(
                      'text-[13px] leading-relaxed text-[#5d6b62]',
                      !scopeExpanded && 'line-clamp-2',
                    )}
                  >
                    {lead.company.businessScope}
                  </p>
                  {(lead.company.businessScope ?? '').length > 60 && (
                    <button
                      type="button"
                      onClick={() => setScopeExpanded((value) => !value)}
                      className="mt-1 text-xs text-brand-600 hover:underline"
                    >
                      {scopeExpanded ? '收起' : '展开'}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      <div className="glass rounded-2xl p-[20px_22px]">
        <div className="mb-3 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
          情报
        </div>
        {lead.facts.length > 0 ? (
          <>
            <div className="mb-3.5 flex flex-col gap-2">
              {lead.facts.map((fact) => (
                <div key={fact.text} className="flex items-start justify-between gap-3">
                  <span className="text-[13px] text-[#17211b]">{fact.text}</span>
                  {fact.sourceUrl && (
                    <a
                      href={fact.sourceUrl}
                      target="_blank"
                      rel="noopener"
                      className="shrink-0 text-xs text-brand-600 no-underline"
                    >
                      来源
                    </a>
                  )}
                </div>
              ))}
            </div>
            <div className="flex items-center gap-1.5 text-[13px] text-[#15803d]">
              <Check size={15} /> {lead.sourcesCount} 条已验证来源
            </div>
          </>
        ) : (
          <div className="text-[13px] text-[#92a095]">还没有收集到情报。</div>
        )}
      </div>

      {lead.angles.length > 0 && (
        <div className="glass rounded-2xl p-[20px_22px]">
          <div className="mb-3 text-[11px] uppercase tracking-[0.06em] text-[#92a095]">
            候选角度
          </div>
          <div className="flex flex-col gap-2">
            {lead.angles.map((angle) => (
              <div
                key={angle.rank}
                className="flex items-center gap-3 rounded-[10px] border px-[13px] py-[11px]"
                style={{
                  background: angle.chosen ? 'rgba(5,150,105,0.14)' : 'rgba(255,255,255,0.5)',
                  borderColor: angle.chosen ? 'rgba(16,185,129,0.4)' : 'rgba(255,255,255,0.7)',
                }}
              >
                <span className="w-3.5 text-xs" style={{ color: angle.chosen ? '#059669' : '#92a095' }}>
                  {angle.rank}
                </span>
                <div className="flex-1">
                  <div className="text-[13.5px]" style={{ color: angle.chosen ? '#17211b' : '#5d6b62' }}>
                    {angle.title}
                  </div>
                  <div className="mt-px text-xs text-[#92a095]">{angle.note}</div>
                </div>
                {angle.chosen && <Badge>已选定</Badge>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};

export default LeadSummary;
