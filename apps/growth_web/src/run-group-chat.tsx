import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Compass,
  FlaskConical,
  Layers,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  Sparkles,
  Star,
  Users,
  Workflow,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  authorizeAndStartGrowthMandate,
  authorizeLiveResearchMandate,
  getTeamRunTimeline,
  pollGrowthRuntimeCommand,
  streamTeamRunTimeline,
  type GrowthControlPlaneView,
  type GrowthMandate,
  type GrowthPortfolioView,
  type JourneyOperationsView,
  type TeamRun,
  type TeamRunTimelineEntry,
} from "./api";

type ResourceState<T> =
  | { kind: "loading" }
  | { kind: "ready"; data: T }
  | { kind: "error"; message: string };

const statusLabels: Record<string, string> = {
  ACTIVE: "运行中",
  BLOCKED: "已阻断",
  CANCELLED: "已取消",
  COMPLETED: "已完成",
  DEGRADED: "运行受限",
  FAILED: "失败",
  NOOP: "无进展",
  OPEN: "待处理",
  PAUSED: "已暂停",
  PROGRESSED: "有进展",
  QUEUED: "排队中",
  RUNNING: "执行中",
  SKIPPED: "已跳过",
  STOPPED: "已停止",
  SUCCEEDED: "成功",
  TIMED_OUT: "已超时",
};

const roleMeta: Record<
  string,
  { label: string; phase: string; icon: typeof Users; tone: string }
> = {
  ACCOUNT_RESEARCHER: { label: "找客户组", phase: "找客户", icon: Users, tone: "blue" },
  MARKET_RESEARCHER: { label: "找客户组", phase: "找客户", icon: Users, tone: "blue" },
  PORTFOLIO_STRATEGIST: { label: "定方向组", phase: "定方向", icon: Compass, tone: "violet" },
  SOURCE_VERIFIER: { label: "核来源组", phase: "核来源", icon: ShieldCheck, tone: "teal" },
  EXPERIMENT_MANAGER: { label: "做实验组", phase: "做实验", icon: FlaskConical, tone: "amber" },
  CONTENT_SPECIALIST: { label: "做页面组", phase: "做页面", icon: Layers, tone: "cyan" },
  ENGAGEMENT_AGENT: { label: "发消息组", phase: "发消息", icon: Send, tone: "emerald" },
  RISK_REVIEWER: { label: "审核组", phase: "做审核", icon: ShieldCheck, tone: "rose" },
};

const roleOrder = [
  "ACCOUNT_RESEARCHER",
  "MARKET_RESEARCHER",
  "PORTFOLIO_STRATEGIST",
  "SOURCE_VERIFIER",
  "EXPERIMENT_MANAGER",
  "CONTENT_SPECIALIST",
  "ENGAGEMENT_AGENT",
  "RISK_REVIEWER",
];

const artifactLabels: Record<string, string> = {
  ACCOUNT_RESEARCH_PROPOSAL: "客户研究建议",
  ACCOUNT_DISCOVERY_QUERY_PLAN: "找客户计划",
  QUERY_PLAN_RISK_REVIEW: "查询风险审核",
  CONTENT_PLAN: "页面计划",
  CONTROLLED_PRIVATE_PAGE_SEMANTIC_PLAN: "专属页面计划",
  LANDING_SEMANTIC_PROPOSAL: "落地页建议",
  ENGAGEMENT_PLAN: "触达计划",
  EXPERIMENT_EXECUTION_PLAN: "实验计划",
  HYPOTHESIS_PROPOSAL: "方向建议",
  MARKET_RESEARCH: "市场研究",
  NEXT_ACTION_PROPOSAL: "下一步建议",
  RISK_REVIEW: "风险审核",
  SOURCE_VERIFICATION: "来源核实",
};

function roleMetaFor(role: string | undefined) {
  return roleMeta[role ?? ""] ?? {
    label: role ?? "AI 组",
    phase: "执行",
    icon: Workflow,
    tone: "slate",
  };
}

function labelStatus(value?: string | null): string {
  if (!value) return "未确认";
  return statusLabels[value] ?? value;
}

function formatTime(value?: string | null): string {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Asia/Shanghai",
  }).format(parsed);
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "服务暂时不可用，请稍后再试。";
}

