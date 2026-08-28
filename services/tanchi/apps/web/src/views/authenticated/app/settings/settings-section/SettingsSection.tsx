import { type ReactNode } from 'react';

type SettingsSectionProps = Readonly<{ title: string; children: ReactNode }>;

const SettingsSection = ({ title, children }: SettingsSectionProps) => (
  <div className="glass rounded-[18px] p-[22px_24px]">
    <div className="mb-4 text-[11px] uppercase tracking-[0.06em] text-[#9a9583]">{title}</div>
    {children}
  </div>
);

export default SettingsSection;
