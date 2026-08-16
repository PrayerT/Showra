import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BellRing,
  Bot,
  Boxes,
  Building2,
  BriefcaseBusiness,
  CheckCircle2,
  ChevronRight,
  CircleAlert,
  Clock3,
  Database,
  Eye,
  EyeOff,
  ExternalLink,
  Factory,
  FileCheck2,
  FilePlus2,
  History,
  Layers3,
  LayoutDashboard,
  LockKeyhole,
  LogOut,
  MailCheck,
  MessageSquareMore,
  PauseCircle,
  RefreshCw,
  Route,
  ShieldCheck,
  Sparkles,
  Target,
  UserRound,
  Wallet,
  Workflow,
  XCircle,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import {
  GrowthApiError,
  acceptGrowthHandoff,
  authorizeAndStartGrowthMandate,
  authorizeLiveResearchMandate,
  clearGrowthSession,
  createGrowthMandateVersion,
  getGrowthControlPlaneView,
  getGrowthHealth,
  getGrowthOrganizationContext,
  getGrowthOrganizations,
  getGrowthPortfolioView,
  getProspectJourneyInspection,
  getGrowthSessionSnapshot,
  getJourneyOperationsView,
  getProviderHealthView,
  getBudgetStatusView,
  getTeamRunDetail,
  loginGrowth,
  onGrowthAuthenticationExpired,
  pollGrowthRuntimeCommand,
  resolveGrowthHandoff,
  setGrowthOrganization,
  updateGrowthMandateDraft,
  type GrowthControlPlaneView,
  type GraduationDecisionKind,
  type GrowthHealth,
  type GrowthMandate,
  type GrowthMandateDraftPatch,
  type GrowthOrganization,
  type GrowthOrganizationContext,
  type GrowthPortfolioView,
  type Handoff,
  type HandoffResolutionAction,
  type JourneyOperationsView,
  type PersonalizedPageVersion,
  type ProviderHealthView,
  type BudgetStatusView,
  type ProductMarketHypothesis,
  type ProspectJourney,
  type ProspectJourneyDetail,
  type ProspectJourneyTimelineEntry,
  type AgentArtifact,
  type RuntimeCommand,
  type TeamRun,
  type TeamRunDetail,
  type TeamWorkItem,
} from "./api";

type MainPage =
  | "dashboard"
  | "invest"
  | "run-new"
  | "run-current"
  | "run-history"
  | "run-detail"
  | "results"
  | "actions";

interface Route {
  page: MainPage;
  runId: string | null;
}
type ResourceState<T> =
  { kind: "loading" } | { kind: "ready"; data: T } | { kind: "error"; message: string };

interface ConsoleState {
  health: ResourceState<GrowthHealth>;
  portfolio: ResourceState<GrowthPortfolioView>;
  control: ResourceState<GrowthControlPlaneView>;
  journeys: ResourceState<JourneyOperationsView>;
  providerHealth: ResourceState<ProviderHealthView>;
  budgetStatus: ResourceState<BudgetStatusView>;
}

interface AuthenticatedIdentity {
  organizations: GrowthOrganization[];
  context: GrowthOrganizationContext;
}

type IdentityState =
  | { kind: "checking" }
  | { kind: "anonymous"; message?: string }
  | { kind: "selecting"; organizations: GrowthOrganization[]; message?: string }
  | { kind: "ready"; data: AuthenticatedIdentity }
  | { kind: "error"; message: string };

const initialState: ConsoleState = {
  health: { kind: "loading" },
  portfolio: { kind: "loading" },
  control: { kind: "loading" },
  journeys: { kind: "loading" },
  providerHealth: { kind: "loading" },
  budgetStatus: { kind: "loading" },
};

const pageTitles: Record<MainPage, { eyebrow: string; title: string }> = {
  dashboard: { eyebrow: "经营总览", title: "一屏看懂" },
  invest: { eyebrow: "我投入了什么", title: "经营授权" },
  "run-new": { eyebrow: "运行", title: "新运行" },
  "run-current": { eyebrow: "运行", title: "运行中" },
  "run-history": { eyebrow: "运行", title: "运行结果" },
  "run-detail": { eyebrow: "运行", title: "运行详情" },
  results: { eyebrow: "结果是什么", title: "经营结果" },
  actions: { eyebrow: "我该做什么", title: "待我处理" },
};

const statusLabels: Record<string, string> = {
  ACTIVE: "运行中",
  ACCEPTED: "处理中",
  BLOCKED: "已阻断",
  CANCELLED: "已取消",
  CHANNEL_READY: "渠道已就绪",
  CLOSED_NOT_CONVERTED: "未成交关闭",
  CLOSED_NO_RESPONSE: "无响应关闭",
  COMPLETED: "已完成",
  CONVERTED: "已转化",
  DEGRADED: "服务降级",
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
  OPEN: "待处理",
  PAGE_READY: "页面就绪",
  PAUSED: "已暂停",
  PLANNED: "已规划",
  PROMOTED: "已推广",
  PROMOTE: "开始推广",
  QUEUED: "排队中",
  READY: "就绪",
  RAMPING: "推广中",
  REVIEW: "待复核",
  REVIEW_REQUIRED: "待补充",
  RESOLVED: "已解决",
  RUNNING: "执行中",
  SCREENING: "正在筛选",
  SENT: "已发送",
  STOPPED: "已停止",
  STOP: "停止",
  SUCCEEDED: "成功",
  SUPPRESSED: "已停止联系",
  THROTTLED: "已节流",
  RETIRED: "已退休",
};

const graduationDecisionKinds: Array<{
  kind: GraduationDecisionKind;
  title: string;
  explanation: string;
}> = [
  { kind: "PROMOTE", title: "开始推广", explanation: "条件达标且有实际成交" },
  { kind: "ITERATE", title: "调整策略", explanation: "有互动但还不足以证明有效" },
  { kind: "STOP", title: "停止", explanation: "风险过高或时间窗口已结束" },
  { kind: "INCONCLUSIVE", title: "信息不足", explanation: "数据还不足以判断" },
  { kind: "REVIEW", title: "人工复核", explanation: "超出范围或信息不足，需人工判断" },
];

const handoffTypeLabels: Record<string, string> = {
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

const readinessLabels: Record<string, string> = {
  READY: "可以推广",
  REVIEW_REQUIRED: "待补充信息",
  NOT_READY: "暂不推广",
};

const salesHandoffTypes = new Set(["REPLY", "INQUIRY", "SAMPLE_REQUEST", "SALES_OPPORTUNITY"]);

function computeRunStatus(state: ConsoleState): { tone: "running" | "idle" | "attention"; label: string } {
  const control = state.control.kind === "ready" ? state.control.data : null;
  const binding = control?.runtime.runtime_binding ?? null;
  const latest = control?.latestTeamRun ?? null;
  const running =
    binding?.observed_state === "RUNNING" ||
    (latest !== null && (latest.status === "RUNNING" || latest.status === "ACTIVE"));
  const openHandoffs =
    state.journeys.kind === "ready"
      ? state.journeys.data.handoffs.filter((h) => h.status === "OPEN").length
      : 0;
  const budgetExhausted =
    state.budgetStatus.kind === "ready" && state.budgetStatus.data.budget_state === "EXHAUSTED";
  const failed = latest !== null && (latest.status === "FAILED" || latest.status === "DEGRADED");
  if (running) return { tone: "running", label: "运行中" };
  if (failed || budgetExhausted || openHandoffs > 0) return { tone: "attention", label: "需要你处理" };
  return { tone: "idle", label: "待命" };
}

function routeFromHash(): Route {
  const value = window.location.hash.replace("#", "").replace(/^\/+/, "");
  const parts = value.split("/");
  if (parts[0] === "run") {
    if (parts[1] === "new") return { page: "run-new", runId: null };
    if (parts[1] === "current") return { page: "run-current", runId: null };
    if (parts[1] === "history" && parts[2]) return { page: "run-detail", runId: parts[2] };
    return { page: "run-history", runId: null };
  }
  if (parts[0] === "invest") return { page: "invest", runId: null };
  if (parts[0] === "results") return { page: "results", runId: null };
  if (parts[0] === "actions") return { page: "actions", runId: null };
  return { page: "dashboard", runId: null };
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "Growth API 暂时不可用。";
}

function formatTime(value?: string | null): string {
  if (!value) return "尚未记录";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "时间格式不可识别";
  return new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium",
    timeStyle: "short",
    timeZone: "Asia/Shanghai",
  }).format(parsed);
}

function formatMoney(value?: string | null): string {
  if (value == null || value === "") return "未配置";
  const amount = Number(value);
  return Number.isFinite(amount)
    ? new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 }).format(amount)
    : value;
}

function labelStatus(value?: string | null): string {
  if (!value) return "未确认";
  return statusLabels[value] ?? value;
}

function statusTone(value?: string | null): string {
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

function stringFromRecord(record: Record<string, unknown>, keys: string[]): string | null {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === "string" && value.trim()) return value;
  }
  return null;
}

function numberFromRecord(record: Record<string, unknown>, key: string): number | null {
  const value = record[key];
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() && Number.isFinite(Number(value))) {
    return Number(value);
  }
  return null;
}

function compactRef(value?: string | null, head = 18): string {
  if (!value) return "未固定";
  if (value.length <= head + 8) return value;
  return `${value.slice(0, head)}…${value.slice(-7)}`;
}

function truncate(value: string, max: number): string {
  return value.length <= max ? value : `${value.slice(0, max)}…`;
}

function sourceRefLabel(value: Record<string, unknown>): string | null {
  return stringFromRecord(value, ["ref", "id", "source_ref", "artifact_ref"]);
}

function accountName(journey: ProspectJourney | undefined): string {
  if (!journey) return "关联企业待载入";
  return (
    stringFromRecord(journey.account_profile, [
      "company_name",
      "legal_name",
      "name",
      "display_name",
    ]) ?? journey.normalized_account_key
  );
}

function journeyScope(journey: ProspectJourney): JourneyScope {
  return {
    execution_mode: journey.execution_mode,
    simulation: journey.simulation,
    scenario_id: journey.scenario_id,
  };
}

