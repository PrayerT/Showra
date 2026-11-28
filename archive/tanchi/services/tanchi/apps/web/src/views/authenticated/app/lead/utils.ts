import { type LeadDetailDto } from '@/api/prospects/entities/response.entities';
import { ageLabel } from '@/utils/format';

export const SUBJECT_MAX_LENGTH = 500;

export const BODY_MAX_LENGTH = 20000;

export const identityLine = (lead: LeadDetailDto): string =>
  [lead.company.size, lead.company.sector, lead.company.hq]
    .filter((value): value is string => value !== null)
    .join(' · ');

export const timeAgo = (iso: string): string =>
  ageLabel(iso) === 'today' ? 'today' : `${ageLabel(iso)} ago`;

export const isReviewStage = (lead: LeadDetailDto): boolean =>
  lead.stage === 'contacted' || lead.stage === 'following-up';

export const isClosedStage = (lead: LeadDetailDto): boolean =>
  lead.stage === 'meeting' ||
  lead.stage === 'won' ||
  lead.stage === 'not-interested' ||
  lead.stage === 'snoozed';

export const CLOSED_COPY: Readonly<Record<string, Readonly<{ title: string; note: string }>>> = {
  meeting: { title: '即将会面', note: 'Next step: prepare the meeting.' },
  won: { title: '成交', note: 'Next step: hand off to the onboarding team.' },
  'not-interested': {
    title: '企业不感兴趣',
    note: "No action needed. The agent won't write again.",
  },
  snoozed: { title: '暂缓', note: '稍后可重新启用。' },
};
