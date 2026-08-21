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
  getLiveResearchSummary,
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
  type LiveResearchSummary,
  type ProductMarketHypothesis,
  type ProspectJourney,
  type ProspectJourneyDetail,
  type ProspectJourneyTimelineEntry,
  type AgentArtifact,
  type RuntimeCommand,
  type TeamRun,
  type TeamWorkItem,
} from "./api";
import RunGroupChatPage from "./run-group-chat";
import DashboardPage from "./dashboard-page";
import InvestmentPage from "./investment-page";
import { ActionsPage, ResultsPage } from "./journey-pages";
import {
  StatePanel,
  formatMoney,
  formatShortTime,
  formatTime,
  handoffTypeLabels,
  idempotencyKey,
  isResearchOnlyBudget,
  journeyFunnel,
  labelStatus,
  statusLabels,
  type ResourceState,
} from "./console-utils";

type MainPage =
  | "dashboard"
  | "invest"
  | "run"
  | "run-detail"
  | "results"
  | "actions";

interface Route {
  page: MainPage;
  runId: string | null;
}
interface ConsoleState {
  health: ResourceState<GrowthHealth>;
  portfolio: ResourceState<GrowthPortfolioView>;
  control: ResourceState<GrowthControlPlaneView>;
  journeys: ResourceState<JourneyOperationsView>;
  providerHealth: ResourceState<ProviderHealthView>;
  budgetStatus: ResourceState<BudgetStatusView>;
  liveResearchSummary: ResourceState<LiveResearchSummary>;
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
  liveResearchSummary: { kind: "loading" },
};

const pageTitles: Record<MainPage, { eyebrow: string; title: string }> = {
  dashboard: { eyebrow: "经营总览", title: "一屏看懂" },
  invest: { eyebrow: "我投入了什么", title: "经营授权" },
  run: { eyebrow: "你干了什么", title: "运行记录" },
  "run-detail": { eyebrow: "你干了什么", title: "运行详情" },
  results: { eyebrow: "结果是什么", title: "经营结果" },
  actions: { eyebrow: "我该做什么", title: "待我处理" },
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

function computeRunStatus(state: ConsoleState): {
  tone: "running" | "idle" | "attention";
  label: string;
  researchOnly: boolean;
} {
  const control = state.control.kind === "ready" ? state.control.data : null;
  const binding = control?.runtime.runtime_binding ?? null;
  const latest = control?.latestTeamRun ?? null;
  const researchOnly =
    state.budgetStatus.kind === "ready" ? isResearchOnlyBudget(state.budgetStatus.data) : false;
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
  if (running) {
    return {
      tone: "running",
      label: researchOnly ? "运行中 · 仅研究阶段" : "运行中",
      researchOnly,
    };
  }
  if (failed || budgetExhausted || openHandoffs > 0) {
    return { tone: "attention", label: "需要你处理", researchOnly };
  }
  return { tone: "idle", label: researchOnly ? "待命 · 仅研究阶段" : "待命", researchOnly };
}

function routeFromHash(): Route {
  const value = window.location.hash.replace("#", "").replace(/^\/+/, "");
  const parts = value.split("/");
  if (parts[0] === "run") {
    if (parts[1]) return { page: "run-detail", runId: parts[1] };
    return { page: "run", runId: null };
  }
  if (parts[0] === "invest") return { page: "invest", runId: null };
  if (parts[0] === "results") return { page: "results", runId: null };
  if (parts[0] === "actions") return { page: "actions", runId: null };
  return { page: "dashboard", runId: null };
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "服务暂时不可用，请稍后再试。";
}

const budgetPeriodLabels: Record<string, string> = {
  RESEARCH_ONLY: "仅研究阶段",
  LIVE_SHADOW_RESEARCH: "仅研究阶段",
  MANDATE: "授权周期",
};

function budgetPeriodLabel(value?: string | null): string {
  if (!value) return "未配置";
  return budgetPeriodLabels[value] ?? value;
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
      if (import.meta.env.MODE !== "test" && !getGrowthSessionSnapshot().authenticated) {
        setIdentity({ kind: "anonymous", message: "请先登录以读取供应商组织。" });
        return;
      }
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

    try {
      const liveResearchSummary = await getLiveResearchSummary(signal);
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          liveResearchSummary: { kind: "ready", data: liveResearchSummary },
        }));
      }
    } catch (error) {
      if (!signal?.aborted) {
        setState((current) => ({
          ...current,
          liveResearchSummary: { kind: "error", message: errorMessage(error) },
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
  const runFunnel =
    state.journeys.kind === "ready" ? journeyFunnel(state.journeys.data.journeys) : [];
  const runSent = runFunnel[4]?.value ?? 0;
  const runEngaged = runFunnel[5]?.value ?? 0;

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
          <a
            className={`nav-item ${
              route.page === "run" || route.page === "run-detail" ? "active" : ""
            }`}
            href="#run"
            aria-current={route.page === "run" || route.page === "run-detail" ? "page" : undefined}
          >
            <History size={18} aria-hidden="true" />
            运行记录
          </a>
          <a
            className={`nav-item ${route.page === "invest" ? "active" : ""}`}
            href="#invest"
            aria-current={route.page === "invest" ? "page" : undefined}
          >
            <Wallet size={18} aria-hidden="true" />
            经营授权
          </a>
        </nav>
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

        <div className={`run-status-bar ${runStatus.tone}`} aria-live="polite">
          <span className="run-status-dot" aria-hidden="true" />
          <div className="run-status-bar-main">
            <strong>{runStatus.label}</strong>
            {runStatus.tone === "running" &&
              (runStatus.researchOnly ? (
                <span>仅研究阶段 · 不触达客户</span>
              ) : (
                <span>已触达 {runSent} 家 · 回复 {runEngaged} 家</span>
              ))}
            {runStatus.tone === "attention" && openHandoffCount > 0 && (
              <span>{openHandoffCount} 件待你处理</span>
            )}
          </div>
          <a href="#run">查看运行记录</a>
        </div>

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
          {(route.page === "run" || route.page === "run-detail") && (
            <RunGroupChatPage
              control={state.control}
              portfolio={state.portfolio}
              journeys={state.journeys}
              initialRunId={route.runId}
              onRetry={() => void loadConsole()}
            />
          )}
          {route.page === "results" && (
            <ResultsPage
              journeys={state.journeys}
              providerHealth={state.providerHealth}
              budgetStatus={state.budgetStatus}
              liveResearchSummary={state.liveResearchSummary}
              control={state.control}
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
