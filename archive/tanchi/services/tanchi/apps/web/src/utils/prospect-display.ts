import { type Channel, type Stage } from '@/api/shared/enums';

export const STAGE_LABEL: Readonly<Record<Stage, string>> = {
  identified: '已识别',
  contacted: '已联系',
  'following-up': '跟进中',
  replied: '已回复',
  meeting: '会面',
  won: '成交',
  'not-interested': '不感兴趣',
  snoozed: '暂缓',
};

export const BOARD_STAGES: ReadonlyArray<Stage> = [
  'identified',
  'contacted',
  'following-up',
  'replied',
  'meeting',
  'won',
];

export const SIDE_STAGES: ReadonlyArray<Stage> = ['not-interested', 'snoozed'];

export const ALL_STAGES: ReadonlyArray<Stage> = [...BOARD_STAGES, ...SIDE_STAGES];

export const EMPTY_HINT: Readonly<Record<Stage, string>> = {
  identified: '这里没有企业',
  contacted: '尚未发送',
  'following-up': '无跟进中',
  replied: '暂无回复',
  meeting: '暂无会面',
  won: '尚未成交',
  'not-interested': '这里没人',
  snoozed: '暂无暂缓',
};

export const CHANNEL_META: Readonly<
  Record<Channel, Readonly<{ label: string; color: string; auto: boolean }>>
> = {
  email: { label: '邮箱', color: '#059669', auto: true },
  linkedin: { label: 'LinkedIn', color: '#0ea5e9', auto: false },
  whatsapp: { label: 'WhatsApp', color: '#16a34a', auto: false },
  instagram: { label: 'Instagram', color: '#e4405f', auto: false },
  sms: { label: 'SMS', color: '#0d9488', auto: false },
  call: { label: '电话', color: '#d97706', auto: false },
};

export const TONIGHT_STAGES: ReadonlyArray<Stage> = [
  'contacted',
  'replied',
];
