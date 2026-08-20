import {
  AlertTriangle,
  Boxes,
  BriefcaseBusiness,
  CheckCircle2,
  CircleAlert,
  Eye,
  FilePlus2,
  LockKeyhole,
  MailCheck,
  RefreshCw,
  Route,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import {
  authorizeAndStartGrowthMandate,
  authorizeLiveResearchMandate,
  createGrowthMandateVersion,
  pollGrowthRuntimeCommand,
  updateGrowthMandateDraft,
  type GrowthControlPlaneView,
  type GrowthMandate,
  type GrowthMandateDraftPatch,
  type GrowthPortfolioView,
  type RuntimeCommand,
} from "./api";
import {
  ChipList,
  SectionHeading,
  StatePanel,
  StatusBadge,
  budgetPeriodLabel,
  currentMandate,
  formatMoney,
  formatTime,
  isReadOnlyLiveResearchMandate,
  labelStatus,
  latestMandate,
  type ResourceState,
} from "./console-utils";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "服务暂时不可用，请稍后再试。";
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
      <span>系统正在维护，暂时不会发起新的外部动作；恢复后会自动继续。</span>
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

      {basis && openBinding && (
        <div className="mandate-command-context">
          <span>当前已有运行任务，启动入口保持关闭</span>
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
                      {formatMoney(mandate.total_budget)} / {budgetPeriodLabel(mandate.budget_period)}
                    </dd>
                  </div>
                  <div>
                    <dt>试验预算上限</dt>
                    <dd>{formatMoney(mandate.experiment_budget_cap)}</dd>
                  </div>
                  <div>
                    <dt>自动开始试验</dt>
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

          <article className="surface-card guardrail-card" aria-label="平台安全护栏">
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
        </>
      )}

      <footer className="data-footnote">
        <span>授权有效期：{formatTime(mandate?.expires_at)}</span>
      </footer>
    </div>
  );
}

export default InvestmentPage;

