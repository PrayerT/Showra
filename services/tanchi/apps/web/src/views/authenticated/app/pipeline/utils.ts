import { type ProspectDto } from '@/api/prospects/entities/response.entities';
import { TONIGHT_STAGES } from '@/utils/prospect-display';
import { isDueToday } from '@/utils/format';

export type CompanyGroup = Readonly<{
  key: string;
  name: string;
  contacts: ReadonlyArray<ProspectDto>;
}>;

export const needsTonight = (prospect: ProspectDto): boolean =>
  TONIGHT_STAGES.includes(prospect.stage) ||
  (prospect.stage === 'following-up' && isDueToday(prospect.nextFollowUpAt));

export const groupByCompany = (
  prospects: ReadonlyArray<ProspectDto>,
): ReadonlyArray<CompanyGroup> => {
  const byKey = prospects.reduce<Map<string, ProspectDto[]>>((map, prospect) => {
    const key = prospect.companyId ?? `name:${prospect.company}`;
    const list = map.get(key);
    if (list === undefined) {
      map.set(key, [prospect]);
    } else {
      list.push(prospect);
    }
    return map;
  }, new Map());

  return Array.from(byKey.entries()).map(([key, contacts]) => ({
    key,
    name: contacts[0]?.company || '未关联企业',
    contacts,
  }));
};
