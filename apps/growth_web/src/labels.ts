export const stageLabels: Record<string, string> = {
  identified: "已识别",
  contacted: "已联系",
  "following-up": "跟进中",
  replied: "已回复",
  meeting: "会面",
  won: "成交",
  "not-interested": "不感兴趣",
  snoozed: "暂缓",
};

export const channelLabels: Record<string, string> = {
  email: "邮件",
  linkedin: "LinkedIn",
  whatsapp: "WhatsApp",
  instagram: "Instagram",
  sms: "短信",
  call: "电话",
};

export function fullName(first: string, last: string): string {
  return [first, last].filter(Boolean).join(" ") || "—";
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
