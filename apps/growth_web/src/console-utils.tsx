import { CircleAlert, Database, RefreshCw } from "lucide-react";
import { type ReactNode } from "react";

import { type BudgetStatusView, type GrowthMandate, type ProspectJourney } from "./api";

export type ResourceState<T> =
  | { kind: "loading" }
  | { kind: "ready"; data: T }
  | { kind: "error"; message: string };

export const statusLabels: Record<string, string> = {
  ACTIVE: "运行中",
  ACCEPTED: "处理中",
  BLOCKED: "已阻断",
  CANCELLED: "已取消",
  CHANNEL_READY: "渠道已就绪",
  CLOSED_NOT_CONVERTED: "未成交关闭",
  CLOSED_NO_RESPONSE: "无响应关闭",
  COMPLETED: "已完成",
  CONVERTED: "已转化",
  DEGRADED: "运行受限",
  DELIVERY_FAILED: "发送失败",
  DELIVERY_READY: "可以发送",
  DISCOVERED: "已发现",
  DO_NOT_CONTACT: "禁止联系",
  DRAFT: "草案",
  ELIGIBLE: "已达标",
  ENGAGED: "已互动",
  ENRICHING: "正在补充信息",
  EVALUATING: "评估中",
  EXCLUDED: "已排除",
  FAILED: "失败",
  HANDOFF: "已转人工",
  INCONCLUSIVE: "信息不足",
  INVALIDATED: "已失效",
  ITERATE: "调整策略",
  ITERATING: "调整策略中",
  NOT_READY: "未就绪",
  NOOP: "无进展",
  OPEN: "待处理",
  PAGE_READY: "页面就绪",
  PAUSED: "已暂停",
  PLANNED: "已规划",
  PROMOTED: "已推广",
  PROMOTE: "开始推广",
  PROGRESSED: "有进展",
  QUEUED: "排队中",
  READY: "就绪",
  RAMPING: "推广中",
  REVIEW: "待复核",
  REVIEW_REQUIRED: "待补充",
  RESOLVED: "已解决",
  RUNNING: "执行中",
  SCREENING: "正在筛选",
  SENT: "已发送",
  SKIPPED: "已跳过",
  STOPPED: "已停止",
  STOP: "停止",
  SUCCEEDED: "成功",
  SUPPRESSED: "已停止联系",
  THROTTLED: "已节流",
  RETIRED: "已退休",
};

export const handoffTypeLabels: Record<string, string> = {
  ACCOUNT_REVIEW: "企业信息核实",
  DATA_REVIEW: "数据核实",
  GRADUATION_REVIEW: "推广复核",
  INQUIRY: "客户询价",
  POLICY_REVIEW: "策略核实",
  REPLY: "客户回复",
  SALES_OPPORTUNITY: "销售机会",
  SAMPLE_REQUEST: "索样请求",
  TECHNICAL_REVIEW: "技术核实",
};

export function labelStatus(value?: string | null): string {
  if (!value) return "未确认";
  return statusLabels[value] ?? value;
}

export function formatTime(value?: string | null): string {
  if (!value) return "尚未记录";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "时间格式不可识别";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Shanghai",
  }).format(parsed);
}

export function formatShortTime(value?: string | null): string {
  if (!value) return "尚未记录";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "时间格式不可识别";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Shanghai",
  }).format(parsed);
}

export function formatMoney(value?: string | null): string {
  if (value == null || value === "") return "未配置";
  const amount = Number(value);
  return Number.isFinite(amount)
    ? new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(amount)
    : value;
}