function idempotencyKey(prefix: string): string {
  const entropy = globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random()}`;
  return `growth-web:${prefix}:${entropy}`.slice(0, 128);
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

type ChatMessage = {
  id: string;
  role: string;
  text: string;
  time: string;
  status?: string;
  mentions: string[];
  attachments: string[];
  ownerDecision?: boolean;
  system?: boolean;
};

function workItemStatus(status: string): { label: string; tone: string } {
  if (status === "RUNNING") return { label: "正在干活", tone: "running" };
  if (status === "SUCCEEDED") return { label: "干完了", tone: "done" };
  if (status === "FAILED") return { label: "出问题", tone: "error" };
  if (status === "RETRY_WAIT") return { label: "等待重试", tone: "attention" };
  if (status === "CANCELLED") return { label: "已取消", tone: "idle" };
  if (status === "SKIPPED") return { label: "跳过", tone: "idle" };
  return { label: labelStatus(status), tone: "waiting" };
}

function nextRole(role: string): string | null {
  const index = roleOrder.indexOf(role);
  if (index < 0 || index === roleOrder.length - 1) return null;
  return roleOrder[index + 1];
}

function artifactSummary(payload: Record<string, unknown> | undefined): string | null {
  if (!payload || typeof payload !== "object") return null;
  const candidate = payload.company_name || payload.account_name || payload.candidate_name;
  if (typeof candidate === "string" && candidate.trim()) return candidate.trim();
  const product = payload.product_name || payload.name;
  if (typeof product === "string" && product.trim()) return product.trim();
  if (Array.isArray(payload.products)) return `${payload.products.length} 个产品`;
  if (Array.isArray(payload.candidates)) return `${payload.candidates.length} 家公司`;
  return null;
}

function buildMessages(
  entries: TeamRunTimelineEntry[],
  run: TeamRun | null,
): ChatMessage[] {
  const messages: ChatMessage[] = [];
  const workItemStarted = new Set<string>();
  for (const entry of entries) {
    const resource = (entry.resource ?? {}) as Record<string, unknown>;
    const id = `${entry.resource_type}:${String(resource.id ?? entry.occurred_at)}`;
    if (entry.resource_type === "WORK_ITEM") {
      const role = String(resource.assigned_role ?? "");
      const status = String(resource.status ?? "QUEUED");
      const meta = roleMetaFor(role);
      const tone = workItemStatus(status);
      const startedAt = String(resource.created_at ?? entry.occurred_at);
      const finishedAt = String(resource.updated_at ?? "");
      if (!workItemStarted.has(`${id}:start`)) {
        workItemStarted.add(`${id}:start`);
        messages.push({
          id: `${id}:start`,
          role,
          text: `接手「${meta.phase}」`,
          time: formatTime(startedAt),
          status,
          mentions: [],
          attachments: [],
        });
      }
      if (
        (status === "SUCCEEDED" || status === "FAILED" || status === "CANCELLED") &&
        finishedAt &&
        finishedAt !== startedAt
      ) {
        const next = status === "SUCCEEDED" ? nextRole(role) : null;
        messages.push({
          id: `${id}:end`,
          role,
          text: tone.label,
          time: formatTime(finishedAt),
          status,
          mentions: next ? [next] : [],
          attachments: [],
        });
      }
      continue;
    }
    if (entry.resource_type === "ARTIFACT") {
      const role = String(resource.producer_role ?? "");
      const artifactType = String(resource.artifact_type ?? "");
      const summary = artifactSummary(resource.structured_payload as Record<string, unknown>);
      const title = artifactLabels[artifactType] ?? artifactType;
      messages.push({
        id,
        role,
        text: summary ? `产出一份「${title}」：${summary}` : `产出一份「${title}」`,
        time: formatTime(String(resource.created_at ?? entry.occurred_at)),
        status: String(resource.status ?? ""),
        mentions: [],
        attachments: [artifactType],
      });
      continue;
    }
    if (entry.resource_type === "MEMORY") {
      const role = String(resource.created_by_role ?? "");
      const memoryType = String(resource.memory_type ?? "客户资料");
      messages.push({
        id,
        role,
        text: `记了一条「${memoryType}」`,
        time: formatTime(String(resource.created_at ?? entry.occurred_at)),
        status: "",
        mentions: [],
        attachments: [memoryType],
      });
      continue;
    }
    if (entry.resource_type === "COMMAND") {
      const commandType = String(resource.command_type ?? "");
      const actorType = String(resource.actor_type ?? "");
      const commandStatus = String(resource.status ?? "");
      const byOwner = actorType === "USER";
      messages.push({
        id,
        role: "OWNER",
        text: byOwner
          ? `老板按下「${commandLabel(commandType)}」`
          : `系统执行「${commandLabel(commandType)}」`,
        time: formatTime(String(resource.created_at ?? entry.occurred_at)),
        status: commandStatus,
        mentions: [],
        attachments: [],
        system: true,
      });
      continue;
    }
    if (entry.resource_type === "EVENT") {
      messages.push({
        id,
        role: "OWNER",
        text: "收到一条外部事件，系统已经接手。",
        time: formatTime(String(resource.occurred_at ?? entry.occurred_at)),
        status: "",
        mentions: [],
        attachments: [],
        system: true,
      });
    }
  }
  if (run) {
    messages.push({
      id: `team-run:${run.id}:created`,
      role: "OWNER",
      text: "本轮开始",
      time: formatTime(run.created_at),
      status: run.status,
      mentions: [],
      attachments: [],
      system: true,
    });
    if (run.completed_at) {
      messages.push({
        id: `team-run:${run.id}:completed`,
        role: "OWNER",
        text: `本轮结束：${labelStatus(run.outcome) || labelStatus(run.status)}`,
        time: formatTime(run.completed_at),
        status: run.status,
        mentions: [],
        attachments: [],
        system: true,
      });
    }
  }
  messages.sort((left, right) => left.time.localeCompare(right.time));
  return messages;
}

function commandLabel(commandType: string): string {
  const labels: Record<string, string> = {
    START: "开始",
    PAUSE: "暂停",
    RESUME: "继续",
    STOP: "停下",
    WAKE: "唤醒",
    CANCEL_TEAM_RUN: "取消本轮",
  };
  return labels[commandType] ?? commandType;
}

function AgentAvatar({ role, tone }: { role: string; tone?: string }) {
  const meta = roleMetaFor(role);
  const Icon = meta.icon;
  return (
    <span className={`gchat-avatar gchat-avatar-${meta.tone}`} aria-hidden="true">
      <span className="gchat-avatar-glass" />
      <Icon size={18} strokeWidth={2} />
    </span>
  );
}

function StatusDot({ tone }: { tone: string }) {
  return <span className={`gchat-dot gchat-dot-${tone}`} aria-hidden="true" />;
}

function ChatBubble({ message, index }: { message: ChatMessage; index: number }) {
  if (message.system) {
    return (
      <div
        className="gchat-message gchat-message-system"
        style={{ animationDelay: `${Math.min(index, 8) * 40}ms` }}
      >
        <span className="gchat-system-line" />
        <span>{message.text}</span>
        <span className="gchat-system-line" />
      </div>
    );
  }
  const meta = roleMetaFor(message.role);
  return (
    <div
      className={`gchat-message ${message.role === "OWNER" ? "gchat-message-owner" : ""}`}
      style={{ animationDelay: `${Math.min(index, 8) * 40}ms` }}
    >
      <AgentAvatar role={message.role} />
      <div className="gchat-bubble">
        <div className="gchat-bubble-head">
          <strong>{meta.label}</strong>
          <time>{message.time}</time>
        </div>
        <p>{message.text}</p>
        {message.attachments.length > 0 && (
          <div className="gchat-attachments">
            {message.attachments.map((attachment, attachmentIndex) => (
              <span className="gchat-attachment" key={`${attachment}-${attachmentIndex}`}>
                <Sparkles size={13} aria-hidden="true" />
                {artifactLabels[attachment] ?? attachment}
              </span>
            ))}
          </div>
        )}
        {message.mentions.length > 0 && (
          <div className="gchat-mentions">
            {message.mentions.map((mention) => (
              <span className="gchat-mention" key={mention}>
                <AgentAvatar role={mention} />
                {roleMetaFor(mention).label}
              </span>
            ))}
          </div>
        )}
        {message.status && (
          <span className={`gchat-status gchat-status-${workItemStatus(message.status).tone}`}>
            <StatusDot tone={workItemStatus(message.status).tone} />
            {workItemStatus(message.status).label}
          </span>
        )}
      </div>
    </div>
  );
}

function Roster({ messages, entries }: { messages: ChatMessage[]; entries: TeamRunTimelineEntry[] }) {
  const statusByRole = useMemo(() => {
    const map = new Map<string, { status: string; updatedAt: string }>();
    for (const entry of entries) {
      if (entry.resource_type !== "WORK_ITEM") continue;
      const resource = (entry.resource ?? {}) as Record<string, unknown>;
      const role = String(resource.assigned_role ?? "");
      const status = String(resource.status ?? "QUEUED");
      const updatedAt = String(resource.updated_at ?? "");
      const existing = map.get(role);
      if (!existing || updatedAt > existing.updatedAt) map.set(role, { status, updatedAt });
    }
    return map;
  }, [entries]);

  const roles = useMemo(() => {
    const seen = new Set<string>();
    for (const message of messages) if (!message.system && !seen.has(message.role)) seen.add(message.role);
    return Array.from(seen).sort(
      (left, right) => roleOrder.indexOf(left) - roleOrder.indexOf(right),
    );
  }, [messages]);

  return (
    <div className="gchat-roster">
      {roles.map((role) => {
        const meta = roleMetaFor(role);
        const item = statusByRole.get(role);
        const tone = item ? workItemStatus(item.status).tone : "waiting";
        const label = item ? workItemStatus(item.status).label : "还没轮到";
        return (
          <div className="gchat-roster-item" key={role}>
            <AgentAvatar role={role} />
            <span className="gchat-roster-copy">
              <strong>{meta.label}</strong>
              <small>{label}</small>
            </span>
            <StatusDot tone={tone} />
          </div>
        );
      })}
    </div>
  );
}

function mergeTimelineEntries(
  current: TeamRunTimelineEntry[],
  incoming: TeamRunTimelineEntry[],
): TeamRunTimelineEntry[] {
  const index = new Map<string, TeamRunTimelineEntry>();
  for (const entry of current) {
    const resource = (entry.resource ?? {}) as Record<string, unknown>;
    index.set(`${entry.resource_type}:${String(resource.id ?? entry.occurred_at)}`, entry);
  }
  for (const entry of incoming) {
    const resource = (entry.resource ?? {}) as Record<string, unknown>;
    index.set(`${entry.resource_type}:${String(resource.id ?? entry.occurred_at)}`, entry);
  }
  return Array.from(index.values());
}

function GroupChatBoard({
  run,
  openHandoffs,
}: {
  run: TeamRun;
  openHandoffs: number;
}) {
  const [entries, setEntries] = useState<TeamRunTimelineEntry[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const controllerRef = useRef<AbortController | null>(null);
  const fallbackTimerRef = useRef<number | null>(null);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const next = await getTeamRunTimeline(run.id, signal);
        setEntries(next);
        setError("");
      } catch (loadError) {
        if (signal?.aborted) return;
        setError(errorMessage(loadError));
      } finally {
        if (!signal?.aborted) setLoading(false);
      }
    },
    [run.id],
  );

  useEffect(() => {
    const controller = new AbortController();
    controllerRef.current = controller;
    setLoading(true);
    void load(controller.signal).then(() => {
      if (controller.signal.aborted) return;
      if (run.status !== "RUNNING" && run.status !== "ACTIVE") return;
      streamTeamRunTimeline(
        run.id,
        (batch) => setEntries((current) => mergeTimelineEntries(current, batch)),
        controller.signal,
      ).catch(() => {
        if (controller.signal.aborted) return;
        fallbackTimerRef.current = window.setInterval(() => {
          if (document.visibilityState !== "visible") return;
          void load(controller.signal);
        }, 15000);
      });
    });
    return () => {
      controller.abort();
      if (fallbackTimerRef.current !== null) {
        window.clearInterval(fallbackTimerRef.current);
        fallbackTimerRef.current = null;
      }
    };
  }, [load, run.id]);

  const messages = useMemo(() => buildMessages(entries, run), [entries, run]);
  const isActive = run.status === "RUNNING" || run.status === "ACTIVE";
  const hasAgentMessages = messages.some((message) => !message.system);

  return (
    <div className="gchat-board">
      <div className="gchat-side">
        <div className="gchat-side-head">
          <span className="gchat-machine-status">
            <StatusDot tone={isActive ? "running" : "idle"} />
            <span>{isActive ? "机器正在干活" : "机器待命"}</span>
          </span>
          <small>第 {run.id.slice(0, 8)} 轮</small>
        </div>
        <Roster messages={messages} entries={entries} />
      </div>
      <div className="gchat-stream" aria-live="polite">
        <div className="gchat-stream-head">
          <div>
            <span className="gchat-kicker">AI 团队工作群</span>
            <strong>这一轮大家在干什么</strong>
          </div>
          {openHandoffs > 0 && (
            <a className="gchat-handoff-link" href="#actions">
              <AlertTriangle size={15} aria-hidden="true" />
              {openHandoffs} 件等你处理
            </a>
          )}
        </div>
        <div className="gchat-messages">
          {loading ? (
            <div className="gchat-empty">
              <RefreshCw className="spinning" size={18} aria-hidden="true" />
              正在读取这一轮…
            </div>
          ) : error ? (
            <div className="gchat-empty gchat-error" role="alert">
              <AlertTriangle size={18} aria-hidden="true" />
              {error}
              <button className="text-button" type="button" onClick={() => void load()}>
                重试
              </button>
            </div>
          ) : messages.length === 0 ? (
            <div className="gchat-empty">这一轮还没有消息。</div>
          ) : (
            messages.map((message, index) => (
              <ChatBubble key={message.id} message={message} index={index} />
            ))
          )}
        </div>
        <div className="gchat-composer" aria-hidden={isActive ? undefined : "true"}>
          {isActive ? (
            <>
              <span className="gchat-typing-dots">
                <i />
                <i />
                <i />
              </span>
              <span>AI 团队正在输入…</span>
            </>
          ) : (
            <span>
              {hasAgentMessages
                ? "这一轮已经结束。"
                : "这一轮只有开始和结束记录，暂未生成 Agent 明细。"}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}

function RunGroupChatPage({
  control,
  portfolio,
  journeys,
  initialRunId,
  onRetry,
}: {
  control: ResourceState<GrowthControlPlaneView>;
  portfolio: ResourceState<GrowthPortfolioView>;
  journeys: ResourceState<JourneyOperationsView>;
  initialRunId: string | null;
  onRetry: () => void;
}) {
  const [selectedRunId, setSelectedRunId] = useState<string | null>(initialRunId);
  const [startState, setStartState] = useState<{
    kind: "idle" | "busy" | "success" | "error";
    message?: string;
  }>({ kind: "idle" });

  const controlData = control.kind === "ready" ? control.data : null;
  const runs = controlData?.teamRuns ?? [];
  const latest = controlData?.latestTeamRun ?? null;
  const binding = controlData?.runtime.runtime_binding ?? null;
  const mandates = controlData?.mandates ?? [];
  const scenario = portfolio.kind === "ready" ? portfolio.data.dashboard.scenario : null;

  const selectedRun =
    runs.find((run) => run.id === selectedRunId) ??
    latest ??
    runs[0] ??
    null;

  useEffect(() => {
    if (initialRunId) {
      setSelectedRunId(initialRunId);
    } else if (!selectedRunId && latest) {
      setSelectedRunId(latest.id);
    }
  }, [initialRunId, latest, selectedRunId]);

  const liveDraft = latestMandate(mandates, "LIVE", "DRAFT");
  const dryRunDraft = latestMandate(mandates, "DRY_RUN", "DRAFT");
  const dryRunAuthorized = currentMandate(mandates, "DRY_RUN");
  const basis = liveDraft ?? dryRunDraft ?? dryRunAuthorized;
  const openBinding = binding !== null && binding.observed_state !== "STOPPED";
  const startProfile =
    scenario?.status === "ACTIVE" && scenario.execution_profile === "OFFLINE_REPLAY"
      ? { execution_profile: "OFFLINE_REPLAY" as const, scenario_id: scenario.id }
      : scenario === null
        ? { execution_profile: "RUNTIME_PROBE" as const }
        : null;
  const liveStartable =
    basis?.execution_mode === "LIVE" && isReadOnlyLiveResearchMandate(basis) && !openBinding;
  const dryRunStartable =
    basis?.execution_mode === "DRY_RUN" && startProfile !== null && !openBinding;
  const startable = liveStartable || dryRunStartable;

  const handleStart = () => {
    if (!basis || !startable) return;
    setStartState({
      kind: "busy",
      message:
        basis.execution_mode === "LIVE"
          ? "正在启动真实公开信息研究；外发保持关闭…"
          : "正在启动新一轮…",
    });
    const key = idempotencyKey("run-start:" + basis.id);
    void (async () => {
      try {
        const response =
          basis.execution_mode === "LIVE"
            ? await authorizeLiveResearchMandate(basis.id, key)
            : await authorizeAndStartGrowthMandate(basis.id, startProfile!, key);
        await pollGrowthRuntimeCommand(response.command.id);
        setStartState({
          kind: "success",
          message:
            basis.execution_mode === "LIVE"
              ? "真实公开信息研究已启动；当前不会联系任何企业。"
              : "新一轮已启动，正在运行。",
        });
        onRetry();
      } catch (error) {
        setStartState({ kind: "error", message: errorMessage(error) });
      }
    })();
  };

  if (control.kind === "loading") {
    return (
      <div className="page-stack">
        <div className="gchat-empty-page">
          <RefreshCw className="spinning" size={18} aria-hidden="true" />
          正在读取运行记录…
        </div>
      </div>
    );
  }
  if (control.kind === "error") {
    return (
      <div className="page-stack">
        <div className="gchat-empty-page gchat-error" role="alert">
          <AlertTriangle size={18} aria-hidden="true" />
          {control.message}
          <button className="text-button" type="button" onClick={onRetry}>
            重试
          </button>
        </div>
      </div>
    );
  }

  const openHandoffs =
    journeys.kind === "ready"
      ? journeys.data.handoffs.filter((item) => item.status === "OPEN").length
      : 0;

  return (
    <div className="page-stack gchat-page">
      <section className="gchat-hero">
        <div className="gchat-hero-copy">
          <p className="section-kicker">运行记录</p>
          <h2 id="run-title">AI 团队工作群</h2>
          <p>看大家怎么分工，谁在等谁，谁需要你点头。</p>
        </div>
        <div className="gchat-hero-actions">
          {selectedRun && (
            <span className="gchat-run-count">
              <Workflow size={15} aria-hidden="true" />
              共 {runs.length} 轮
            </span>
          )}
          {basis ? (
            <button
              className="primary-button"
              type="button"
              onClick={handleStart}
              disabled={!startable || startState.kind === "busy"}
            >
              {startState.kind === "busy" ? (
                <RefreshCw className="spinning" size={16} aria-hidden="true" />
              ) : (
                <Play size={16} aria-hidden="true" />
              )}
              {startState.kind === "busy"
                ? "正在启动…"
                : basis.execution_mode === "LIVE"
                  ? "开始检查（零外发）"
                  : "开始新一轮"}
            </button>
          ) : (
            <a className="primary-button" href="#invest">
              去授权
            </a>
          )}
        </div>
        {startState.kind !== "idle" && (
          <p
            className={`form-message ${
              startState.kind === "error" ? "error" : startState.kind === "success" ? "success" : "pending"
            }`}
            role={startState.kind === "error" ? "alert" : "status"}
          >
            {startState.message}
          </p>
        )}
      </section>

      {runs.length > 1 && (
        <div className="gchat-round-tabs" role="tablist" aria-label="选择运行轮次">
          {runs.map((run, index) => {
            const ordinal = runs.length - index;
            const active = run.id === selectedRun?.id;
            return (
              <button
                key={run.id}
                type="button"
                role="tab"
                aria-selected={active}
                className={active ? "active" : ""}
                onClick={() => setSelectedRunId(run.id)}
              >
                第 {ordinal} 轮
              </button>
            );
          })}
        </div>
      )}

      {selectedRun ? (
        <GroupChatBoard run={selectedRun} openHandoffs={openHandoffs} />
      ) : (
        <div className="gchat-empty-page">还没有运行记录。</div>
      )}
    </div>
  );
}

export default RunGroupChatPage;
