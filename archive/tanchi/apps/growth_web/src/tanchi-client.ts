// tanchi 引擎 API 客户端（cookie 认证，credentials: include）。

export type Channel =
  | "email"
  | "linkedin"
  | "whatsapp"
  | "instagram"
  | "sms"
  | "call";

export type Stage =
  | "identified"
  | "contacted"
  | "following-up"
  | "replied"
  | "meeting"
  | "won"
  | "not-interested"
  | "snoozed";

export type Origin = "auto" | "manual";

export interface Prospect {
  id: string;
  firstName: string;
  lastName: string;
  company: string;
  channel: Channel;
  icp: string;
  marketId: string | null;
  market: string;
  hot: boolean;
  stage: Stage;
  origin: Origin;
  score: number | null;
  qualification: string | null;
  createdAt: string;
  nextFollowUpAt: string | null;
  snoozeUntil: string | null;
}

export interface ProspectFact {
  text: string;
  sourceUrl: string;
}

export interface ProspectAngle {
  rank: number;
  title: string;
  note: string;
  angleType: string | null;
  chosen: boolean;
}

export interface ProspectMessage {
  id: string;
  channel: Channel;
  subject: string | null;
  body: string;
  status: string;
  sentAt: string | null;
  catalogRef: string | null;
}

export interface LeadDetail {
  id: string;
  firstName: string;
  lastName: string;
  role: string | null;
  hot: boolean;
  icp: string;
  channel: Channel;
  stage: Stage;
  origin: Origin;
  company: { name: string; sector: string | null; size: string | null; hq: string | null };
  siteUrl: string | null;
  linkedinUrl: string | null;
  instagramUrl: string | null;
  email: string | null;
  emailStatus: "verified" | "guessed" | "none";
  phone: string | null;
  facts: ProspectFact[];
  sourcesCount: number;
  angles: ProspectAngle[];
  timeline: { kind: string; at: string; title: string; origin: Origin }[];
  message: ProspectMessage | null;
  reply: string | null;
  createdAt: string;
  nextFollowUpAt: string | null;
  snoozeUntil: string | null;
}

export interface Message {
  id: string;
  leadId: string;
  prospectName: string;
  company: string;
  channel: Channel;
  subject: string | null;
  body: string;
  status: "draft" | "edited" | "sent" | "skipped";
  sentAt: string | null;
  replyClassification: string | null;
  createdAt: string;
}

export interface SettingsIcp {
  id: string;
  name: string;
  archetype: string;
  description: string;
  perceivedValue: string;
  angle: string;
  goldenRule: string;
}

export interface SettingsMarket {
  id: string;
  name: string;
  country: string;
  region: string;
  outreachLanguage: string;
  companyProfile: string;
  followUp: { intervals: number[]; excludedWeekdays: number[] };
  leadsPerDay: number;
  runsPerDay: number;
  icps: SettingsIcp[];
}

export interface Settings {
  company: { name: string; website: string };
  resources: { productPageUrl: string; salesDeckUrl: string };
  product: {
    name: string;
    sellingPoints: string[];
    applicationScenarios: string[];
    parameters: { key: string; value: string }[];
    images: string[];
  };
  markets: SettingsMarket[];
}

export interface Session {
  user: { id: string; email: string; name: string | null };
  session: { activeOrganizationId?: string | null };
}

const API_BASE = import.meta.env.VITE_TANCHI_API_BASE_URL ?? "/api/v1";

export class TanchiApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "TanchiApiError";
    this.status = status;
  }
}

async function request<T>(
  path: string,
  init: { method?: string; body?: unknown } = {},
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    method: init.method ?? "GET",
    credentials: "include",
    headers: {
      Accept: "application/json",
      ...(init.body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: init.body === undefined ? undefined : JSON.stringify(init.body),
  });

  if (response.status === 401) {
    throw new TanchiApiError("登录已失效，请重新登录。", 401);
  }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    try {
      const text = await response.text();
      if (text) message = text.slice(0, 200);
    } catch {
      // ignore
    }
    throw new TanchiApiError(message, response.status);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function signIn(email: string, password: string): Promise<void> {
  await request<unknown>("/auth/sign-in/email", {
    method: "POST",
    body: { email, password },
  });
}

export async function signOut(): Promise<void> {
  try {
    await request<unknown>("/auth/sign-out", { method: "POST" });
  } catch {
    // 忽略登出失败，本地已清除。
  }
}

export async function getSession(): Promise<Session | null> {
  try {
    return await request<Session>("/me");
  } catch (error) {
    if (error instanceof TanchiApiError && error.status === 401) return null;
    throw error;
  }
}

export function getProspects(): Promise<Prospect[]> {
  return request<Prospect[]>("/prospects");
}

export function getProspect(id: string): Promise<LeadDetail> {
  return request<LeadDetail>(`/prospects/${id}`);
}

export function moveProspectStage(id: string, stage: Stage): Promise<Prospect> {
  return request<Prospect>(`/prospects/${id}`, {
    method: "PATCH",
    body: { stage, origin: "manual" },
  });
}

export function getMessages(): Promise<Message[]> {
  return request<Message[]>("/messages");
}

export function editMessage(id: string, subject: string, body: string): Promise<void> {
  return request<void>(`/messages/${id}`, {
    method: "PATCH",
    body: { subject, body },
  });
}

export function getSettings(): Promise<Settings> {
  return request<Settings>("/settings");
}

export type SettingsUpdate = Omit<Settings, "product">;

export function updateSettings(dto: SettingsUpdate): Promise<Settings> {
  return request<Settings>("/settings", { method: "PUT", body: dto });
}

export function runEngine(): Promise<{ queued: boolean }> {
  return request<{ queued: boolean }>("/engine/run", { method: "POST" });
}