function controlledPreviewUrl(page: PersonalizedPageVersion): string | null {
  if (
    page.status !== "READY" ||
    page.preview_allowed !== true ||
    page.public_access !== false ||
    typeof page.preview_url !== "string" ||
    !page.preview_url.trim()
  ) {
    return null;
  }
  try {
    const url = new URL(page.preview_url);
    return url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function currentMandate(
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

function latestMandate(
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

function isReadOnlyLiveResearchMandate(mandate: GrowthMandate): boolean {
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

function StatusBadge({ value }: { value?: string | null }) {
  return <span className={`status-badge ${statusTone(value)}`}>{labelStatus(value)}</span>;
}

function ChipList({ items, empty = "未配置" }: { items?: string[] | null; empty?: string }) {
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

function SectionHeading({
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

function StatePanel({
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

function authenticationMessage(error: unknown): string {
  if (error instanceof GrowthApiError && error.status === 401) {
    return "用户名或密码不正确，或登录已经失效。请重新输入后再试。";
  }
  return errorMessage(error);
}

function eligibleOrganizations(organizations: GrowthOrganization[]): GrowthOrganization[] {
  return organizations.filter(
    (organization) => organization.type === "SUPPLIER" && organization.status === "ACTIVE",
  );
}

// Mirrors the mobile app's 测试工厂 button: prefer build-time injected test-factory
// credentials; otherwise fall back to the documented pilot demo account.
function testFactoryDefaults(): { email: string; password: string } {
  const email = import.meta.env.VITE_GROWTH_TEST_FACTORY_EMAIL ?? "";
  const password = import.meta.env.VITE_GROWTH_TEST_FACTORY_PASSWORD ?? "";
  if (email && password) return { email, password };
  return { email: "owner@sintera-pm.example", password: "showra-demo" };
}

function AuthenticationGate({
  identity,
  onLogin,
  onSelectOrganization,
  onRetry,
  onClearSession,
}: {
  identity: Exclude<IdentityState, { kind: "ready" }>;
  onLogin: (username: string, password: string) => Promise<void>;
  onSelectOrganization: (
    organizationId: string,
    organizations: GrowthOrganization[],
  ) => Promise<void>;
  onRetry: () => void;
  onClearSession: () => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [selectedOrganizationId, setSelectedOrganizationId] = useState(
    identity.kind === "selecting" ? (identity.organizations[0]?.id ?? "") : "",
  );
  const [submitting, setSubmitting] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);
  const [testFactoryStatus, setTestFactoryStatus] = useState("");

  useEffect(() => {
    if (identity.kind !== "selecting") return;
    const selectionIsAvailable = identity.organizations.some(
      (organization) => organization.id === selectedOrganizationId,
    );
    if (!selectionIsAvailable) {
      setSelectedOrganizationId(identity.organizations[0]?.id ?? "");
    }
  }, [identity, selectedOrganizationId]);

  const handleLogin = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setLocalError(null);
    if (!username.trim() || !password) {
      setLocalError("请输入用户名和密码。");
      return;
    }
    setSubmitting(true);
    try {
      await onLogin(username.trim(), password);
    } finally {
      setSubmitting(false);
    }
  };

  const handleFillTestAccount = () => {
    const defaults = testFactoryDefaults();
    setUsername(defaults.email);
    setPassword(defaults.password);
    setLocalError(null);
    setTestFactoryStatus("已填入测试账号");
  };

  const handleOrganizationSelection = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (identity.kind !== "selecting" || !selectedOrganizationId) {
      setLocalError("请选择一个供应商组织。");
      return;
    }
    setSubmitting(true);
    setLocalError(null);
    try {
      await onSelectOrganization(selectedOrganizationId, identity.organizations);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <main className="auth-shell" id="main-content">
      <section className="auth-panel" aria-labelledby="auth-title">
        <div className="auth-brand">
          <span className="brand-mark" aria-hidden="true">
            <Boxes size={22} strokeWidth={2.2} />
          </span>
          <span>
            <strong>Showra Growth</strong>
            <small>可信产品事实驱动的自主增长</small>
          </span>
        </div>

        {(identity.kind === "checking" || identity.kind === "error") && (
          <h1 className="sr-only" id="auth-title">
            Showra Growth 身份验证
          </h1>
        )}

        {identity.kind === "checking" && (
          <StatePanel
            kind="loading"
            title="正在验证登录与组织上下文"
            message="确认身份后才会读取供应商经营数据。"
          />
        )}

        {identity.kind === "error" && (
          <div className="auth-state-stack">
            <StatePanel
              kind="error"
              title="暂时无法验证身份"
              message={identity.message}
              onRetry={onRetry}
            />
            <button type="button" className="text-button" onClick={onClearSession}>
              清除当前会话并重新登录
            </button>
          </div>
        )}

        {identity.kind === "anonymous" && (
          <>
            <div className="auth-heading">
              <p className="section-kicker">供应商控制台</p>
              <h1 id="auth-title">登录 Showra Growth</h1>
              <p>登录后选择有权限的供应商组织。访问凭据仅保留在当前浏览器标签页。</p>
            </div>
            <form className="auth-form" onSubmit={handleLogin} noValidate>
              <div className="form-field">
                <label htmlFor="growth-username">用户名</label>
                <span className="input-shell">
                  <UserRound size={18} aria-hidden="true" />
                  <input
                    id="growth-username"
                    name="username"
                    type="text"
                    autoComplete="username"
                    value={username}
                    onChange={(event) => setUsername(event.target.value)}
                    disabled={submitting}
                    required
                  />
                </span>
              </div>
              <div className="form-field">
                <label htmlFor="growth-password">密码</label>
                <span className="input-shell password-input-shell">
                  <LockKeyhole size={18} aria-hidden="true" />
                  <input
                    id="growth-password"
                    name="password"
                    type={showPassword ? "text" : "password"}
                    autoComplete="current-password"
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    disabled={submitting}
                    required
                  />
                  <button
                    type="button"
                    className="password-toggle"
                    aria-label={showPassword ? "隐藏密码" : "显示密码"}
                    aria-pressed={showPassword}
                    onClick={() => setShowPassword((visible) => !visible)}
                    disabled={submitting}
                  >
                    {showPassword ? (
                      <EyeOff size={18} aria-hidden="true" />
                    ) : (
                      <Eye size={18} aria-hidden="true" />
                    )}
                  </button>
                </span>
              </div>
              {(localError || identity.message) && (
                <p className="form-message error" role="alert">
                  <CircleAlert size={17} aria-hidden="true" />
                  {localError ?? identity.message}
                </p>
              )}
              <button type="submit" className="primary-button auth-submit" disabled={submitting}>
                {submitting && <RefreshCw className="spinning" size={17} aria-hidden="true" />}
                {submitting ? "正在登录" : "登录并读取组织"}
              </button>
              <button
                type="button"
                className="secondary-button auth-test-factory"
                onClick={handleFillTestAccount}
                disabled={submitting}
              >
                <Factory size={17} aria-hidden="true" />
                填入测试账号
              </button>
              {testFactoryStatus && (
                <p className="test-factory-status" role="status">
                  {testFactoryStatus}
                </p>
              )}
            </form>
          </>
        )}

        {identity.kind === "selecting" && (
          <>
            <div className="auth-heading">
              <p className="section-kicker">组织上下文</p>
              <h1 id="auth-title">选择供应商组织</h1>
              <p>每次请求都将显式绑定所选组织，切换时不会保留上一组织的经营数据。</p>
            </div>
            <form className="auth-form" onSubmit={handleOrganizationSelection}>
              <div className="form-field">
                <label htmlFor="growth-organization">当前组织</label>
                <span className="input-shell select-shell">
                  <Building2 size={18} aria-hidden="true" />
                  <select
                    id="growth-organization"
                    value={selectedOrganizationId}
                    onChange={(event) => setSelectedOrganizationId(event.target.value)}
                    disabled={submitting}
                    required
                  >
                    {identity.organizations.map((organization) => (
                      <option key={organization.id} value={organization.id}>
                        {organization.name} · {organization.slug}
                      </option>
                    ))}
                  </select>
                </span>
              </div>
              {(localError || identity.message) && (
                <p className="form-message error" role="alert">
                  <CircleAlert size={17} aria-hidden="true" />
                  {localError ?? identity.message}
                </p>
              )}
              <button type="submit" className="primary-button auth-submit" disabled={submitting}>
                {submitting && <RefreshCw className="spinning" size={17} aria-hidden="true" />}
                {submitting ? "正在验证权限" : "进入组织控制台"}
              </button>
              <button type="button" className="text-button" onClick={onClearSession}>
                使用其他账号登录
              </button>
            </form>
          </>
        )}
      </section>
    </main>
  );
}

function ServiceDegradedBanner({ control }: { control: ResourceState<GrowthControlPlaneView> }) {
  if (control.kind === "error") {
    return (
      <div className="degraded-banner" role="status">
        <AlertTriangle size={18} aria-hidden="true" />
        <span>运行控制面暂不可确认；系统不会把期望状态显示成已完成。</span>
      </div>
    );
  }
  if (control.kind !== "ready") return null;
  const { team, runtime_binding: binding } = control.data.runtime;
  const degraded =
    team.status === "DEGRADED" ||
    Boolean(team.degraded_reason) ||
    (binding !== null && binding.desired_state !== binding.observed_state);
  if (!degraded) return null;
  return (
    <div className="degraded-banner" role="status">
      <AlertTriangle size={18} aria-hidden="true" />
      <span>服务处于受控降级或状态收敛中；新外部动作保持失败关闭，详细诊断仅对平台运维开放。</span>
    </div>
  );
}

interface MandateDraftFormState {
  allowedRegions: string;
  allowedAccountTypes: string;
  dailyDeliveryLimit: string;
  totalBudget: string;
  maxFollowups: string;
}

type MandateWriteState =
  | { kind: "idle" }
  | { kind: "busy"; message: string }
  | { kind: "success"; message: string }
  | { kind: "error"; message: string };

function mandateDraftForm(mandate: GrowthMandate): MandateDraftFormState {
  return {
    allowedRegions: mandate.allowed_regions.join(", "),
    allowedAccountTypes: mandate.allowed_account_types.join(", "),
    dailyDeliveryLimit: String(mandate.daily_delivery_limit),
    totalBudget: mandate.total_budget,
    maxFollowups: String(mandate.max_followups),
  };
}

function commaSeparatedValues(value: string): string[] {
  return [
    ...new Set(
      value
        .split(/[,，\n]/)
        .map((item) => item.trim())
        .filter(Boolean),
    ),
  ];
}

function mandatePatchFromForm(form: MandateDraftFormState): GrowthMandateDraftPatch {
  const allowedRegions = commaSeparatedValues(form.allowedRegions);
  const allowedAccountTypes = commaSeparatedValues(form.allowedAccountTypes);
  const dailyDeliveryLimit = Number(form.dailyDeliveryLimit);
  const totalBudget = Number(form.totalBudget);
  const maxFollowups = Number(form.maxFollowups);
  if (!allowedRegions.length) throw new Error("至少需要一个允许地区。");
  if (!allowedAccountTypes.length) throw new Error("至少需要一个目标客户类型。");
  if (!Number.isInteger(dailyDeliveryLimit) || dailyDeliveryLimit < 0) {
    throw new Error("每日触达上限必须是非负整数。");
  }
  if (!Number.isFinite(totalBudget) || totalBudget < 0) {
    throw new Error("总预算必须是非负数。");
  }
  if (!Number.isInteger(maxFollowups) || maxFollowups < 0) {
    throw new Error("最大跟进次数必须是非负整数。");
  }
  return {
    allowed_regions: allowedRegions,
    allowed_account_types: allowedAccountTypes,
    daily_delivery_limit: dailyDeliveryLimit,
    total_budget: totalBudget.toFixed(2),
    max_followups: maxFollowups,
  };
}

function idempotencyKey(prefix: string): string {
  const entropy = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  return `growth-web:${prefix}:${entropy}`.slice(0, 128);
}

function MandateWritePanel({
  mandates,
  binding,
  scenario,
  canManage,
  onReload,
}: {
  mandates: GrowthMandate[];
  binding: GrowthControlPlaneView["runtime"]["runtime_binding"];
  scenario: GrowthPortfolioView["dashboard"]["scenario"];
  canManage: boolean;
  onReload: () => void;
}) {
  const executionMode =
    binding?.execution_mode !== "LIVE"
      ? (binding?.execution_mode ?? scenario?.execution_mode ?? "DRY_RUN")
      : (scenario?.execution_mode ?? "DRY_RUN");
  const draft = latestMandate(mandates, executionMode, "DRAFT");
  const authorized = currentMandate(mandates, executionMode);
  const basis = draft ?? authorized;
  const liveDraft = latestMandate(mandates, "LIVE", "DRAFT");
  const liveAuthorized = currentMandate(mandates, "LIVE");
  const latestLiveMandate =
    mandates
      .filter((item) => item.execution_mode === "LIVE")
      .sort((left, right) => right.version - left.version)[0] ?? null;
  const liveMandate = liveDraft ?? liveAuthorized ?? latestLiveMandate;
  const liveVersionSource = liveDraft ? null : latestLiveMandate;
  const existingLiveAuthorization = mandates.find(
    (item) =>
      item.execution_mode === "LIVE" && (item.status === "ACTIVE" || item.status === "PAUSED"),
  );
  const [form, setForm] = useState<MandateDraftFormState | null>(
    basis ? mandateDraftForm(basis) : null,
  );
  const [writeState, setWriteState] = useState<MandateWriteState>({ kind: "idle" });
  const [command, setCommand] = useState<RuntimeCommand | null>(null);
  const [liveWriteState, setLiveWriteState] = useState<MandateWriteState>({ kind: "idle" });
  const [liveCommand, setLiveCommand] = useState<RuntimeCommand | null>(null);
  const [liveReceipt, setLiveReceipt] = useState<{
    bindingId: string;
    teamRunRef: string;
    runtimeLane: string;
  } | null>(null);
  const startKey = useRef<string | null>(null);
  const liveStartKey = useRef<string | null>(null);
  const operationInFlight = useRef(false);
  const operationController = useRef<AbortController | null>(null);
  const liveFeedback = useRef<HTMLParagraphElement | null>(null);

  useEffect(() => {
    setForm(basis ? mandateDraftForm(basis) : null);
    startKey.current = null;
  }, [basis?.id, basis?.version]);

  useEffect(() => {
    liveStartKey.current = null;
    setLiveCommand(null);
    setLiveReceipt(null);
    setLiveWriteState({ kind: "idle" });
  }, [liveDraft?.id, liveDraft?.version]);

  useEffect(() => {
    if (liveWriteState.kind === "success" || liveWriteState.kind === "error") {
      liveFeedback.current?.focus();
    }
  }, [liveWriteState]);

  useEffect(
    () => () => {
      operationController.current?.abort();
    },
    [],
  );

  const patch = useMemo(() => {
    if (!form) return null;
    try {
      return mandatePatchFromForm(form);
    } catch {
      return null;
    }
  }, [form]);
  const dirty = Boolean(
    draft &&
    patch &&
    (patch.allowed_regions?.join("|") !== draft.allowed_regions.join("|") ||
      patch.allowed_account_types?.join("|") !== draft.allowed_account_types.join("|") ||
      patch.daily_delivery_limit !== draft.daily_delivery_limit ||
      patch.total_budget !== Number(draft.total_budget).toFixed(2) ||
      patch.max_followups !== draft.max_followups),
  );
  const busy = writeState.kind === "busy" || liveWriteState.kind === "busy";
  const openBinding = binding !== null && binding.observed_state !== "STOPPED";
  const startProfile =
    scenario?.status === "ACTIVE" && scenario.execution_profile === "OFFLINE_REPLAY"
      ? { execution_profile: "OFFLINE_REPLAY" as const, scenario_id: scenario.id }
      : scenario === null
        ? { execution_profile: "RUNTIME_PROBE" as const }
        : null;
  const startable = basis?.execution_mode === "DRY_RUN" && startProfile !== null;
  const liveShapeValid = liveDraft ? isReadOnlyLiveResearchMandate(liveDraft) : false;
  const liveStartable =
    liveDraft !== null &&
    liveShapeValid &&
    existingLiveAuthorization === undefined &&
    !openBinding &&
    liveWriteState.kind !== "success";

  const updateField = (field: keyof MandateDraftFormState, value: string) => {
    setForm((current) => (current ? { ...current, [field]: value } : current));
    setWriteState({ kind: "idle" });
    startKey.current = null;
  };

  const saveDraft = async (signal: AbortSignal): Promise<GrowthMandate> => {
    if (!draft || !form) throw new Error("当前没有可保存的授权草案。");
    const values = mandatePatchFromForm(form);
    if (!dirty) return draft;
    const updated = await updateGrowthMandateDraft(draft.id, draft.version, values, signal);
    setForm(mandateDraftForm(updated));
    return updated;
  };

  const runOperation = async (
    operation: (signal: AbortSignal) => Promise<void>,
    onError: (state: MandateWriteState) => void = setWriteState,
  ) => {
    if (operationInFlight.current) return;
    operationInFlight.current = true;
    operationController.current?.abort();
    const controller = new AbortController();
    operationController.current = controller;
    try {
      await operation(controller.signal);
    } catch (error) {
      if (controller.signal.aborted) return;
      onError({ kind: "error", message: errorMessage(error) });
    } finally {
      operationInFlight.current = false;
    }
  };

  const handleCreateDraft = () =>
    void runOperation(async (signal) => {
      if (!authorized) throw new Error("没有可作为新版本依据的授权。");
      setWriteState({ kind: "busy", message: "正在创建可审阅的新版本…" });
      await createGrowthMandateVersion(
        authorized.id,
        {},
        idempotencyKey(`mandate-version:${authorized.id}`),
        signal,
      );
      setWriteState({ kind: "success", message: "变更草案已创建，可以调整后重新授权。" });
      onReload();
    });

  const handleSave = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    void runOperation(async (signal) => {
      setWriteState({ kind: "busy", message: "正在保存授权草案…" });
      const updated = await saveDraft(signal);
      setWriteState({ kind: "success", message: `授权 v${updated.version} 草案已保存。` });
      onReload();
    });
  };

  const handleAuthorizeAndStart = () =>
    void runOperation(async (signal) => {
      if (!basis || !startProfile) throw new Error("当前执行上下文不支持安全启动。");
      if (openBinding) throw new Error("团队已有未停止的 RuntimeBinding，未重复提交启动命令。");
      setWriteState({ kind: "busy", message: draft ? "正在保存并授权启动…" : "正在提交启动命令…" });
      const target = draft ? await saveDraft(signal) : basis;
      const key = startKey.current ?? idempotencyKey(`authorize-start:${target.id}`);
      startKey.current = key;
      const response = await authorizeAndStartGrowthMandate(target.id, startProfile, key, signal);
      setCommand(response.command);
      setWriteState({ kind: "busy", message: "启动请求已持久化，正在确认服务端应用状态…" });
      const applied = await pollGrowthRuntimeCommand(response.command.id, {
        signal,
        onUpdate: setCommand,
      });
      setCommand(applied);
      startKey.current = null;
      setWriteState({ kind: "success", message: "启动命令已应用，运行状态已由服务端确认。" });
    });

  const handleAuthorizeLiveResearch = () =>
    void runOperation(async (signal) => {
      if (liveWriteState.kind === "success") return;
      if (!liveDraft || !liveShapeValid) {
        throw new Error("当前没有满足只读约束的研究草案。");
      }
      if (existingLiveAuthorization) {
        throw new Error("团队已有进行中的研究授权，未重复提交。");
      }
      if (openBinding) {
        throw new Error("团队已有未停止的运行任务，未重复提交启动命令。");
      }
      setLiveWriteState({
        kind: "busy",
        message: "正在授权只读研究；发送、页面发布和客户侧动作保持关闭…",
      });
      const key = liveStartKey.current ?? idempotencyKey(`authorize-live-research:${liveDraft.id}`);
      liveStartKey.current = key;
      const response = await authorizeLiveResearchMandate(liveDraft.id, key, signal);
      setLiveCommand(response.command);
      setLiveReceipt({
        bindingId: response.runtime_binding.id,
        teamRunRef: response.team_run_ref,
        runtimeLane: response.runtime_lane,
      });
      setLiveWriteState({
        kind: "busy",
        message: "研究启动请求已持久化，正在确认服务端应用状态…",
      });
      const applied = await pollGrowthRuntimeCommand(response.command.id, {
        signal,
        onUpdate: setLiveCommand,
      });
      setLiveCommand(applied);
      liveStartKey.current = null;
      setLiveWriteState({
        kind: "success",
        message: "只读研究已启动；客户侧发送仍为零，数据不会被升级为获客授权。",
      });
    }, setLiveWriteState);

  const handleCreateLiveResearchDraft = () =>
    void runOperation(async (signal) => {
      if (!liveVersionSource) {
        throw new Error("没有可作为新研究版本依据的授权。");
      }
      if (openBinding) {
        throw new Error("旧 RuntimeBinding 尚未停止，不能创建切换草案。");
      }
      setLiveWriteState({ kind: "busy", message: "正在创建新的研究草案…" });
      await createGrowthMandateVersion(
        liveVersionSource.id,
        {},
        idempotencyKey(`live-research-mandate-version:${liveVersionSource.id}`),
        signal,
      );
      setLiveWriteState({
        kind: "success",
        message: "新的研究草案已创建；请复核范围后再授权 AI 团队。",
      });
      onReload();
    }, setLiveWriteState);

  return (
    <section className="surface-card mandate-write-panel" aria-labelledby="mandate-write-title">
      <SectionHeading
        kicker="经营授权"
        title={
          basis
            ? draft
              ? `编辑授权 v${draft.version} 草案`
              : "授权与运行控制"
            : "配置经营授权"
        }
        id="mandate-write-title"
        aside={basis ? <StatusBadge value={basis.status} /> : undefined}
      />
      {!canManage && <p className="inline-note">当前角色只有读取权限；写操作需要 ORG_ADMIN。</p>}

      {!basis ? (
        <p className="empty-copy">
          当前组织尚未建立经营授权；系统不会替您猜测经营边界。
        </p>
      ) : draft && form ? (
        <form className="mandate-form" onSubmit={handleSave}>
          <div className="form-field">
            <label htmlFor="mandate-regions">允许地区</label>
            <input
              id="mandate-regions"
              value={form.allowedRegions}
              onChange={(event) => updateField("allowedRegions", event.target.value)}
              disabled={!canManage || busy}
              placeholder="例如 CN-JS, CN-ZJ"
            />
          </div>
          <div className="form-field">
            <label htmlFor="mandate-account-types">目标客户类型</label>
            <input
              id="mandate-account-types"
              value={form.allowedAccountTypes}
              onChange={(event) => updateField("allowedAccountTypes", event.target.value)}
              disabled={!canManage || busy}
              placeholder="例如 OEM整机厂"
            />
          </div>
          <div className="form-field compact-field">
            <label htmlFor="mandate-daily-limit">每日触达上限</label>
            <input
              id="mandate-daily-limit"
              type="number"
              min="0"
              step="1"
              value={form.dailyDeliveryLimit}
              onChange={(event) => updateField("dailyDeliveryLimit", event.target.value)}
              disabled={!canManage || busy}
            />
          </div>
          <div className="form-field compact-field">
            <label htmlFor="mandate-total-budget">总预算</label>
            <input
              id="mandate-total-budget"
              type="number"
              min="0"
              step="0.01"
              value={form.totalBudget}
              onChange={(event) => updateField("totalBudget", event.target.value)}
              disabled={!canManage || busy}
            />
          </div>
          <div className="form-field compact-field">
            <label htmlFor="mandate-followups">最大跟进次数</label>
            <input
              id="mandate-followups"
              type="number"
              min="0"
              step="1"
              value={form.maxFollowups}
              onChange={(event) => updateField("maxFollowups", event.target.value)}
              disabled={!canManage || busy}
            />
          </div>
          <div className="mandate-form-actions">
            <button
              type="submit"
              className="secondary-button"
              disabled={!canManage || busy || !dirty || patch === null}
            >
              保存草案
            </button>
            <button
              type="button"
              className="primary-button"
              onClick={handleAuthorizeAndStart}
              disabled={!canManage || busy || patch === null || !startable || openBinding}
            >
              授权并启动
            </button>
          </div>
        </form>
      ) : (
        <div className="mandate-authorized-actions">
          <p>已激活版本不可直接修改；任何边界变化都先创建新的 DRAFT 版本。</p>
          <div>
            <button
              type="button"
              className="secondary-button"
              onClick={handleCreateDraft}
              disabled={!canManage || busy}
            >
              创建变更草案
            </button>
            {!openBinding && (
              <button
                type="button"
                className="primary-button"
                onClick={handleAuthorizeAndStart}
                disabled={!canManage || busy || !startable}
              >
                启动当前授权
              </button>
            )}
          </div>
        </div>
      )}

      {basis && (
        <div className="mandate-command-context">
          <span>
            运行场景：
            {startProfile && "scenario_id" in startProfile
              ? compactRef(startProfile.scenario_id)
              : "无"}
          </span>
          {openBinding && <span>当前已有运行任务，启动入口保持关闭</span>}
        </div>
      )}
      {writeState.kind !== "idle" && (
        <p
          className={`form-message ${
            writeState.kind === "error"
              ? "error"
              : writeState.kind === "success"
                ? "success"
                : "pending"
          }`}
          role={writeState.kind === "error" ? "alert" : "status"}
          aria-live="polite"
        >
          {writeState.kind === "busy" && (
            <RefreshCw className="spinning" size={17} aria-hidden="true" />
          )}
          {writeState.kind === "error" ? <CircleAlert size={17} aria-hidden="true" /> : null}
          {writeState.message}
        </p>
      )}
      {command && (
        <p className="command-receipt">启动命令已提交</p>
      )}

      <section
        className="live-research-authorization"
        aria-labelledby="live-research-authorization-title"
      >
        <div className="live-research-header">
          <div>
            <h3 id="live-research-authorization-title">客户研究（只读）</h3>
          </div>
          {liveMandate && <StatusBadge value={liveMandate.status} />}
        </div>
        <p id="live-research-boundary" className="live-research-copy">
          启动 AI 团队做公开企业信息研究；只读、不发送邮件或消息、不发布客户页面，也不会自动升级为
          获客授权。
        </p>
        <ul className="live-research-guards" aria-label="客户研究安全边界">
          <li>
            <Eye size={17} aria-hidden="true" />
            <span>只读研究公开企业信息</span>
          </li>
          <li>
            <LockKeyhole size={17} aria-hidden="true" />
            <span>仅研究，不发送、不建渠道</span>
          </li>
          <li>
            <ShieldCheck size={17} aria-hidden="true" />
            <span>独立数据链路</span>
          </li>
        </ul>

        {!liveMandate && (
          <p className="live-research-note">
            当前没有客户研究草案；经营授权不会自动升级为客户研究。
          </p>
        )}
        {!liveDraft && liveVersionSource && (
          <div className="live-research-actions">
            <span>
              当前客户研究授权 v{liveVersionSource.version} ·{" "}
              {labelStatus(liveVersionSource.status)}
            </span>
            <button
              type="button"
              className="secondary-button"
              onClick={handleCreateLiveResearchDraft}
              disabled={!canManage || busy || openBinding}
              aria-describedby="live-research-boundary"
              aria-busy={liveWriteState.kind === "busy"}
            >
              <FilePlus2 size={17} aria-hidden="true" />
              创建新的研究草案
            </button>
          </div>
        )}
        {liveDraft && !liveShapeValid && (
          <p className="live-research-note warning" role="status">
            研究草案尚未满足只读硬约束；需由服务端配置为不发送、不建渠道后才能授权。
          </p>
        )}
        {liveDraft && existingLiveAuthorization && (
          <p className="live-research-note warning" role="status">
            已存在进行中的研究授权，不能重复建立。
          </p>
        )}
        {liveDraft && openBinding && !existingLiveAuthorization && (
          <p className="live-research-note warning" role="status">
            团队已有未停止的运行任务；为防止并行冲突，研究启动入口保持关闭。
          </p>
        )}
        {liveMandate && !liveDraft && (
          <p className="live-research-note">
            当前研究授权为 {labelStatus(liveMandate.status)}；首次授权只接受最新草案，不会重复提交。
          </p>
        )}

        {liveDraft && (
          <div className="live-research-actions">
            <span>
              研究授权 v{liveDraft.version} · {liveDraft.allowed_regions.join("、") || "未配置地区"}
            </span>
            <button
              type="button"
              className="primary-button"
              onClick={handleAuthorizeLiveResearch}
              disabled={!canManage || busy || !liveStartable}
              aria-describedby="live-research-boundary"
              aria-busy={liveWriteState.kind === "busy"}
            >
              <ShieldCheck size={17} aria-hidden="true" />
              授权并启动研究
            </button>
          </div>
        )}

        {liveWriteState.kind !== "idle" && (
          <p
            ref={liveFeedback}
            tabIndex={-1}
            className={`form-message ${
              liveWriteState.kind === "error"
                ? "error"
                : liveWriteState.kind === "success"
                  ? "success"
                  : "pending"
            }`}
            role={liveWriteState.kind === "error" ? "alert" : "status"}
            aria-live="polite"
          >
            {liveWriteState.kind === "busy" && (
              <RefreshCw className="spinning" size={17} aria-hidden="true" />
            )}
            {liveWriteState.kind === "error" && <CircleAlert size={17} aria-hidden="true" />}
            {liveWriteState.kind === "success" && <CheckCircle2 size={17} aria-hidden="true" />}
            {liveWriteState.message}
          </p>
        )}
        {liveCommand && liveReceipt && (
          <p className="command-receipt">研究启动命令已提交</p>
        )}
      </section>
    </section>
  );
}

function InvestmentPage({
  control,
  portfolio,
  canManage,
  onRetry,
}: {
  control: ResourceState<GrowthControlPlaneView>;
  portfolio: ResourceState<GrowthPortfolioView>;
  canManage: boolean;
  onRetry: () => void;
}) {
  if (control.kind === "loading") {
    return (
      <StatePanel
        kind="loading"
        title="正在读取经营授权"
        message="同步团队、经营授权与运行任务。"
      />
    );
  }
  if (control.kind === "error") {
    return (
      <StatePanel
        kind="error"
        title="授权边界暂不可用"
        message={control.message}
        onRetry={onRetry}
      />
    );
  }

  const { team, runtime_binding: binding } = control.data.runtime;
  const scenario = portfolio.kind === "ready" ? portfolio.data.dashboard.scenario : null;
  const mandate = currentMandate(
    control.data.mandates,
    binding?.execution_mode ?? scenario?.execution_mode ?? "DRY_RUN",
  );

  return (
    <div className="page-stack">
      <ServiceDegradedBanner control={control} />

      <MandateWritePanel
        mandates={control.data.mandates}
        binding={binding}
        scenario={scenario}
        canManage={canManage}
        onReload={onRetry}
      />

      <section className="hero-panel mandate-hero" aria-labelledby="mandate-hero-title">
        <div>
          <p className="section-kicker">一次授权，持续经营</p>
          <h2 id="mandate-hero-title">您只确认真实商业边界</h2>
          <p>Showra 与 AI 负责提出可解释的默认策略；您无需选择底层渠道、评分权重或逐个客户。</p>
        </div>
        <div className="hero-status-grid">
          <div>
            <span>AI 营销团队</span>
            <StatusBadge value={team.status} />
          </div>
          <div>
            <span>经营授权</span>
            <StatusBadge value={mandate?.status} />
          </div>
          <div>
            <span>运行状态</span>
            <StatusBadge value={binding?.observed_state} />
          </div>
        </div>
      </section>

      {!mandate ? (
        <StatePanel
          kind="empty"
          title="尚无经营授权"
          message="当前没有返回授权草案；系统不会据此推断已获发送许可。"
        />
      ) : (
        <>
          <section aria-labelledby="boundary-title">
            <SectionHeading
              id="boundary-title"
              kicker={`授权 v${mandate.version}`}
              title="已确认的经营边界"
              aside={<StatusBadge value={mandate.status} />}
            />
            <div className="boundary-grid">
              <article className="surface-card boundary-card">
                <div className="card-icon">
                  <Boxes size={20} aria-hidden="true" />
                </div>
                <h3>产品授权</h3>
                <p>
                  {mandate.allowed_product_ids === null
                    ? "允许 AI 在组合范围内自主扫描全部可推广产品"
                    : `明确允许 ${mandate.allowed_product_ids.length} 个产品`}
                </p>
                <ChipList items={mandate.allowed_product_ids} empty="组合范围内全部可推广产品" />
                {mandate.excluded_product_ids.length > 0 && (
                  <small>另有 {mandate.excluded_product_ids.length} 个产品被显式排除</small>
                )}
              </article>
              <article className="surface-card boundary-card">
                <div className="card-icon">
                  <Route size={20} aria-hidden="true" />
                </div>
                <h3>市场边界</h3>
                <p>只在批准地区、直接客户类型和未禁止行业内研究。</p>
                <dl className="compact-definitions">
                  <div>
                    <dt>允许地区</dt>
                    <dd>
                      <ChipList items={mandate.allowed_regions} />
                    </dd>
                  </div>
                  <div>
                    <dt>客户类型</dt>
                    <dd>
                      <ChipList items={mandate.allowed_account_types} />
                    </dd>
                  </div>
                  <div>
                    <dt>禁止地区</dt>
                    <dd>
                      <ChipList items={mandate.blocked_regions} empty="无" />
                    </dd>
                  </div>
                  <div>
                    <dt>禁止行业</dt>
                    <dd>
                      <ChipList items={mandate.blocked_industries} empty="无" />
                    </dd>
                  </div>
                </dl>
              </article>
              <article className="surface-card boundary-card">
                <div className="card-icon">
                  <MailCheck size={20} aria-hidden="true" />
                </div>
                <h3>渠道与频率</h3>
                <p>评分不会绕过渠道、频率、退订或卖点审核。</p>
                <dl className="compact-definitions">
                  <div>
                    <dt>允许渠道</dt>
                    <dd>
                      <ChipList items={mandate.allowed_channels} />
                    </dd>
                  </div>
                  <div>
                    <dt>每日上限</dt>
                    <dd>{mandate.daily_delivery_limit} 次</dd>
                  </div>
                  <div>
                    <dt>最大跟进</dt>
                    <dd>{mandate.max_followups} 次</dd>
                  </div>
                </dl>
              </article>
              <article className="surface-card boundary-card">
                <div className="card-icon">
                  <BriefcaseBusiness size={20} aria-hidden="true" />
                </div>
                <h3>预算与自主权限</h3>
                <p>AI 只能在已授权额度内选择机会，不能自行提高总预算。</p>
                <dl className="compact-definitions">
                  <div>
                    <dt>总预算</dt>
                    <dd>
                      {formatMoney(mandate.total_budget)} / {mandate.budget_period}
                    </dd>
                  </div>
                  <div>
                    <dt>测试预算上限</dt>
                    <dd>{formatMoney(mandate.experiment_budget_cap)}</dd>
                  </div>
                  <div>
                    <dt>自动开始测试</dt>
                    <dd>{mandate.allow_auto_create_experiment ? "允许" : "不允许"}</dd>
                  </div>
                  <div>
                    <dt>同范围自动开始推广</dt>
                    <dd>{mandate.allow_auto_promote ? "允许" : "需复核"}</dd>
                  </div>
                </dl>
              </article>
            </div>
          </section>

          <section className="two-column" aria-label="运行与风险边界">
            <article className="surface-card runtime-card">
              <SectionHeading kicker="运行状态" title="当前运行状态" />
              {binding ? (
                <dl className="definition-grid">
                  <div>
                    <dt>运行状态</dt>
                    <dd>
                      {binding.desired_state} / {binding.observed_state}
                    </dd>
                  </div>
                  <div>
                    <dt>运行场景</dt>
                    <dd>
                      {scenario ? `${scenario.name} · v${scenario.version}` : "未从组合视图确认"}
                    </dd>
                  </div>
                  <div>
                    <dt>最后心跳</dt>
                    <dd>{formatTime(binding.last_heartbeat_at)}</dd>
                  </div>
                </dl>
              ) : (
                <p className="empty-copy">
                  当前没有运行中的任务；这不表示团队已在后台运行。
                </p>
              )}
            </article>

            <article className="surface-card guardrail-card">
              <SectionHeading kicker="不可覆盖" title="平台安全护栏" />
              <ul className="guardrail-list">
                <li>
                  <ShieldCheck size={18} aria-hidden="true" />
                  <span>只使用已审核的卖点；价格、认证、交期和复杂需求转人工</span>
                </li>
                <li>
                  <ShieldCheck size={18} aria-hidden="true" />
                  <span>退订、拒绝或投诉立即停止，且优先于任何评分</span>
                </li>
                <li>
                  <ShieldCheck size={18} aria-hidden="true" />
                  <span>生产凭据与运行环境严格隔离，不可原地切换</span>
                </li>
                <li>
                  <ShieldCheck size={18} aria-hidden="true" />
                  <span>新国家、新渠道和预算上调必须创建新授权版本</span>
                </li>
              </ul>
            </article>
          </section>
        </>
      )}

      <footer className="data-footnote">
        <span>授权有效期：{formatTime(mandate?.expires_at)}</span>
      </footer>
    </div>
  );
}

function journeyFunnel(journeys: ProspectJourney[]) {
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

function ActivityPage({
  portfolio,
  control,
  journeys,
  health,
  onRetry,
}: {
  portfolio: ResourceState<GrowthPortfolioView>;
  control: ResourceState<GrowthControlPlaneView>;
  journeys: ResourceState<JourneyOperationsView>;
  health: ResourceState<GrowthHealth>;
  onRetry: () => void;
}) {
  if (portfolio.kind === "loading") {
    return (
      <StatePanel
        kind="loading"
        title="正在读取运行记录"
        message="同步产品、推荐方向和客户。"
      />
    );
  }
  if (portfolio.kind === "error") {
    return (
      <StatePanel
        kind="error"
        title="产品组合数据暂不可用"
        message={portfolio.message}
        onRetry={onRetry}
      />
    );
  }

  const dashboard = portfolio.data.dashboard;
  const selected = dashboard.selected_hypothesis;
  const readiness = new Map(
    dashboard.product_classification.by_readiness.map((item) => [item.status, item.count]),
  );
  const latestRun = control.kind === "ready" ? control.data.latestTeamRun : null;
  const externalSideEffects = latestRun
    ? numberFromRecord(latestRun.usage, "external_side_effect_count")
    : null;
  const isLive = dashboard.scope.execution_mode === "LIVE";

  return (
    <div className="page-stack">
      <ServiceDegradedBanner control={control} />

      <section className="hero-panel operations-hero" aria-labelledby="run-title">
        <div>
          <p className="section-kicker">当前自主增长运行</p>
          <h2 id="run-title">{dashboard.scenario?.name ?? "自主增长运行"}</h2>
          <p>AI 在授权范围内自主挑选主推方向；信息不足时不会被评分硬凑。</p>
        </div>
        <dl className="run-meta">
          <div>
            <dt>时间基准</dt>
            <dd>{isLive ? "服务端时间" : formatTime(dashboard.scenario?.clock_origin)}</dd>
          </div>
          <div>
            <dt>最近外部动作</dt>
            <dd className={externalSideEffects === 0 ? "safe-value" : undefined}>
              {externalSideEffects ?? "未报告"}
            </dd>
          </div>
          <div>
            <dt>产品目录同步</dt>
            <dd>{dashboard.catalog_sync?.status ?? "未连接"}</dd>
          </div>
        </dl>
      </section>

      <section aria-labelledby="classification-title">
        <SectionHeading
          id="classification-title"
          kicker="产品组合"
          title={`${dashboard.product_classification.product_count} 个产品`}
          aside={
            <span className="completion-label">
              <CheckCircle2 size={16} aria-hidden="true" />
              {dashboard.product_classification.evaluated_product_count}/
              {dashboard.product_classification.product_count} 已评估
            </span>
          }
        />
        <div className="metric-grid">
          <article className="metric-card total">
            <Layers3 size={20} aria-hidden="true" />
            <span>组合产品</span>
            <strong>{dashboard.product_classification.product_count}</strong>
            <small>已同步的产品</small>
          </article>
          <article className="metric-card ready">
            <CheckCircle2 size={20} aria-hidden="true" />
            <span>{readinessLabels.READY}</span>
            <strong>{readiness.get("READY") ?? 0}</strong>
            <small>全部条件达标</small>
          </article>
          <article className="metric-card review">
            <CircleAlert size={20} aria-hidden="true" />
            <span>{readinessLabels.REVIEW_REQUIRED}</span>
            <strong>{readiness.get("REVIEW_REQUIRED") ?? 0}</strong>
            <small>暂不自动推广</small>
          </article>
          <article className="metric-card blocked">
            <ShieldCheck size={20} aria-hidden="true" />
            <span>{readinessLabels.NOT_READY}</span>
            <strong>{readiness.get("NOT_READY") ?? 0}</strong>
            <small>有明确原因</small>
          </article>
        </div>
        <div className="scan-efficiency">
          <div>
            <Sparkles size={18} aria-hidden="true" />
            <span>按需加载详情</span>
          </div>
          <strong>{dashboard.product_classification.detail_loaded_product_count}</strong>
          <p>
            先判断 {dashboard.product_classification.product_count}{" "}
            份轻量索引，仅为候选产品读取完整快照。
          </p>
        </div>
      </section>

      <section className="two-column" aria-label="推荐方向与候选机会">
        <article className="surface-card selection-card">
          <SectionHeading
            kicker="AI 当前推荐"
            title="主推方向"
            aside={<Target size={22} aria-hidden="true" />}
          />
          {selected ? (
            <>
              <div className="selection-route" aria-label="产品市场路径">
                <span>{selected.application_scenario}</span>
                <Route size={18} aria-hidden="true" />
                <span>{selected.downstream_industry}</span>
                <Route size={18} aria-hidden="true" />
                <span>{selected.target_account_type}</span>
              </div>
              <dl className="selection-details">
                <div>
                  <dt>地区</dt>
                  <dd>{selected.geographic_region}</dd>
                </div>
                <div>
                  <dt>首选渠道</dt>
                  <dd>{selected.preferred_channel}</dd>
                </div>
                <div>
                  <dt>价值主张</dt>
                  <dd>{selected.value_proposition}</dd>
                </div>
                <div>
                  <dt>转化动作</dt>
                  <dd>{selected.conversion_action}</dd>
                </div>
              </dl>
              <div className="score-row">
                <span>
                  排序分 <small>只用于排序，不是成交概率</small>
                </span>
                <strong>{selected.product_market_score}</strong>
              </div>
              <div className="epistemic-row">
                <span>
                  <FileCheck2 size={16} aria-hidden="true" />
                  证据 {selected.supporting_evidence?.length ?? 0}
                </span>
                <span>
                  <AlertTriangle size={16} aria-hidden="true" />
                  未知 {selected.unknowns?.length ?? 0}
                </span>
                <span>
                  <ShieldCheck size={16} aria-hidden="true" />
                  风险 {selected.risks?.length ?? 0}
                </span>
              </div>
            </>
          ) : (
            <p className="empty-copy">还没有确定的推荐方向。</p>
          )}
        </article>

        <article className="surface-card backlog-card">
          <SectionHeading
            kicker="候选机会"
            title={`${dashboard.opportunity_backlog_count} 个候选方向`}
            aside={<Clock3 size={22} aria-hidden="true" />}
          />
          <div className="opportunity-list">
            {portfolio.data.opportunities.length ? (
              portfolio.data.opportunities.slice(0, 5).map((item, index) => (
                <div className="opportunity-row" key={item.id}>
                  <span className="rank">{index + 1}</span>
                  <div>
                    <strong>{item.hypothesis.application_scenario}</strong>
                    <small>
                      {item.hypothesis.target_account_type} · {item.hypothesis.geographic_region}
                    </small>
                  </div>
                  <StatusBadge value={item.hypothesis.status} />
                </div>
              ))
            ) : (
              <p className="empty-copy">候选机会会在 AI 评估后出现。</p>
            )}
          </div>
        </article>
      </section>

      <section aria-labelledby="journey-funnel-title">
        <SectionHeading
          id="journey-funnel-title"
          kicker="经营链路"
          title="测试、推广与客户"
          aside={
            journeys.kind === "ready" ? (
              <span className="subtle-label">状态投影，不是业务转化率</span>
            ) : undefined
          }
        />
        {journeys.kind === "loading" && (
          <StatePanel
            kind="loading"
            title="正在读取旅程"
            message="同步实验、批次、客户旅程与转人工。"
          />
        )}
        {journeys.kind === "error" && (
          <StatePanel
            kind="error"
            title="旅程数据暂不可用"
            message={journeys.message}
            onRetry={onRetry}
          />
        )}
        {journeys.kind === "ready" && journeys.data.experiments.length === 0 && (
          <StatePanel
            kind="empty"
            title="尚未创建实验"
            message="当前为空态，不表示系统已经完成客户发现或发送。"
          />
        )}
        {journeys.kind === "ready" && journeys.data.experiments.length > 0 && (
          <div className="journey-layout">
            <div className="experiment-list">
              {journeys.data.experiments.map((experiment) => {
                const graduationDecision = journeys.data.graduationDecisions.find(
                  (item) => item.experiment_id === experiment.id,
                );
                const campaigns = journeys.data.campaigns.filter(
                  (item) => item.experiment_id === experiment.id,
                );
                const campaignIds = new Set(campaigns.map((item) => item.id));
                const experimentJourneys = journeys.data.journeys.filter((item) =>
                  campaignIds.has(item.campaign_id),
                );
                return (
                  <article className="experiment-card" key={experiment.id}>
                    <div>
                      <h3>{selected?.application_scenario ?? "主推方向测试"}</h3>
                    </div>
                    <StatusBadge value={experiment.status} />
                    <dl>
                      <div>
                        <dt>目标客户数</dt>
                        <dd>{experiment.target_sample_size}</dd>
                      </div>
                      <div>
                        <dt>批次</dt>
                        <dd>{campaigns.length}</dd>
                      </div>
                      <div>
                        <dt>客户</dt>
                        <dd>{experimentJourneys.length}</dd>
                      </div>
                      <div>
                        <dt>预算上限</dt>
                        <dd>{formatMoney(experiment.experiment_budget)}</dd>
                      </div>
                    </dl>
                    <div className="graduation-summary">
                      <div>
                        <span>推广决定</span>
                        {graduationDecision ? (
                          <StatusBadge value={graduationDecision.decision} />
                        ) : (
                          <span className="muted-value">尚未形成</span>
                        )}
                      </div>
                      {graduationDecision && (
                        <>
                          <small>
                            已触达{" "}
                            {numberFromRecord(
                              graduationDecision.evidence_summary,
                              "distinct_delivered_account_count",
                            ) ?? 0}
                            家，有效结果{" "}
                            {numberFromRecord(
                              graduationDecision.evidence_summary,
                              "qualified_business_outcome_count",
                            ) ?? 0}
                            个
                          </small>
                        </>
                      )}
                    </div>
                  </article>
                );
              })}
            </div>
          </div>
        )}
      </section>

      <section aria-labelledby="strategy-title">
        <SectionHeading
          id="strategy-title"
          kicker="研究轮次"
          title="研究策略决策"
          aside={
            <span className="subtle-label">
              只读决策投影：唯一写入口是服务端确定性结算，浏览器不可写
            </span>
          }
        />
        {journeys.kind === "ready" && !journeys.data.latestStrategy && (
          <StatePanel
            kind="empty"
            title="当前研究轮次已完结或尚未开始"
            message="研究轮次结算出 INCONCLUSIVE / ITERATE / STOP 决策后才会显示。"
          />
        )}
        {journeys.kind === "ready" && journeys.data.latestStrategy && (
          <div className="strategy-panel">
            <div className="strategy-head">
              <StatusBadge value={journeys.data.latestStrategy.action} />
              <span className="mono-label">
                第 {journeys.data.latestStrategy.round_number} 轮
              </span>
            </div>
            <dl className="strategy-meta">
              <div>
                <dt>下一步</dt>
                <dd>{labelStatus(journeys.data.latestStrategy.action)}</dd>
              </div>
              <div>
                <dt>下一轮排程</dt>
                <dd>{formatTime(journeys.data.latestStrategy.next_scheduled_for)}</dd>
              </div>
              <div>
                <dt>评估时间</dt>
                <dd>{formatTime(journeys.data.latestStrategy.evaluated_at)}</dd>
              </div>
            </dl>
          </div>
        )}
      </section>

      <section aria-labelledby="program-title">
        <SectionHeading
          id="program-title"
          kicker="测试 → 持续推广"
          title="推广与持续获客"
          aside={
            journeys.kind === "ready" ? (
              <span className="subtle-label">未授权的外发仍保持阻断</span>
            ) : undefined
          }
        />
        {journeys.kind === "ready" && journeys.data.programs.length === 0 && (
          <StatePanel
            kind="empty"
            title="还没有持续推广的项目"
            message="测试通过并转为正式推广后，这里会显示持续获客情况。"
          />
        )}
        {journeys.kind === "ready" && journeys.data.programs.length > 0 && (
          <div className="program-stack">
            {journeys.data.programs.map((program) => {
              const sourceExperiment = journeys.data.experiments.find(
                (item) => item.id === program.source_experiment_id,
              );
              const graduationDecision = journeys.data.graduationDecisions.find(
                (item) => item.experiment_id === program.source_experiment_id,
              );
              const sourceCampaigns = journeys.data.campaigns.filter(
                (item) => item.experiment_id === program.source_experiment_id,
              );
              const programCampaigns = journeys.data.campaigns.filter(
                (item) => item.growth_program_id === program.id,
              );
              const programCampaignIds = new Set(programCampaigns.map((item) => item.id));
              const programJourneys = journeys.data.journeys.filter((item) =>
                programCampaignIds.has(item.campaign_id),
              );
              return (
                <article className="program-card" key={program.id}>
                  <header className="program-card-header">
                    <div>
                      <h3>{selected?.application_scenario ?? "已通过验证的主推方向"}</h3>
                    </div>
                    <div className="program-status-stack">
                      <StatusBadge value={program.status} />
                    </div>
                  </header>

                  <div className="program-metrics">
                    <div>
                      <span>推广决定</span>
                      <strong>{labelStatus(graduationDecision?.decision)}</strong>
                    </div>
                    <div>
                      <span>预算上限</span>
                      <strong>{formatMoney(program.program_budget_cap)}</strong>
                    </div>
                    <div>
                      <span>推广批次</span>
                      <strong>{programCampaigns.length}</strong>
                    </div>
                    <div>
                      <span>客户</span>
                      <strong>{programJourneys.length}</strong>
                    </div>
                  </div>

                  <div className="campaign-sequence" aria-label="测试到推广进度">
                    <div className="sequence-node complete">
                      <span>第 1 批</span>
                      <strong>测试批次</strong>
                      <small>
                        {sourceCampaigns.length} 批 · {labelStatus(sourceExperiment?.status)}
                      </small>
                    </div>
                    <ArrowRight size={20} aria-hidden="true" />
                    <div className="sequence-node current">
                      <span>第 2 批</span>
                      <strong>推广批次</strong>
                      <small>
                        {programCampaigns.length
                          ? `${programCampaigns.length} 批 · ${labelStatus(programCampaigns[0].status)}`
                          : "尚未开始"}
                      </small>
                    </div>
                  </div>

                  {programCampaigns.length > 0 && (
                    <div className="program-campaign-list">
                      {programCampaigns.map((campaign) => {
                        const campaignJourneyCount = journeys.data.journeys.filter(
                          (item) => item.campaign_id === campaign.id,
                        ).length;
                        return (
                          <div key={campaign.id}>
                            <span>
                              第 {campaign.batch_ordinal} 批
                            </span>
                            <strong>
                              {campaignJourneyCount}/{campaign.target_count} 客户 ·{" "}
                              {labelStatus(campaign.status)}
                            </strong>
                          </div>
                        );
                      })}
                    </div>
                  )}

                </article>
              );
            })}
          </div>
        )}

        {journeys.kind === "ready" && (
          <div className="decision-matrix" aria-label="推广决定">
            {graduationDecisionKinds.map(({ kind, title, explanation }) => {
              const matches = journeys.data.graduationDecisions.filter(
                (decision) => decision.decision === kind,
              );
              return (
                <article key={kind} className={matches.length ? "observed" : undefined}>
                  <div>
                    <strong>{title}</strong>
                  </div>
                  <b>{matches.length}</b>
                  <p>{explanation}</p>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <section aria-labelledby="team-run-title">
        <SectionHeading id="team-run-title" kicker="AI 团队" title="最近运行" />
        {control.kind === "loading" && (
          <StatePanel
            kind="loading"
            title="正在读取运行状态"
            message="同步最近一次运行记录。"
          />
        )}
        {control.kind === "error" && (
          <StatePanel
            kind="error"
            title="运行状态暂不可确认"
            message={control.message}
            onRetry={onRetry}
          />
        )}
        {control.kind === "ready" && (
          <article className="surface-card run-summary-card">
            <div className="card-title-row">
              <div className="card-icon">
                <Workflow size={20} aria-hidden="true" />
              </div>
              <StatusBadge value={control.data.latestTeamRun?.status} />
            </div>
            {control.data.latestTeamRun ? (
              <dl className="compact-definitions">
                <div>
                  <dt>最近运行</dt>
                  <dd>{labelStatus(control.data.latestTeamRun.status)}</dd>
                </div>
                <div>
                  <dt>最后更新</dt>
                  <dd>{formatTime(control.data.latestTeamRun.updated_at)}</dd>
                </div>
              </dl>
            ) : (
              <p className="empty-copy">还没有运行记录。</p>
            )}
          </article>
        )}
      </section>

      <footer className="data-footnote">
        <span>最后组合快照：{formatTime(dashboard.latest_portfolio_snapshot?.created_at)}</span>
        <span>
          Growth API：
          {health.kind === "ready" ? `${health.data.service} · ${health.data.phase}` : "状态未确认"}
        </span>
      </footer>
    </div>
  );
}


function ResultsPage({
  journeys,
  providerHealth,
  budgetStatus,
  onRetry,
}: {
  journeys: ResourceState<JourneyOperationsView>;
  providerHealth: ResourceState<ProviderHealthView>;
  budgetStatus: ResourceState<BudgetStatusView>;
  onRetry: () => void;
}) {
  const [selectedJourney, setSelectedJourney] = useState<{
    journeyId: string;
    scope: JourneyScope;
    triggerId: string;
  } | null>(null);
  const [inspection, setInspection] = useState<ResourceState<JourneyInspection>>({
    kind: "loading",
  });
  const inspectionController = useRef<AbortController | null>(null);
  const inspectionPanelRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    inspectionController.current?.abort();
    setSelectedJourney(null);
    setInspection({ kind: "loading" });
  }, [journeys]);

  useEffect(
    () => () => {
      inspectionController.current?.abort();
    },
    [],
  );

  const loadInspection = useCallback(
    async (selection: { journeyId: string; scope: JourneyScope; triggerId: string }) => {
      inspectionController.current?.abort();
      const controller = new AbortController();
      inspectionController.current = controller;
      setSelectedJourney(selection);
      setInspection({ kind: "loading" });
      try {
        const data = await getProspectJourneyInspection(
          selection.journeyId,
          selection.scope,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setInspection({ kind: "ready", data });
        window.requestAnimationFrame(() => inspectionPanelRef.current?.focus());
      } catch (error) {
        if (controller.signal.aborted) return;
        setInspection({ kind: "error", message: errorMessage(error) });
        window.requestAnimationFrame(() => inspectionPanelRef.current?.focus());
      }
    },
    [],
  );

  const closeInspection = () => {
    const triggerId = selectedJourney?.triggerId;
    inspectionController.current?.abort();
    setSelectedJourney(null);
    if (triggerId) {
      window.requestAnimationFrame(() => document.getElementById(triggerId)?.focus());
    }
  };

  const handleInspect = (journey: ProspectJourney) => {
    if (selectedJourney?.journeyId === journey.id) {
      closeInspection();
      return;
    }
    void loadInspection({
      journeyId: journey.id,
      scope: journeyScope(journey),
      triggerId: `results-journey-trigger-${journey.id}`,
    });
  };

  if (journeys.kind === "loading") {
    return (
      <StatePanel
        kind="loading"
        title="正在读取经营结果"
        message="同步客户旅程、触达与预算。"
      />
    );
  }
  if (journeys.kind === "error") {
    return (
      <StatePanel
        kind="error"
        title="经营结果暂不可用"
        message={journeys.message}
        onRetry={onRetry}
      />
    );
  }

  const funnel = journeyFunnel(journeys.data.journeys);
  const verifiedJourneys = journeys.data.journeys.filter(
    (journey) => journey.account_gate_status === "PASS" && Boolean(journey.legal_entity_key),
  );
  const sentCount = journeys.data.journeys.filter((journey) =>
    ["SENT", "ENGAGED", "HANDOFF", "CONVERTED", "CLOSED_NO_RESPONSE", "CLOSED_NOT_CONVERTED", "DO_NOT_CONTACT"].includes(
      journey.status,
    ),
  ).length;
  const engagedCount = journeys.data.journeys.filter(
    (journey) => journey.latest_engagement_event_id !== null,
  ).length;

  return (
    <div className="page-stack">
      <section className="hero-panel results-hero" aria-labelledby="results-title">
        <div>
          <p className="section-kicker">经营结果</p>
          <h2 id="results-title">获客进展</h2>
          <p>从企业发现、验证、触达到客户回应的完整进展；每一项均来自服务端确认的记录。</p>
        </div>
        <div className="handoff-summary">
          <div>
            <strong>{verifiedJourneys.length}</strong>
            <span>验证通过客户</span>
          </div>
          <div>
            <strong>{sentCount}</strong>
            <span>已触达</span>
          </div>
          <div>
            <strong>{engagedCount}</strong>
            <span>客户回应</span>
          </div>
        </div>
      </section>

      <section aria-labelledby="funnel-title">
        <SectionHeading
          id="funnel-title"
          kicker="获客漏斗"
          title="从发现到成交"
          aside={<span className="subtle-label">状态投影，不是业务转化率</span>}
        />
        <div className="funnel-track">
          {funnel.map((item, index) => (
            <div className="funnel-step" key={item.label}>
              <span className="funnel-index">{index + 1}</span>
              <div>
                <strong>{item.value}</strong>
                <small>{item.label}</small>
              </div>
              {index < funnel.length - 1 && <ChevronRight size={16} aria-hidden="true" />}
            </div>
          ))}
        </div>
      </section>

      <section aria-labelledby="verified-journeys-title">
        <SectionHeading
          id="verified-journeys-title"
          kicker="验证通过客户"
          title="专属页面"
          aside={
            <span className="subtle-label">必备条件已达标 · {verifiedJourneys.length} 个</span>
          }
        />
        {verifiedJourneys.length === 0 && (
          <StatePanel
            kind="empty"
            title="尚未有验证通过的客户"
            message="服务端尚未创建验证通过的客户旅程，也未创建专属页面；候选不会被前端升级为客户。"
          />
        )}
        {verifiedJourneys.length > 0 && (
          <div className="verified-journey-list">
            {verifiedJourneys.map((journey) => {
              const expanded = selectedJourney?.journeyId === journey.id;
              return (
                <article className="verified-journey-card" key={journey.id}>
                  <div className="verified-journey-card-header">
                    <div>
                      <p className="section-kicker">必备条件已达标</p>
                      <h3>{accountName(journey)}</h3>
                    </div>
                    <StatusBadge value={journey.status} />
                  </div>
                  <dl className="verified-journey-meta">
                    <div>
                      <dt>能否发送</dt>
                      <dd>{labelStatus(journey.delivery_readiness)}</dd>
                    </div>
                    <div>
                      <dt>专属页</dt>
                      <dd>{journey.personalized_page_version_id ? "已关联服务端页面" : "尚未创建"}</dd>
                    </div>
                  </dl>
                  <p className="read-only-note">
                    <LockKeyhole size={15} aria-hidden="true" />
                    {journey.personalized_page_version_id
                      ? "页面仅按服务端详情与预览许可展示。"
                      : "客户已验证，但服务端尚未创建专属页面。"}
                  </p>
                  <button
                    id={`results-journey-trigger-${journey.id}`}
                    type="button"
                    className="secondary-button verified-journey-action"
                    onClick={() => handleInspect(journey)}
                    aria-expanded={expanded}
                    aria-controls="journey-inspection-panel"
                  >
                    <Eye size={17} aria-hidden="true" />
                    {expanded ? "收起客户与页面" : "查看客户与页面"}
                  </button>
                </article>
              );
            })}
          </div>
        )}

        {selectedJourney && (
          <JourneyInspectionPanel
            state={inspection}
            panelRef={inspectionPanelRef}
            onClose={closeInspection}
            onRetry={() => void loadInspection(selectedJourney)}
          />
        )}
      </section>

      <section aria-labelledby="provider-health-title">
        <SectionHeading
          id="provider-health-title"
          kicker="触达与预算"
          title="发送链路与预算"
          aside={<span className="scope-note">只统计已持久化的记录</span>}
        />
        <div className="two-column provider-dashboard">
          <article className="surface-card provider-health-card">
            <div className="card-title-row">
              <div className="card-icon">
                <Activity size={20} aria-hidden="true" />
              </div>
              {providerHealth.kind === "ready" && (
                <span
                  className={`health-dot ${providerHealth.data.runtime.healthy ? "ok" : "bad"}`}
                >
                  {providerHealth.data.runtime.healthy ? "运行健康" : "运行异常"}
                </span>
              )}
            </div>
            <h3>发送渠道状态</h3>
            {providerHealth.kind === "loading" && (
              <StatePanel
                kind="loading"
                title="正在读取发送渠道状态"
                message="同步发送情况。"
              />
            )}
            {providerHealth.kind === "error" && (
              <StatePanel
                kind="error"
                title="发送渠道状态暂不可读"
                message={providerHealth.message}
                onRetry={onRetry}
              />
            )}
            {providerHealth.kind === "ready" && (
              <>
                <dl className="compact-definitions">
                  <div>
                    <dt>最近活动</dt>
                    <dd>{formatTime(providerHealth.data.runtime.last_heartbeat_at)}</dd>
                  </div>
                </dl>
                {providerHealth.data.providers.length ? (
                  <table className="provider-table">
                    <thead>
                      <tr>
                        <th>渠道</th>
                        <th>已送达</th>
                        <th>已发送</th>
                        <th>失败</th>
                        <th>事件</th>
                        <th>最后活动</th>
                      </tr>
                    </thead>
                    <tbody>
                      {providerHealth.data.providers.map((provider) => (
                        <tr key={provider.provider_id}>
                          <td>
                            <strong>{provider.provider_id}</strong>
                          </td>
                          <td>{provider.delivered}</td>
                          <td>{provider.sent}</td>
                          <td>{provider.failed}</td>
                          <td>{provider.event_count}</td>
                          <td>{formatTime(provider.last_activity_at)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="empty-copy">当前尚无触达记录。</p>
                )}
                {providerHealth.data.recent_receipts.length > 0 && (
                  <details className="receipts-details">
                    <summary>最近发送记录（{providerHealth.data.recent_receipts.length}）</summary>
                    <ul className="receipt-list">
                      {providerHealth.data.recent_receipts.map((receipt) => (
                        <li key={`${receipt.journey_id}-${receipt.attempted_at}`}>
                          <span>
                            <strong>{compactRef(receipt.journey_id)}</strong>
                            <small>{receipt.provider_id}</small>
                          </span>
                          <span>
                            <StatusBadge value={receipt.status} />
                            <small>
                              {compactRef(receipt.provider_delivery_ref, 10)} ·{" "}
                              {compactRef(receipt.provider_receipt_ref, 10)}
                            </small>
                          </span>
                          <time>{formatTime(receipt.attempted_at)}</time>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </>
            )}
          </article>
          <article className="surface-card budget-card">
            <div className="card-title-row">
              <div className="card-icon">
                <Wallet size={20} aria-hidden="true" />
              </div>
              {budgetStatus.kind === "ready" && (
                <span
                  className={`budget-state ${
                    budgetStatus.data.budget_state === "EXHAUSTED"
                      ? "exhausted"
                      : budgetStatus.data.budget_state === "NO_MANDATE"
                        ? "empty"
                        : "ok"
                  }`}
                >
                  {budgetStatus.data.budget_state === "EXHAUSTED"
                    ? "预算已耗尽"
                    : budgetStatus.data.budget_state === "NO_MANDATE"
                      ? "未激活授权"
                      : "预算充足"}
                </span>
              )}
            </div>
            <h3>预算占用</h3>
            {budgetStatus.kind === "loading" && (
              <StatePanel
                kind="loading"
                title="正在读取预算状态"
                message="汇总预留与活动授权上限。"
              />
            )}
            {budgetStatus.kind === "error" && (
              <StatePanel
                kind="error"
                title="预算状态暂不可读"
                message={budgetStatus.message}
                onRetry={onRetry}
              />
            )}
            {budgetStatus.kind === "ready" &&
              (budgetStatus.data.budget_state === "NO_MANDATE" ? (
                <p className="empty-copy">尚未激活授权；激活后这里展示预算占用与耗尽信号。</p>
              ) : (
                <>
                  <dl className="compact-definitions">
                    <div>
                      <dt>授权</dt>
                      <dd>{compactRef(budgetStatus.data.mandate_id)}</dd>
                    </div>
                    <div>
                      <dt>总预算</dt>
                      <dd>
                        {formatMoney(budgetStatus.data.total_budget)} {budgetStatus.data.currency}
                      </dd>
                    </div>
                    <div>
                      <dt>已预留 / 笔数</dt>
                      <dd>
                        {formatMoney(budgetStatus.data.reserved_total)} {budgetStatus.data.currency}{" "}
                        · {budgetStatus.data.reservation_count} 笔
                      </dd>
                    </div>
                    <div>
                      <dt>预算周期</dt>
                      <dd>{budgetStatus.data.budget_period ?? "未配置"}</dd>
                    </div>
                    <div>
                      <dt>更新时间</dt>
                      <dd>{formatTime(budgetStatus.data.updated_at)}</dd>
                    </div>
                  </dl>
                  {budgetStatus.data.budget_state === "EXHAUSTED" && (
                    <p className="inline-warning" role="note">
                      <AlertTriangle size={15} aria-hidden="true" />
                      预留已达授权上限：确定性决策将建议暂停，直到预算释放或上调。
                    </p>
                  )}
                </>
              ))}
          </article>
        </div>
      </section>

      <footer className="data-footnote">
        <span>预算与触达数据每 30 秒自动刷新。</span>
      </footer>
    </div>
  );
}

type HandoffFilter = "ACTIONABLE" | "SALES" | "EXCEPTION" | "RESOLVED";

type JourneyScope = GrowthPortfolioView["dashboard"]["scope"];
type JourneyInspection = {
  detail: ProspectJourneyDetail;
  timeline: ProspectJourneyTimelineEntry[];
};

const reviewHandoffTypes = new Set([
  "ACCOUNT_REVIEW",
  "DATA_REVIEW",
  "TECHNICAL_REVIEW",
  "POLICY_REVIEW",
]);

const handoffResolutionLabels: Record<HandoffResolutionAction, string> = {
  RESUME_SCREENING: "信息已确认，继续跟进",
  EXCLUDE: "确认不适合，排除",
  CONVERT: "标记为已成交",
  CLOSE_NOT_CONVERTED: "关闭，未成交",
};

const timelineTypeLabels: Record<string, string> = {
  AUDIT_EVENT: "操作记录",
  BUDGET_RESERVATION: "预算占用",
  CHANNEL_ENDPOINT: "渠道",
  DELIVERY_ATTEMPT: "发送",
  ENGAGEMENT_EVENT: "客户动作",
  EVIDENCE: "证据",
  FOLLOWUP_SCHEDULE: "跟进",
  FREQUENCY_RESERVATION: "频率限制",
  GATE_RESULT: "必备条件",
  HANDOFF: "人工处理",
  JOURNEY: "客户状态",
  MESSAGE_VERSION: "消息",
  PAGE_VERSION: "Showra 页面",
  POLICY_DECISION: "策略判断",
  SCORE_COMPONENT: "排序分",
  STOP_LATCH: "自动停止",
};

function handoffScope(handoff: Handoff): JourneyScope {
  return {
    execution_mode: handoff.execution_mode,
    simulation: handoff.simulation,
    scenario_id: handoff.scenario_id,
  };
}

function resolutionChoices(handoff: Handoff): HandoffResolutionAction[] {
  if (reviewHandoffTypes.has(handoff.handoff_type)) return ["RESUME_SCREENING", "EXCLUDE"];
  if (salesHandoffTypes.has(handoff.handoff_type)) return ["CONVERT", "CLOSE_NOT_CONVERTED"];
  return [];
}

function timelineSummary(entry: ProspectJourneyTimelineEntry): string {
  return (
    stringFromRecord(entry.resource, [
      "event_type",
      "status",
      "decision",
      "action",
      "handoff_type",
      "gate_code",
      "component_code",
      "error_code",
    ]) ?? `资源 ${compactRef(entry.resource_id, 10)}`
  );
}

const verificationScope = "ENTITY_IDENTITY";
const discoveryScopes = new Set(["DIRECT_CHAIN", "MAKE_BUY", "DEMAND"]);

type EvidenceChain = {
  key: "verification" | "discovery";
  kicker: string;
  title: string;
  evidence: Array<Record<string, unknown>>;
  gates: Array<Record<string, unknown>>;
};

function evidenceRef(evidence: Record<string, unknown>): string | null {
  return stringFromRecord(evidence, ["evidence_ref", "ref", "id"]);
}

function buildEvidenceChains(detail: ProspectJourneyDetail): EvidenceChain[] {
  const chains: EvidenceChain[] = [
    {
      key: "verification",
      kicker: "验证链",
      title: "企业主体身份",
      evidence: [],
      gates: [],
    },
    {
      key: "discovery",
      kicker: "发现链",
      title: "采购链条与需求信号",
      evidence: [],
      gates: [],
    },
  ];
  for (const evidence of detail.evidence_objects) {
    const scope = stringFromRecord(evidence, ["scope"]);
    if (scope === verificationScope) chains[0].evidence.push(evidence);
    else if (scope && discoveryScopes.has(scope)) chains[1].evidence.push(evidence);
  }
  const chainRefs = chains.map((chain) => {
    const refs = new Set<string>();
    for (const evidence of chain.evidence) {
      const ref = evidenceRef(evidence);
      if (ref) refs.add(ref);
    }
    return refs;
  });
  for (const gate of detail.gate_results) {
    const refs = Array.isArray(gate.evidence_refs)
      ? gate.evidence_refs.filter((item): item is string => typeof item === "string")
      : [];
    const target = chainRefs.findIndex((chainRefSet) => refs.some((ref) => chainRefSet.has(ref)));
    if (target >= 0) chains[target].gates.push(gate);
  }
  return chains.filter((chain) => chain.evidence.length > 0 || chain.gates.length > 0);
}

function EvidenceChainSection({ detail }: { detail: ProspectJourneyDetail }) {
  const chains = buildEvidenceChains(detail);
  if (chains.length === 0) return null;
  return (
    <div className="evidence-chains" aria-label="双来源链：验证链与发现链">
      {chains.map((chain) => (
        <article className="evidence-chain" key={chain.key}>
          <div className="chain-header">
            <p className="section-kicker">{chain.kicker}</p>
            <h3>{chain.title}</h3>
          </div>
          {chain.gates.length > 0 && (
            <div className="chain-gates" aria-label={`${chain.kicker}必备条件结果`}>
              {chain.gates.map((gate) => (
                <div className="gate-row" key={String(gate.id ?? gate.input_hash ?? "gate")}>
                  <div className="gate-row-head">
                    <span className="mono-label">{String(gate.gate_code ?? "GATE")}</span>
                    <StatusBadge value={stringFromRecord(gate, ["outcome"])} />
                  </div>
                  {Array.isArray(gate.reason_codes) && gate.reason_codes.length > 0 && (
                    <div className="reason-list" aria-label="门槛原因">
                      {gate.reason_codes
                        .filter((item): item is string => typeof item === "string")
                        .map((code) => (
                          <span key={code}>{code}</span>
                        ))}
                    </div>
                  )}
                  {Array.isArray(gate.evidence_refs) && gate.evidence_refs.length > 0 && (
                    <div className="evidence-chips" aria-label="门槛依据">
                      {gate.evidence_refs
                        .filter((item): item is string => typeof item === "string")
                        .map((ref) => (
                          <span className="evidence-chip" key={ref}>
                            {compactRef(ref)}
                          </span>
                        ))}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
          {chain.evidence.length === 0 ? (
            <p className="empty-copy">该链尚无持久化证据对象。</p>
          ) : (
            <ol className="chain-evidence">
              {chain.evidence.map((evidence) => {
                const ref = evidenceRef(evidence);
                const excerpt = stringFromRecord(evidence, ["excerpt", "object_value"]);
                return (
                  <li key={ref ?? String(evidence.id ?? "evidence")}>
                    <div>
                      <span className="mono-label">
                        {stringFromRecord(evidence, ["scope", "predicate"]) ?? "EVIDENCE"}
                      </span>
                      <strong>
                        {excerpt ? truncate(excerpt, 96) : ref ? "证据已入库" : "证据对象"}
                      </strong>
                      <small>
                        {stringFromRecord(evidence, ["provider_name", "source_type"]) ?? "未知来源"}
                        {numberFromRecord(evidence, "confidence") != null
                          ? ` · 置信度 ${Math.round(numberFromRecord(evidence, "confidence")! * 100)}%`
                          : ""}
                        {stringFromRecord(evidence, ["fetched_at", "observed_at"])
                          ? ` · ${formatTime(stringFromRecord(evidence, ["fetched_at", "observed_at"]))}`
                          : ""}
                        {ref ? ` · ${compactRef(ref, 12)}` : ""}
                      </small>
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        </article>
      ))}
    </div>
  );
}

function JourneyPageVersions({ detail }: { detail: ProspectJourneyDetail }) {
  if (detail.page_versions.length === 0) {
    return (
      <div className="journey-page-versions" aria-labelledby="journey-pages-title">
        <div>
          <p className="section-kicker">客户专属页</p>
          <h3 id="journey-pages-title">尚未创建页面版本</h3>
        </div>
        <p className="empty-copy">
          服务端尚未为这个客户创建专属页面；候选状态不会被前端解释成页面。
        </p>
      </div>
    );
  }

  const pages = [...detail.page_versions].sort((left, right) => right.version - left.version);
  return (
    <div className="journey-page-versions" aria-labelledby="journey-pages-title">
      <div className="journey-page-heading">
        <div>
          <p className="section-kicker">客户专属页</p>
          <h3 id="journey-pages-title">受控页面版本</h3>
        </div>
        <span className="subtle-label">只读 · {pages.length} 个版本</span>
      </div>
      <div className="journey-page-list">
        {pages.map((page) => {
          const previewUrl = controlledPreviewUrl(page);
          const current = detail.personalized_page_version_id === page.id;
          return (
            <article className="journey-page-card" key={page.id}>
              <div className="journey-page-card-header">
                <div>
                  <span className="mono-label">页面 v{page.version}</span>
                  <strong>{page.template_version || "模板版本未返回"}</strong>
                </div>
                <div className="journey-page-badges">
                  {current && <span className="current-page-label">当前版本</span>}
                  <StatusBadge value={page.status} />
                </div>
              </div>
              <dl className="journey-page-meta">
                <div>
                  <dt>版本</dt>
                  <dd>v{page.version}</dd>
                </div>
                <div>
                  <dt>模板</dt>
                  <dd>{page.template_version || "未返回"}</dd>
                </div>
                <div>
                  <dt>状态</dt>
                  <dd>{labelStatus(page.status)}</dd>
                </div>
                <div>
                  <dt>有效期</dt>
                  <dd>{formatTime(page.expires_at)}</dd>
                </div>
              </dl>
              <div className="controlled-page-row">
                <span
                  className={
                    page.public_access ? "controlled-page-label warning" : "controlled-page-label"
                  }
                >
                  {page.public_access ? (
                    <AlertTriangle size={15} aria-hidden="true" />
                  ) : (
                    <LockKeyhole size={15} aria-hidden="true" />
                  )}
                  {page.public_access ? "公开状态异常" : "受控预览 · 非公开"}
                </span>
                {previewUrl ? (
                  <a
                    className="secondary-button journey-preview-link"
                    href={previewUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label={`在新窗口预览 ${accountName(detail)} 专属页 v${page.version}`}
                  >
                    <ExternalLink size={16} aria-hidden="true" />
                    新窗口预览
                  </a>
                ) : (
                  <span className="preview-unavailable">
                    {page.status !== "READY"
                      ? "页面未处于 READY，暂不提供预览。"
                      : "服务端未授权预览；前端不会使用内容引用拼接地址。"}
                  </span>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}

function JourneyInspectionPanel({
  state,
  panelRef,
  onClose,
  onRetry,
}: {
  state: ResourceState<JourneyInspection>;
  panelRef: React.RefObject<HTMLElement | null>;
  onClose: () => void;
  onRetry: () => void;
}) {
  return (
    <section
      className="surface-card journey-inspection"
      id="journey-inspection-panel"
      aria-labelledby="journey-inspection-title"
      ref={panelRef}
      tabIndex={-1}
      aria-keyshortcuts="Escape"
      onKeyDown={(event) => {
        if (event.key === "Escape") {
          event.preventDefault();
          onClose();
        }
      }}
    >
      <div className="inspection-header">
        <div>
          <p className="section-kicker">可追溯客户旅程</p>
          <h2 id="journey-inspection-title">
            {state.kind === "ready" ? accountName(state.data.detail) : "客户详情"}
          </h2>
        </div>
        <button type="button" className="text-button" onClick={onClose}>
          关闭详情
        </button>
      </div>

      {state.kind === "loading" && (
        <StatePanel kind="loading" title="正在读取客户详情" message="同步详情与持久时间线。" />
      )}
      {state.kind === "error" && (
        <StatePanel
          kind="error"
          title="客户详情暂不可用"
          message={state.message}
          onRetry={onRetry}
        />
      )}
      {state.kind === "ready" && (
        <div className="inspection-content">
          <dl className="inspection-summary">
            <div>
              <dt>旅程状态</dt>
              <dd>
                <StatusBadge value={state.data.detail.status} />
              </dd>
            </div>
            <div>
              <dt>必备条件</dt>
              <dd>{state.data.detail.account_gate_status}</dd>
            </div>
            <div>
              <dt>机会排序分</dt>
              <dd>
                {state.data.detail.account_match_score} · {state.data.detail.priority_band}
              </dd>
            </div>
            <div>
              <dt>能否发送</dt>
              <dd>{labelStatus(state.data.detail.delivery_readiness)}</dd>
            </div>
            <div>
              <dt>证据 / 门槛</dt>
              <dd>
                {state.data.detail.evidence_objects.length} /{" "}
                {state.data.detail.gate_results.length}
              </dd>
            </div>
            <div>
              <dt>未知项 / 风险</dt>
              <dd>
                {state.data.detail.unknowns.length} / {state.data.detail.risks.length}
              </dd>
            </div>
          </dl>

          <div className="inspection-ledger" aria-label="客户持久资源摘要">
            <span>评分构成 {state.data.detail.score_components.length}</span>
            <span>企业渠道 {state.data.detail.channel_endpoints.length}</span>
            <span>页面版本 {state.data.detail.page_versions.length}</span>
            <span>消息版本 {state.data.detail.message_versions.length}</span>
            <span>策略决策 {state.data.detail.policy_decisions.length}</span>
            <span>发送尝试 {state.data.detail.delivery_attempts.length}</span>
            <span>行为事件 {state.data.detail.engagement_events.length}</span>
            <span>跟进计划 {state.data.detail.followup_schedules.length}</span>
          </div>

          <EvidenceChainSection detail={state.data.detail} />

          <JourneyPageVersions detail={state.data.detail} />

          <div className="journey-timeline-block">
            <div>
              <p className="section-kicker">持久时间线</p>
              <h3>从发现到处理的服务端记录</h3>
            </div>
            {state.data.timeline.length === 0 ? (
              <p className="empty-copy">当前客户没有可展示的时间线记录。</p>
            ) : (
              <ol className="journey-timeline">
                {state.data.timeline.map((entry) => (
                  <li key={`${entry.resource_type}:${entry.resource_id}`}>
                    <span className="timeline-marker" aria-hidden="true" />
                    <div>
                      <span>{timelineTypeLabels[entry.resource_type] ?? entry.resource_type}</span>
                      <strong>{timelineSummary(entry)}</strong>
                      <small>
                        {formatTime(entry.occurred_at)} · {compactRef(entry.resource_id, 12)}
                      </small>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </div>
          <p className="read-only-note">
            <ShieldCheck size={15} aria-hidden="true" />
            排序分仅用于资源排序，不表示采购或成交概率；详情与时间线均按运行场景
            精确读取。
          </p>
        </div>
      )}
    </section>
  );
}

function ActionsPage({
  journeys,
  canHandle,
  actorId,
  onRetry,
}: {
  journeys: ResourceState<JourneyOperationsView>;
  canHandle: boolean;
  actorId: number | string;
  onRetry: () => void;
}) {
  const [filter, setFilter] = useState<HandoffFilter>("ACTIONABLE");
  const [handoffOverrides, setHandoffOverrides] = useState<Record<string, Handoff>>({});
  const [journeyOverrides, setJourneyOverrides] = useState<Record<string, ProspectJourney>>({});
  const [selectedResolution, setSelectedResolution] = useState<
    Record<string, HandoffResolutionAction>
  >({});
  const [selectedJourney, setSelectedJourney] = useState<{
    journeyId: string;
    scope: JourneyScope;
    triggerId: string;
  } | null>(null);
  const [inspection, setInspection] = useState<ResourceState<JourneyInspection>>({
    kind: "loading",
  });
  const [pendingHandoffId, setPendingHandoffId] = useState<string | null>(null);
  const [commandNotice, setCommandNotice] = useState<{
    kind: "success" | "error" | "busy";
    message: string;
  } | null>(null);
  const inspectionController = useRef<AbortController | null>(null);
  const mutationController = useRef<AbortController | null>(null);
  const commandKeys = useRef(new Map<string, string>());
  const inspectionPanelRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    setHandoffOverrides({});
    setJourneyOverrides({});
  }, [journeys]);

  useEffect(
    () => () => {
      inspectionController.current?.abort();
      mutationController.current?.abort();
    },
    [],
  );

  const displayedHandoffs = useMemo(() => {
    if (journeys.kind !== "ready") return [];
    return journeys.data.handoffs.map((handoff) => handoffOverrides[handoff.id] ?? handoff);
  }, [handoffOverrides, journeys]);
  const displayedJourneys = useMemo(() => {
    if (journeys.kind !== "ready") return [];
    return journeys.data.journeys.map((journey) => journeyOverrides[journey.id] ?? journey);
  }, [journeyOverrides, journeys]);

  const filtered = useMemo(() => {
    return displayedHandoffs
      .filter((handoff) => {
        if (filter === "ACTIONABLE")
          return handoff.status === "OPEN" || handoff.status === "ACCEPTED";
        if (filter === "SALES") return salesHandoffTypes.has(handoff.handoff_type);
        if (filter === "EXCEPTION") return !salesHandoffTypes.has(handoff.handoff_type);
        return handoff.status === "RESOLVED" || handoff.status === "CANCELLED";
      })
      .sort((a, b) => b.priority - a.priority);
  }, [displayedHandoffs, filter]);

  const loadInspection = useCallback(
    async (selection: { journeyId: string; scope: JourneyScope; triggerId: string }) => {
      inspectionController.current?.abort();
      const controller = new AbortController();
      inspectionController.current = controller;
      setSelectedJourney(selection);
      setInspection({ kind: "loading" });
      try {
        const data = await getProspectJourneyInspection(
          selection.journeyId,
          selection.scope,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setInspection({ kind: "ready", data });
        window.requestAnimationFrame(() => inspectionPanelRef.current?.focus());
      } catch (error) {
        if (controller.signal.aborted) return;
        setInspection({ kind: "error", message: errorMessage(error) });
        window.requestAnimationFrame(() => inspectionPanelRef.current?.focus());
      }
    },
    [],
  );

  const handleInspect = (handoff: Handoff) => {
    if (!handoff.journey_id) return;
    if (selectedJourney?.journeyId === handoff.journey_id) {
      inspectionController.current?.abort();
      setSelectedJourney(null);
      return;
    }
    void loadInspection({
      journeyId: handoff.journey_id,
      scope: handoffScope(handoff),
      triggerId: `journey-trigger-${handoff.id}`,
    });
  };

  const closeInspection = () => {
    const triggerId = selectedJourney?.triggerId;
    inspectionController.current?.abort();
    setSelectedJourney(null);
    if (triggerId) {
      window.requestAnimationFrame(() => document.getElementById(triggerId)?.focus());
    }
  };

  const executeHandoffCommand = (handoff: Handoff, action?: HandoffResolutionAction) => {
    if (!canHandle || pendingHandoffId) return;
    mutationController.current?.abort();
    const controller = new AbortController();
    mutationController.current = controller;
    const operation = action ? `resolve:${action}` : "accept";
    const keyIdentity = `${handoff.id}:${operation}`;
    const key =
      commandKeys.current.get(keyIdentity) ?? idempotencyKey(`handoff:${operation}:${handoff.id}`);
    commandKeys.current.set(keyIdentity, key);
    setPendingHandoffId(handoff.id);
    setCommandNotice({
      kind: "busy",
      message: action ? "正在提交处理…" : "正在处理…",
    });

    void (async () => {
      try {
        const scope = handoffScope(handoff);
        const response = action
          ? await resolveGrowthHandoff(handoff.id, scope, action, key, controller.signal)
          : await acceptGrowthHandoff(handoff.id, scope, key, controller.signal);
        if (controller.signal.aborted) return;
        setHandoffOverrides((current) => ({
          ...current,
          [response.handoff.id]: response.handoff,
        }));
        if (response.journey) {
          setJourneyOverrides((current) => ({
            ...current,
            [response.journey!.id]: response.journey!,
          }));
        }
        commandKeys.current.delete(keyIdentity);
        const account = accountName(
          response.journey ??
            displayedJourneys.find((journey) => journey.id === response.handoff.journey_id),
        );
        setCommandNotice({
          kind: "success",
          message: response.replayed
            ? `${account}：已恢复同一幂等命令的服务端结果。`
            : action
              ? `${account}：任务已按“${handoffResolutionLabels[action]}”处理。`
              : `${account}：任务已分配给你。`,
        });
        if (selectedJourney && response.journey?.id === selectedJourney.journeyId) {
          void loadInspection(selectedJourney);
        }
      } catch (error) {
        if (controller.signal.aborted) return;
        setCommandNotice({ kind: "error", message: errorMessage(error) });
      } finally {
        if (!controller.signal.aborted) setPendingHandoffId(null);
      }
    })();
  };

  if (journeys.kind === "loading") {
    return (
      <StatePanel
        kind="loading"
        title="正在读取待处理任务"
        message="只加载客户机会和可行动业务例外。"
      />
    );
  }
  if (journeys.kind === "error") {
    return (
      <StatePanel
        kind="error"
        title="待处理列表暂不可用"
        message={journeys.message}
        onRetry={onRetry}
      />
    );
  }

  const journeyMap = new Map(displayedJourneys.map((journey) => [journey.id, journey]));
  const actionableCount = displayedHandoffs.filter(
    (item) => item.status === "OPEN" || item.status === "ACCEPTED",
  ).length;
  const salesCount = displayedHandoffs.filter((item) =>
    salesHandoffTypes.has(item.handoff_type),
  ).length;
  const exceptionCount = displayedHandoffs.filter(
    (item) => !salesHandoffTypes.has(item.handoff_type),
  ).length;

  return (
    <div className="page-stack">
      <section className="hero-panel handoff-hero" aria-labelledby="handoff-title">
        <div>
          <p className="section-kicker">我该做什么</p>
          <h2 id="handoff-title">需要您处理的客户与例外</h2>
          <p>这里只呈现需要您处理的客户动作与业务例外；其余由系统自主处理。</p>
        </div>
        <div className="handoff-summary">
          <div>
            <strong>{actionableCount}</strong>
            <span>待处理</span>
          </div>
          <div>
            <strong>{salesCount}</strong>
            <span>热机会</span>
          </div>
          <div>
            <strong>{exceptionCount}</strong>
            <span>业务例外</span>
          </div>
        </div>
      </section>

      <section aria-labelledby="handoff-list-title">
        <SectionHeading
          id="handoff-list-title"
          kicker="待我处理"
          title="待处理列表"
          aside={<span className="subtle-label">读取待处理状态</span>}
        />
        <div className="filter-tabs" role="group" aria-label="筛选待处理任务">
          {(
            [
              ["ACTIONABLE", "待处理"],
              ["SALES", "热机会"],
              ["EXCEPTION", "业务例外"],
              ["RESOLVED", "已结束"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={filter === value ? "active" : undefined}
              aria-pressed={filter === value}
              onClick={() => setFilter(value)}
            >
              {label}
            </button>
          ))}
        </div>

        {commandNotice && (
          <p
            className={`form-message ${
              commandNotice.kind === "error"
                ? "error"
                : commandNotice.kind === "success"
                  ? "success"
                  : "pending"
            }`}
            role={commandNotice.kind === "error" ? "alert" : "status"}
            aria-live="polite"
          >
            {commandNotice.kind === "busy" && (
              <RefreshCw className="spinning" size={17} aria-hidden="true" />
            )}
            {commandNotice.kind === "error" && <CircleAlert size={17} aria-hidden="true" />}
            {commandNotice.message}
          </p>
        )}

        {filtered.length === 0 ? (
          <StatePanel
            kind="empty"
            title="当前没有待处理的任务"
            message="这是 API 返回的空态，不表示系统已产生客户互动或完成处理。"
          />
        ) : (
          <div className="handoff-list">
            {filtered.map((handoff) => {
              const journey = handoff.journey_id ? journeyMap.get(handoff.journey_id) : undefined;
              const isSales = salesHandoffTypes.has(handoff.handoff_type);
              const account = accountName(journey);
              const choices = resolutionChoices(handoff);
              const selectedAction = selectedResolution[handoff.id] ?? choices[0];
              const assignedToCurrentUser =
                handoff.assigned_to_id !== null &&
                String(handoff.assigned_to_id) === String(actorId);
              const commandPending = pendingHandoffId === handoff.id;
              return (
                <article
                  className={`handoff-card ${isSales ? "sales" : "exception"}`}
                  key={handoff.id}
                >
                  <div className="handoff-icon" aria-hidden="true">
                    {isSales ? <MessageSquareMore size={20} /> : <AlertTriangle size={20} />}
                  </div>
                  <div className="handoff-body">
                    <div className="handoff-title-row">
                      <div>
                        <span className="type-label">
                          {handoffTypeLabels[handoff.handoff_type] ?? handoff.handoff_type}
                        </span>
                        <h3>{account}</h3>
                      </div>
                      <StatusBadge value={handoff.status} />
                    </div>
                    <div className="reason-list" aria-label="原因">
                      {handoff.reason_codes.length ? (
                        handoff.reason_codes.map((code) => <span key={code}>{code}</span>)
                      ) : (
                        <span>未提供原因码</span>
                      )}
                    </div>
                    <dl className="handoff-meta">
                      <div>
                        <dt>优先级</dt>
                        <dd>{handoff.priority}</dd>
                      </div>
                      <div>
                        <dt>验证情况</dt>
                        <dd>{journey?.account_gate_status ?? "未确认"}</dd>
                      </div>
                      <div>
                        <dt>旅程状态</dt>
                        <dd>{labelStatus(journey?.status)}</dd>
                      </div>
                      <div>
                        <dt>打开时间</dt>
                        <dd>{formatTime(handoff.opened_at)}</dd>
                      </div>
                    </dl>
                    <p className="read-only-note">
                      <ShieldCheck size={15} aria-hidden="true" />
                      状态来自服务端；没有服务端确认不会显示已处理。
                    </p>
                    <div className="handoff-actions">
                      <button
                        id={`journey-trigger-${handoff.id}`}
                        type="button"
                        className="secondary-button"
                        onClick={() => handleInspect(handoff)}
                        disabled={!handoff.journey_id}
                        aria-expanded={selectedJourney?.journeyId === handoff.journey_id}
                        aria-controls={handoff.journey_id ? "journey-inspection-panel" : undefined}
                      >
                        {selectedJourney?.journeyId === handoff.journey_id
                          ? "收起旅程"
                          : "查看旅程"}
                      </button>

                      {!canHandle && (
                        <span className="action-guidance">当前账号没有处理权限。</span>
                      )}
                      {canHandle && handoff.handoff_type === "GRADUATION_REVIEW" && (
                        <span className="action-guidance warning">
                          这类复核暂不支持在线处理。
                        </span>
                      )}
                      {canHandle &&
                        handoff.handoff_type !== "GRADUATION_REVIEW" &&
                        handoff.status === "OPEN" && (
                          <button
                            type="button"
                            className="primary-button"
                            onClick={() => executeHandoffCommand(handoff)}
                            disabled={pendingHandoffId !== null}
                          >
                            {commandPending && (
                              <RefreshCw className="spinning" size={17} aria-hidden="true" />
                            )}
                            {commandPending ? "正在处理" : "我来处理"}
                          </button>
                        )}
                      {canHandle &&
                        handoff.status === "ACCEPTED" &&
                        handoff.handoff_type !== "GRADUATION_REVIEW" &&
                        !assignedToCurrentUser && (
                          <span className="action-guidance">该任务已由其他成员处理。</span>
                        )}
                      {canHandle &&
                        handoff.status === "ACCEPTED" &&
                        assignedToCurrentUser &&
                        choices.length > 0 &&
                        selectedAction && (
                          <div className="resolution-control">
                            <label htmlFor={`handoff-resolution-${handoff.id}`}>解决方式</label>
                            <select
                              id={`handoff-resolution-${handoff.id}`}
                              value={selectedAction}
                              onChange={(event) =>
                                setSelectedResolution((current) => ({
                                  ...current,
                                  [handoff.id]: event.target.value as HandoffResolutionAction,
                                }))
                              }
                              disabled={pendingHandoffId !== null}
                            >
                              {choices.map((choice) => (
                                <option key={choice} value={choice}>
                                  {handoffResolutionLabels[choice]}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              className="primary-button"
                              onClick={() => executeHandoffCommand(handoff, selectedAction)}
                              disabled={pendingHandoffId !== null}
                            >
                              {commandPending && (
                                <RefreshCw className="spinning" size={17} aria-hidden="true" />
                              )}
                              {commandPending ? "正在处理" : "确认处理"}
                            </button>
                          </div>
                        )}
                      {handoff.status === "RESOLVED" && (
                        <span className="action-guidance">
                          解决结果：{handoff.resolution_code || "服务端未返回代码"}
                        </span>
                      )}
                    </div>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {selectedJourney && (
        <JourneyInspectionPanel
          state={inspection}
          panelRef={inspectionPanelRef}
          onClose={closeInspection}
          onRetry={() => void loadInspection(selectedJourney)}
        />
      )}

      <section className="handoff-boundary" aria-label="自动化停止边界">
        <div>
          <PauseCircle size={21} aria-hidden="true" />
          <span>
            <strong>回复、询价和索样</strong>
            <small>停止自动跟进，转给人工</small>
          </span>
        </div>
        <ArrowRight size={18} aria-hidden="true" />
        <div>
          <XCircle size={21} aria-hidden="true" />
          <span>
            <strong>退订、拒绝和投诉</strong>
            <small>立即停止，并加入不再联系名单</small>
          </span>
        </div>
      </section>
    </div>
  );
}

const agentRoleLabels: Record<string, string> = {
  AccountResearcher: "客户研究",
  SourceVerifier: "来源核实",
  ExperimentManager: "实验管理",
  ContentSpecialist: "内容策划",
  EngagementAgent: "互动跟进",
  RiskReviewer: "风险审核",
};

function agentRoleLabel(role: string): string {
  return agentRoleLabels[role] ?? role;
}

function DashboardPage({
  portfolio,
  control,
  journeys,
  budgetStatus,
  runStatus,
  onRetry,
}: {
  portfolio: ResourceState<GrowthPortfolioView>;
  control: ResourceState<GrowthControlPlaneView>;
  journeys: ResourceState<JourneyOperationsView>;
  budgetStatus: ResourceState<BudgetStatusView>;
  runStatus: { tone: "running" | "idle" | "attention"; label: string };
  onRetry: () => void;
}) {
  if (journeys.kind === "loading" || portfolio.kind === "loading") {
    return <StatePanel kind="loading" title="正在读取经营总览" message="同步运行、客户与预算。" />;
  }
  if (journeys.kind === "error" && portfolio.kind === "error") {
    return <StatePanel kind="error" title="经营总览暂不可用" message={journeys.message} onRetry={onRetry} />;
  }

  const funnel = journeys.kind === "ready" ? journeyFunnel(journeys.data.journeys) : [];
  const verified = funnel[1]?.value ?? 0;
  const sent = funnel[4]?.value ?? 0;
  const engaged = funnel[5]?.value ?? 0;
  const openHandoffs =
    journeys.kind === "ready"
      ? journeys.data.handoffs.filter((h) => h.status === "OPEN").length
      : 0;
  const productCount =
    portfolio.kind === "ready" ? portfolio.data.dashboard.product_classification.product_count : 0;
  const latestRun = control.kind === "ready" ? control.data.latestTeamRun : null;

  const totalBudget =
    budgetStatus.kind === "ready" && budgetStatus.data.total_budget
      ? Number(budgetStatus.data.total_budget)
      : null;
  const reserved =
    budgetStatus.kind === "ready" && budgetStatus.data.reserved_total
      ? Number(budgetStatus.data.reserved_total)
      : null;
  const budgetPct =
    totalBudget != null && reserved != null && totalBudget > 0
      ? Math.min(100, Math.round((reserved / totalBudget) * 100))
      : null;

  const topHandoffs =
    journeys.kind === "ready"
      ? [...journeys.data.handoffs]
          .filter((h) => h.status === "OPEN")
          .sort((a, b) => b.priority - a.priority)
          .slice(0, 3)
      : [];

  return (
    <div className="page-stack">
      <section className="hero-panel dashboard-hero">
        <div>
          <p className="section-kicker">经营总览</p>
          <h2 id="dashboard-title">今天机器跑了多少</h2>
          <p className={"dash-status-line " + runStatus.tone}>
            <span className="run-status-dot" aria-hidden="true" />
            {runStatus.label}
            {latestRun ? " · " + labelStatus(latestRun.status) : ""}
          </p>
        </div>
        <div className="kpi-grid">
          <div className="kpi">
            <strong>{verified}</strong>
            <span>验证通过客户</span>
          </div>
          <div className="kpi">
            <strong>{sent}</strong>
            <span>已触达</span>
          </div>
          <div className="kpi">
            <strong>{engaged}</strong>
            <span>客户回复</span>
          </div>
          <div className="kpi kpi-attention">
            <strong>{openHandoffs}</strong>
            <span>待我处理</span>
          </div>
        </div>
      </section>

      <div className="dashboard-grid">
        <section className="surface-card dashboard-card" aria-label="预算">
          <h3>预算</h3>
          {budgetPct != null ? (
            <>
              <div className="budget-bar">
                <span className="budget-fill" style={{ width: budgetPct + "%" }} />
              </div>
              <p className="budget-caption">
                已用 {formatMoney(reserved != null ? String(reserved) : null)} /{" "}
                {formatMoney(totalBudget != null ? String(totalBudget) : null)}（{budgetPct}%）
              </p>
            </>
          ) : (
            <p className="empty-copy">尚未激活授权。</p>
          )}
        </section>

        <section className="surface-card dashboard-card" aria-label="漏斗">
          <h3>获客漏斗</h3>
          <div className="mini-funnel">
            {funnel.slice(0, 5).map((step) => (
              <div className="mini-funnel-step" key={step.label}>
                <strong>{step.value}</strong>
                <small>{step.label}</small>
              </div>
            ))}
          </div>
        </section>

        <section className="surface-card dashboard-card" aria-label="待我处理">
          <h3>待我处理</h3>
          {topHandoffs.length ? (
            <ul className="dash-todo">
              {topHandoffs.map((h) => (
                <li key={h.id}>
                  <span>{handoffTypeLabels[h.handoff_type] ?? h.handoff_type}</span>
                  <a href="#actions">去处理</a>
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-copy">当前没有需要你处理的事。</p>
          )}
          <a className="dash-more-link" href="#actions">
            查看全部待办
          </a>
        </section>

        <section className="surface-card dashboard-card" aria-label="最近运行">
          <h3>最近运行</h3>
          {latestRun ? (
            <dl className="compact-definitions">
              <div>
                <dt>状态</dt>
                <dd>{labelStatus(latestRun.status)}</dd>
              </div>
              <div>
                <dt>结果</dt>
                <dd>{labelStatus(latestRun.outcome) || "未形成"}</dd>
              </div>
              <div>
                <dt>产品</dt>
                <dd>{productCount} 个</dd>
              </div>
            </dl>
          ) : (
            <p className="empty-copy">还没有运行记录。</p>
          )}
          <a className="dash-more-link" href="#run/history">
            查看运行结果
          </a>
        </section>
      </div>
    </div>
  );
}

function RunNewPage({
  portfolio,
  control,
  onRetry,
}: {
  portfolio: ResourceState<GrowthPortfolioView>;
  control: ResourceState<GrowthControlPlaneView>;
  onRetry: () => void;
}) {
  const productCount =
    portfolio.kind === "ready" ? portfolio.data.dashboard.product_classification.product_count : null;
  const mandate =
    control.kind === "ready" ? currentMandate(control.data.mandates, "DRY_RUN") : null;

  return (
    <div className="page-stack">
      <section className="hero-panel run-new-hero">
        <div>
          <p className="section-kicker">新运行</p>
          <h2 id="run-new-title">开始新一轮</h2>
          <p>每一轮运行都会自动扫描产品、找客户、生成专属图册，全程只读、不发消息。</p>
        </div>
        <dl className="run-meta">
          <div>
            <dt>可推广产品</dt>
            <dd>{productCount != null ? productCount + " 个" : "读取中"}</dd>
          </div>
          <div>
            <dt>当前授权</dt>
            <dd>{mandate ? labelStatus(mandate.status) : "尚未授权"}</dd>
          </div>
        </dl>
      </section>
      <section className="surface-card run-new-action">
        <h3>开始新一轮前，请先确认授权范围</h3>
        <p>新一轮会沿用当前授权里的产品范围、地区、预算和每日上限。</p>
        <a className="primary-button" href="#invest">
          去授权并启动
        </a>
        <a className="text-button" href="#run/current">
          看看正在运行的那一轮
        </a>
      </section>
    </div>
  );
}

function RunCurrentPage({
  control,
  onRetry,
}: {
  control: ResourceState<GrowthControlPlaneView>;
  onRetry: () => void;
}) {
  if (control.kind === "loading") {
    return <StatePanel kind="loading" title="正在读取运行中状态" message="同步当前运行与 Agent 进度。" />;
  }
  if (control.kind === "error") {
    return <StatePanel kind="error" title="运行中状态暂不可用" message={control.message} onRetry={onRetry} />;
  }
  const latest = control.data.latestTeamRun;
  const running = latest !== null && (latest.status === "RUNNING" || latest.status === "ACTIVE");

  return (
    <div className="page-stack">
      <section className="hero-panel run-current-hero">
        <div>
          <p className="section-kicker">运行中</p>
          <h2 id="run-current-title">{running ? "正在跑这一轮" : "当前没有正在运行的轮次"}</h2>
          <p>
            {running
              ? "每个 Agent 正在按顺序执行任务，下面是最新进度。"
              : "最近一轮已经结束，可以到「运行结果」里查看历史。"}
          </p>
        </div>
        <dl className="run-meta">
          <div>
            <dt>最近运行</dt>
            <dd>{latest ? labelStatus(latest.status) : "无"}</dd>
          </div>
          <div>
            <dt>最后更新</dt>
            <dd>{latest ? formatTime(latest.updated_at) : "无"}</dd>
          </div>
        </dl>
      </section>

      {latest === null ? (
        <StatePanel kind="empty" title="还没有运行记录" message="先到「新运行」或「经营授权」启动一轮。" />
      ) : (
        <section className="surface-card agent-timeline">
          <h3>这一轮的 Agent</h3>
          {control.data.workItems.length ? (
            <ul className="agent-list">
              {control.data.workItems.slice(0, 8).map((item) => (
                <li key={item.id}>
                  <span className={"agent-state " + (item.status === "SUCCEEDED" ? "done" : "")} />
                  <div>
                    <strong>{agentRoleLabel(item.assigned_role)}</strong>
                    <small>{labelStatus(item.status)}</small>
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-copy">这一轮还没有可读取的 Agent 记录。</p>
          )}
        </section>
      )}
    </div>
  );
}

function RunHistoryPage({
  control,
  onRetry,
}: {
  control: ResourceState<GrowthControlPlaneView>;
  onRetry: () => void;
}) {
  if (control.kind === "loading") {
    return <StatePanel kind="loading" title="正在读取运行结果" message="同步历史运行记录。" />;
  }
  if (control.kind === "error") {
    return <StatePanel kind="error" title="运行结果暂不可用" message={control.message} onRetry={onRetry} />;
  }
  const runs = control.data.teamRuns;
  const total = runs.length;

  return (
    <div className="page-stack">
      <section className="hero-panel run-history-hero">
        <div>
          <p className="section-kicker">运行结果</p>
          <h2 id="run-history-title">历史运行</h2>
          <p>每一轮运行按时间排列，点进去看这一轮每个 Agent 做了什么、得出了什么结论、生成了什么图册。</p>
        </div>
      </section>
      {total === 0 ? (
        <StatePanel kind="empty" title="还没有运行记录" message="系统还没跑过任何一轮。" />
      ) : (
        <section className="run-history-list">
          {runs.map((run, index) => {
            const ordinal = total - index;
            return (
              <a className="run-history-row" key={run.id} href={"#run/history/" + run.id}>
                <span className="run-ordinal">第 {ordinal} 轮</span>
                <div className="run-row-main">
                  <strong>{labelStatus(run.status)}</strong>
                  <small>{labelStatus(run.outcome) || "结果未记录"}</small>
                </div>
                <time>{formatTime(run.completed_at ?? run.updated_at)}</time>
                <ChevronRight size={18} aria-hidden="true" />
              </a>
            );
          })}
        </section>
      )}
    </div>
  );
}

function RunDetailPage({
  runId,
  journeys,
  onRetry,
}: {
  runId: string;
  journeys: ResourceState<JourneyOperationsView>;
  onRetry: () => void;
}) {
  const [detail, setDetail] = useState<ResourceState<TeamRunDetail>>({ kind: "loading" });

  useEffect(() => {
    const controller = new AbortController();
    setDetail({ kind: "loading" });
    getTeamRunDetail(runId, controller.signal)
      .then((data) => setDetail({ kind: "ready", data }))
      .catch((error) => {
        if (!controller.signal.aborted) {
          setDetail({ kind: "error", message: errorMessage(error) });
        }
      });
    return () => controller.abort();
  }, [runId]);

  const catalogJourneys =
    journeys.kind === "ready"
      ? journeys.data.journeys.filter((j) => j.personalized_page_version_id !== null)
      : [];

  return (
    <div className="page-stack">
      <a className="text-button" href="#run/history">
        返回运行结果
      </a>
      {detail.kind === "loading" && (
        <StatePanel kind="loading" title="正在读取运行详情" message="同步这一轮的 Agent 记录与产物。" />
      )}
      {detail.kind === "error" && (
        <StatePanel kind="error" title="运行详情暂不可用" message={detail.message} onRetry={onRetry} />
      )}
      {detail.kind === "ready" && (
        <>
          <section className="surface-card run-detail-agents">
            <h3>这一轮的 Agent</h3>
            {detail.data.workItems.length ? (
              <ul className="agent-list">
                {detail.data.workItems.map((item) => {
                  const artifacts = detail.data.artifacts.filter(
                    (a) => a.work_item_id === item.id,
                  );
                  return (
                    <li key={item.id}>
                      <span className={"agent-state " + (item.status === "SUCCEEDED" ? "done" : "")} />
                      <div>
                        <strong>{agentRoleLabel(item.assigned_role)}</strong>
                        <small>
                          {labelStatus(item.status)}
                          {artifacts.length ? " · " + artifacts.length + " 项成果" : ""}
                        </small>
                      </div>
                    </li>
                  );
                })}
              </ul>
            ) : (
              <p className="empty-copy">这一轮没有可读取的 Agent 记录。</p>
            )}
          </section>

          <section className="surface-card run-detail-conclusion">
            <h3>得出的结论</h3>
            <p>
              {detail.data.workItems.some((i) => i.status === "SUCCEEDED")
                ? "本轮有 Agent 完成了任务，系统按确定性规则收口，未产生任何外部发送。"
                : "本轮没有 Agent 完成任务，系统保持失败关闭。"}
            </p>
          </section>

          <section className="surface-card run-detail-catalog">
            <h3>对应的专属图册</h3>
            {catalogJourneys.length ? (
              <ul className="catalog-list">
                {catalogJourneys.map((j) => (
                  <li key={j.id}>
                    <span>{accountName(j)}</span>
                    <a href="#results">查看图册</a>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="empty-copy">本轮还没有生成专属图册。</p>
            )}
          </section>
        </>
      )}
    </div>
  );
}


export default function App() {
  const [route, setRoute] = useState<Route>(routeFromHash);
  const [state, setState] = useState<ConsoleState>(initialState);
  const [identity, setIdentity] = useState<IdentityState>({ kind: "checking" });

  const selectOrganizationContext = useCallback(
    async (organizationId: string, organizations: GrowthOrganization[], signal?: AbortSignal) => {
      setGrowthOrganization(organizationId);
      setState(initialState);
      const context = await getGrowthOrganizationContext(signal);
      if (
        context.organization.id !== organizationId ||
        context.membership.organization_id !== organizationId ||
        !context.membership.is_active
      ) {
        throw new GrowthApiError("组织上下文与当前 Membership 不一致，已停止读取。", {
          status: 403,
          code: "organization_context_mismatch",
        });
      }
      setIdentity({ kind: "ready", data: { organizations, context } });
    },
    [],
  );

  const resolveOrganizations = useCallback(
    async (organizations: GrowthOrganization[], signal?: AbortSignal) => {
      const eligible = eligibleOrganizations(organizations);
      if (eligible.length === 0) {
        setIdentity({
          kind: "error",
          message: "当前账号没有可用的供应商组织，请联系组织管理员分配有效 Membership。",
        });
        return;
      }
      const preferredId = getGrowthSessionSnapshot().organizationId;
      const preferred = eligible.find((organization) => organization.id === preferredId);
      const selected = preferred ?? (eligible.length === 1 ? eligible[0] : null);
      if (!selected) {
        setIdentity({ kind: "selecting", organizations: eligible });
        return;
      }
      await selectOrganizationContext(selected.id, eligible, signal);
    },
    [selectOrganizationContext],
  );

  const bootstrapIdentity = useCallback(
    async (signal?: AbortSignal) => {
      setIdentity({ kind: "checking" });
      try {
        const organizations = await getGrowthOrganizations(signal);
        if (!signal?.aborted) await resolveOrganizations(organizations, signal);
      } catch (error) {
        if (signal?.aborted) return;
        if (error instanceof GrowthApiError && error.status === 401) {
          setIdentity({ kind: "anonymous", message: "请先登录以读取供应商组织。" });
        } else {
          setIdentity({ kind: "error", message: errorMessage(error) });
        }
      }
    },
    [resolveOrganizations],
  );

  const handleLogin = useCallback(
    async (username: string, password: string) => {
      try {
        await loginGrowth(username, password);
        const organizations = await getGrowthOrganizations();
        await resolveOrganizations(organizations);
      } catch (error) {
        setIdentity({ kind: "anonymous", message: authenticationMessage(error) });
      }
    },
    [resolveOrganizations],
  );

  const handleOrganizationSelection = useCallback(
    async (organizationId: string, organizations: GrowthOrganization[]) => {
      setIdentity({ kind: "checking" });
      try {
        await selectOrganizationContext(organizationId, organizations);
      } catch (error) {
        setIdentity({ kind: "selecting", organizations, message: errorMessage(error) });
      }
    },
    [selectOrganizationContext],
  );

  const handleClearSession = useCallback(() => {
    clearGrowthSession();
    setState(initialState);
    setIdentity({ kind: "anonymous" });
  }, []);

  const loadConsole = useCallback(async (signal?: AbortSignal) => {
    setState(initialState);
    const [healthResult, controlResult] = await Promise.allSettled([
      getGrowthHealth(signal),
      getGrowthControlPlaneView(signal),
    ]);
    if (signal?.aborted) return;

    setState((current) => ({
      ...current,
      health:
        healthResult.status === "fulfilled"
          ? { kind: "ready", data: healthResult.value }
          : { kind: "error", message: errorMessage(healthResult.reason) },
      control:
        controlResult.status === "fulfilled"
          ? { kind: "ready", data: controlResult.value }
          : { kind: "error", message: errorMessage(controlResult.reason) },
    }));

    const activeBinding =
      controlResult.status === "fulfilled" ? controlResult.value.runtime.runtime_binding : null;
    const preferredScope =
      activeBinding &&
      (activeBinding.execution_mode === "LIVE" ||
        (activeBinding.simulation && activeBinding.scenario_id !== null))
        ? {
            execution_mode: activeBinding.execution_mode,
            simulation: activeBinding.simulation,
            scenario_id: activeBinding.scenario_id,
          }
        : undefined;

    let portfolioView: GrowthPortfolioView;
    try {
      portfolioView = await getGrowthPortfolioView(signal, preferredScope);
    } catch (error) {
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          portfolio: { kind: "error", message: errorMessage(error) },
          journeys: {
            kind: "error",
            message: "缺少可信的运行上下文，未请求客户旅程 API。",
          },
        }));
      }
      return;
    }
    if (signal?.aborted) return;
    setState((current) => ({
      ...current,
      portfolio: { kind: "ready", data: portfolioView },
    }));

    try {
      const journeyView = await getJourneyOperationsView(portfolioView.dashboard.scope, signal);
      if (!signal?.aborted) {
        setState((current) => ({ ...current, journeys: { kind: "ready", data: journeyView } }));
      }
    } catch (error) {
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          journeys: { kind: "error", message: errorMessage(error) },
        }));
      }
    }

    try {
      const [providerHealth, budgetStatus] = await Promise.all([
        getProviderHealthView(portfolioView.dashboard.scope, signal),
        getBudgetStatusView(portfolioView.dashboard.scope, signal),
      ]);
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          providerHealth: { kind: "ready", data: providerHealth },
          budgetStatus: { kind: "ready", data: budgetStatus },
        }));
      }
    } catch (error) {
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          providerHealth: { kind: "error", message: errorMessage(error) },
          budgetStatus: { kind: "error", message: errorMessage(error) },
        }));
      }
    }
  }, []);

  // 只刷新 Provider 健康度与预算状态的轻量轮询，不动其他页面状态；
  // 失败时抛给调用方，由轮询层停止自动刷新并降级为手动刷新。
  const refreshDashboard = useCallback(
    async (signal?: AbortSignal): Promise<void> => {
      if (state.portfolio.kind !== "ready") return;
      const [providerHealth, budgetStatus] = await Promise.all([
        getProviderHealthView(state.portfolio.data.dashboard.scope, signal),
        getBudgetStatusView(state.portfolio.data.dashboard.scope, signal),
      ]);
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          providerHealth: { kind: "ready", data: providerHealth },
          budgetStatus: { kind: "ready", data: budgetStatus },
        }));
      }
    },
    [state.portfolio],
  );

  useEffect(() => {
    if (identity.kind !== "ready" || route.page !== "results") return undefined;
    const controller = new AbortController();
    const intervalId = window.setInterval(() => {
      // 页面不可见时不轮询，避免后台无谓请求。
      if (document.visibilityState !== "visible") return;
      void refreshDashboard(controller.signal).catch(() => {
        // 自动刷新失败：保留当前数据并停止轮询，手动刷新仍可用。
        window.clearInterval(intervalId);
      });
    }, 30_000);
    return () => {
      controller.abort();
      window.clearInterval(intervalId);
    };
  }, [identity, route.page, refreshDashboard]);

  useEffect(() => {
    const controller = new AbortController();
    void bootstrapIdentity(controller.signal);
    return () => controller.abort();
  }, [bootstrapIdentity]);

  useEffect(
    () =>
      onGrowthAuthenticationExpired(() => {
        setState(initialState);
        setIdentity({
          kind: "anonymous",
          message: "登录已过期，自动刷新失败。请重新登录后继续。",
        });
      }),
    [],
  );

  useEffect(() => {
    if (identity.kind !== "ready") return undefined;
    const controller = new AbortController();
    void loadConsole(controller.signal);
    return () => controller.abort();
  }, [identity, loadConsole]);

  useEffect(() => {
    const handleHashChange = () => setRoute(routeFromHash());
    window.addEventListener("hashchange", handleHashChange);
    return () => window.removeEventListener("hashchange", handleHashChange);
  }, []);

  if (identity.kind !== "ready") {
    return (
      <AuthenticationGate
        identity={identity}
        onLogin={handleLogin}
        onSelectOrganization={handleOrganizationSelection}
        onRetry={() => void bootstrapIdentity()}
        onClearSession={handleClearSession}
      />
    );
  }

  const pageTitle = pageTitles[route.page];
  const { organizations, context } = identity.data;
  const runStatus = computeRunStatus(state);
  const openHandoffCount =
    state.journeys.kind === "ready"
      ? state.journeys.data.handoffs.filter((item) => item.status === "OPEN").length
      : 0;

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        跳到主要内容
      </a>

      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <Boxes size={22} strokeWidth={2.2} />
          </span>
          <span>
            <strong>Showra</strong>
            <small>Growth</small>
          </span>
        </div>
        <nav aria-label="Growth 主导航">
          <a
            className={`nav-item ${route.page === "dashboard" ? "active" : ""}`}
            href="#dashboard"
            aria-current={route.page === "dashboard" ? "page" : undefined}
          >
            <LayoutDashboard size={18} aria-hidden="true" />
            经营总览
          </a>
          <a
            className={`nav-item ${route.page === "invest" ? "active" : ""}`}
            href="#invest"
            aria-current={route.page === "invest" ? "page" : undefined}
          >
            <Wallet size={18} aria-hidden="true" />
            经营授权
          </a>
          <span className="nav-section-label">运行</span>
          <a
            className={`nav-item nav-sub ${route.page === "run-new" ? "active" : ""}`}
            href="#run/new"
            aria-current={route.page === "run-new" ? "page" : undefined}
          >
            <FilePlus2 size={17} aria-hidden="true" />
            新运行
          </a>
          <a
            className={`nav-item nav-sub ${route.page === "run-current" ? "active" : ""}`}
            href="#run/current"
            aria-current={route.page === "run-current" ? "page" : undefined}
          >
            <Activity size={17} aria-hidden="true" />
            运行中
          </a>
          <a
            className={`nav-item nav-sub ${
              route.page === "run-history" || route.page === "run-detail" ? "active" : ""
            }`}
            href="#run/history"
            aria-current={route.page === "run-history" || route.page === "run-detail" ? "page" : undefined}
          >
            <History size={17} aria-hidden="true" />
            运行结果
          </a>
          <a
            className={`nav-item ${route.page === "results" ? "active" : ""}`}
            href="#results"
            aria-current={route.page === "results" ? "page" : undefined}
          >
            <Target size={18} aria-hidden="true" />
            经营结果
          </a>
          <a
            className={`nav-item ${route.page === "actions" ? "active" : ""}`}
            href="#actions"
            aria-current={route.page === "actions" ? "page" : undefined}
          >
            <BellRing size={18} aria-hidden="true" />
            待我处理
            {openHandoffCount > 0 && <span className="nav-count">{openHandoffCount}</span>}
          </a>
        </nav>
        <div className={`run-status-card ${runStatus.tone}`} aria-label="运行状态">
          <span className="run-status-dot" aria-hidden="true" />
          <div>
            <strong>{runStatus.label}</strong>
            <small>运行状态</small>
          </div>
        </div>
      </aside>

      <main id="main-content" tabIndex={-1}>
        <header className="topbar">
          <div>
            <p className="eyebrow">{pageTitle.eyebrow}</p>
            <h1>{pageTitle.title}</h1>
          </div>
          <div className="topbar-actions">
            <label className="organization-switcher" htmlFor="active-growth-organization">
              <span>
                <Building2 size={15} aria-hidden="true" />
                当前组织
              </span>
              <select
                id="active-growth-organization"
                value={context.organization.id}
                onChange={(event) =>
                  void handleOrganizationSelection(event.target.value, organizations)
                }
                aria-describedby="active-growth-membership"
              >
                {organizations.map((organization) => (
                  <option key={organization.id} value={organization.id}>
                    {organization.name}
                  </option>
                ))}
              </select>
              <small id="active-growth-membership">
                {context.membership.email} · {context.membership.role}
              </small>
            </label>
            <button
              className="icon-button"
              type="button"
              onClick={() => void loadConsole()}
              disabled={state.portfolio.kind === "loading" || state.control.kind === "loading"}
              aria-label={`刷新${pageTitle.title}`}
            >
              <RefreshCw
                size={18}
                aria-hidden="true"
                className={
                  state.portfolio.kind === "loading" || state.control.kind === "loading"
                    ? "spinning"
                    : undefined
                }
              />
            </button>
            <button
              className="session-button"
              type="button"
              onClick={handleClearSession}
              aria-label="退出 Showra Growth"
            >
              <LogOut size={17} aria-hidden="true" />
              <span>退出</span>
            </button>
          </div>
        </header>

        <div className="content">
          {route.page === "dashboard" && (
            <DashboardPage
              portfolio={state.portfolio}
              control={state.control}
              journeys={state.journeys}
              budgetStatus={state.budgetStatus}
              runStatus={runStatus}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "invest" && (
            <InvestmentPage
              control={state.control}
              portfolio={state.portfolio}
              canManage={context.membership.role === "ORG_ADMIN"}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "run-new" && (
            <RunNewPage
              portfolio={state.portfolio}
              control={state.control}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "run-current" && (
            <RunCurrentPage control={state.control} onRetry={() => void loadConsole()} />
          )}
          {route.page === "run-history" && (
            <RunHistoryPage control={state.control} onRetry={() => void loadConsole()} />
          )}
          {route.page === "run-detail" && route.runId && (
            <RunDetailPage
              runId={route.runId}
              journeys={state.journeys}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "results" && (
            <ResultsPage
              journeys={state.journeys}
              providerHealth={state.providerHealth}
              budgetStatus={state.budgetStatus}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "actions" && (
            <ActionsPage
              journeys={state.journeys}
              canHandle={
                context.membership.role === "ORG_ADMIN" || context.membership.role === "OPERATOR"
              }
              actorId={context.membership.user_id}
              onRetry={() => void loadConsole()}
            />
          )}
        </div>
      </main>
    </div>
  );
}