export function StatePanel({
  kind,
  title,
  message,
  onRetry,
}: {
  kind: "loading" | "error" | "empty";
  title: string;
  message: string;
  onRetry?: () => void;
}) {
  const Icon = kind === "loading" ? RefreshCw : kind === "error" ? CircleAlert : Database;
  return (
    <section
      className={`state-panel ${kind}`}
      role={kind === "error" ? "alert" : "status"}
      aria-live={kind === "error" ? "assertive" : "polite"}
    >
      <Icon className={kind === "loading" ? "spinning" : undefined} size={22} aria-hidden="true" />
      <div>
        <strong>{title}</strong>
        <p>{message}</p>
      </div>
      {onRetry && (
        <button type="button" className="secondary-button" onClick={onRetry}>
          重新读取
        </button>
      )}
    </section>
  );
}

export function journeyFunnel(journeys: ProspectJourney[]) {
  const atOrAfterChannel = new Set([
    "CHANNEL_READY",
    "PAGE_READY",
    "DELIVERY_READY",
    "SENT",
    "ENGAGED",
    "HANDOFF",
    "CONVERTED",
    "CLOSED_NO_RESPONSE",
    "CLOSED_NOT_CONVERTED",
    "DO_NOT_CONTACT",
  ]);
  const sent = new Set([
    "SENT",
    "ENGAGED",
    "HANDOFF",
    "CONVERTED",
    "CLOSED_NO_RESPONSE",
    "CLOSED_NOT_CONVERTED",
    "DO_NOT_CONTACT",
  ]);
  return [
    { label: "发现企业", value: journeys.length },
    {
      label: "验证通过",
      value: journeys.filter((journey) => journey.account_gate_status === "PASS").length,
    },
    {
      label: "渠道就绪",
      value: journeys.filter((journey) => atOrAfterChannel.has(journey.status)).length,
    },
    {
      label: "专属页面",
      value: journeys.filter((journey) => journey.personalized_page_version_id !== null).length,
    },
    { label: "已触达", value: journeys.filter((journey) => sent.has(journey.status)).length },
    {
      label: "客户回应",
      value: journeys.filter((journey) => journey.latest_engagement_event_id !== null).length,
    },
    { label: "转人工", value: journeys.filter((journey) => journey.handoff_id !== null).length },
  ];
}

export const budgetPeriodLabels: Record<string, string> = {
  RESEARCH_ONLY: "仅研究阶段",
  LIVE_SHADOW_RESEARCH: "仅研究阶段",
  MANDATE: "授权周期",
};

export function budgetPeriodLabel(value?: string | null): string {
  if (!value) return "未配置";
  return budgetPeriodLabels[value] ?? value;
}

const researchBudgetPeriods = new Set(["RESEARCH_ONLY", "LIVE_SHADOW_RESEARCH"]);

export function isResearchOnlyBudget(budget: BudgetStatusView): boolean {
  return (
    budget.budget_state === "OK" &&
    (researchBudgetPeriods.has(budget.budget_period ?? "") ||
      (budget.total_budget !== null && Number(budget.total_budget) === 0))
  );
}

export type BudgetTone = "ok" | "exhausted" | "empty" | "research";

export function budgetPresentation(budget: BudgetStatusView): {
  label: string;
  tone: BudgetTone;
  note: string;
} {
  if (budget.budget_state === "NO_MANDATE") {
    return {
      label: "未激活授权",
      tone: "empty",
      note: "尚未激活授权；激活后这里展示预算占用与耗尽信号。",
    };
  }
  if (budget.budget_state === "EXHAUSTED") {
    return {
      label: "预算已耗尽",
      tone: "exhausted",
      note: "预留已达授权上限：确定性决策将建议暂停，直到预算释放或上调。",
    };
  }
  if (isResearchOnlyBudget(budget)) {
    return {
      label: "研究阶段 · 无外发预算",
      tone: "research",
      note: "授权已激活，仅做研究，不触达客户、不产生外发预算。",
    };
  }
  return { label: "预算充足", tone: "ok", note: "" };
}

export function statusTone(value?: string | null): string {
  if (!value) return "neutral";
  if (
    [
      "ACTIVE",
      "READY",
      "RUNNING",
      "COMPLETED",
      "SUCCEEDED",
      "CONVERTED",
      "PROMOTED",
      "PROMOTE",
      "RAMPING",
      "RESOLVED",
      "PASS",
    ].includes(value)
  ) {
    return "success";
  }
  if (
    [
      "REVIEW",
      "REVIEW_REQUIRED",
      "OPEN",
      "PAUSED",
      "DEFER",
      "EVALUATING",
      "INCONCLUSIVE",
      "ITERATING",
      "ITERATE",
      "THROTTLED",
      "UNKNOWN",
    ].includes(value)
  ) {
    return "warning";
  }
  if (
    [
      "BLOCKED",
      "DEGRADED",
      "DELIVERY_FAILED",
      "DO_NOT_CONTACT",
      "EXCLUDED",
      "FAILED",
      "FAIL",
      "INVALIDATED",
      "STOP",
      "SUPPRESSED",
    ].includes(value)
  ) {
    return "danger";
  }
  return "neutral";
}

export function StatusBadge({ value }: { value?: string | null }) {
  return <span className={`status-badge ${statusTone(value)}`}>{labelStatus(value)}</span>;
}

export function ChipList({ items, empty = "未配置" }: { items?: string[] | null; empty?: string }) {
  if (!items?.length) return <span className="muted-value">{empty}</span>;
  return (
    <span className="chip-list">
      {items.map((item) => (
        <span className="data-chip" key={item}>
          {item}
        </span>
      ))}
    </span>
  );
}

export function SectionHeading({
  id,
  kicker,
  title,
  aside,
}: {
  id?: string;
  kicker: string;
  title: string;
  aside?: ReactNode;
}) {
  return (
    <div className="section-heading">
      <div>
        <p className="section-kicker">{kicker}</p>
        <h2 id={id}>{title}</h2>
      </div>
      {aside}
    </div>
  );
}

export function currentMandate(
  mandates: GrowthMandate[],
  executionMode?: GrowthMandate["execution_mode"],
): GrowthMandate | null {
  const scoped = executionMode
    ? mandates.filter((mandate) => mandate.execution_mode === executionMode)
    : mandates;
  return (
    scoped.find((mandate) => mandate.status === "ACTIVE") ??
    scoped.find((mandate) => mandate.status === "PAUSED") ??
    scoped[0] ??
    null
  );
}

export function latestMandate(
  mandates: GrowthMandate[],
  executionMode: GrowthMandate["execution_mode"],
  status: string,
): GrowthMandate | null {
  return (
    mandates
      .filter((mandate) => mandate.execution_mode === executionMode && mandate.status === status)
      .sort((left, right) => right.version - left.version)[0] ?? null
  );
}

export function isReadOnlyLiveResearchMandate(mandate: GrowthMandate): boolean {
  const scope = mandate.portfolio_scope;
  return (
    mandate.execution_mode === "LIVE" &&
    mandate.status === "DRAFT" &&
    scope.research_only === true &&
    scope.customer_side_effects === false &&
    scope.source_fetch === false &&
    scope.page_publish === false &&
    Array.isArray(mandate.allowed_product_ids) &&
    mandate.allowed_product_ids.length > 0 &&
    mandate.allowed_product_ids.length <= 50 &&
    mandate.allowed_regions.length > 0 &&
    mandate.allowed_account_types.length > 0 &&
    mandate.allowed_channels.length === 0 &&
    mandate.daily_delivery_limit === 0 &&
    mandate.max_followups === 0 &&
    Number(mandate.experiment_budget_cap) === 0 &&
    Number(mandate.program_budget_cap) === 0 &&
    mandate.max_active_experiments === 0 &&
    mandate.max_active_programs === 0 &&
    mandate.allow_auto_create_experiment === false &&
    mandate.allow_auto_promote === false
  );
}

export function idempotencyKey(prefix: string): string {
  const entropy = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  return `growth-web:${prefix}:${entropy}`.slice(0, 128);
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "服务暂时不可用，请稍后再试。";
}
