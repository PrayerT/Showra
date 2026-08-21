import {
  Activity,
  AlertTriangle,
  ArrowRight,
  ChevronRight,
  CircleAlert,
  ExternalLink,
  Eye,
  LockKeyhole,
  MessageSquareMore,
  PauseCircle,
  RefreshCw,
  ShieldCheck,
  Wallet,
  XCircle,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  acceptGrowthHandoff,
  getProspectJourneyInspection,
  resolveGrowthHandoff,
  type BudgetStatusView,
  type GrowthControlPlaneView,
  type Handoff,
  type HandoffResolutionAction,
  type JourneyOperationsView,
  type GrowthPortfolioView,
  type LiveResearchSummary,
  type PersonalizedPageVersion,
  type ProspectJourney,
  type ProspectJourneyDetail,
  type ProspectJourneyTimelineEntry,
  type ProviderHealthView,
} from "./api";
import {
  SectionHeading,
  StatePanel,
  StatusBadge,
  budgetPeriodLabel,
  budgetPresentation,
  errorMessage,
  formatMoney,
  formatShortTime,
  formatTime,
  handoffTypeLabels,
  idempotencyKey,
  isResearchOnlyBudget,
  journeyFunnel,
  labelStatus,
  type ResourceState,
} from "./console-utils";
import FunnelChart from "./funnel-chart";
const readinessLabels: Record<string, string> = {
  READY: "可以推广",
  REVIEW_REQUIRED: "待补充信息",
  NOT_READY: "暂不推广",
};

const salesHandoffTypes = new Set(["REPLY", "INQUIRY", "SAMPLE_REQUEST", "SALES_OPPORTUNITY"]);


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


function ResultsPage({
  journeys,
  providerHealth,
  budgetStatus,
  liveResearchSummary,
  control,
  onRetry,
}: {
  journeys: ResourceState<JourneyOperationsView>;
  providerHealth: ResourceState<ProviderHealthView>;
  budgetStatus: ResourceState<BudgetStatusView>;
  liveResearchSummary: ResourceState<LiveResearchSummary>;
  control: ResourceState<GrowthControlPlaneView>;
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
  const researchOnly =
    budgetStatus.kind === "ready" ? isResearchOnlyBudget(budgetStatus.data) : false;
  const budgetPresentationView =
    budgetStatus.kind === "ready" ? budgetPresentation(budgetStatus.data) : null;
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
  const teamRuns = control.kind === "ready" ? control.data.teamRuns : [];
  const recentRuns = teamRuns.slice(0, 5);
  const completedRuns = teamRuns.filter((run) => run.status === "COMPLETED").length;
  const failedRuns = teamRuns.filter((run) => run.status === "FAILED").length;
  const progressedRuns = teamRuns.filter((run) => run.outcome === "PROGRESSED").length;

  return (
    <div className="page-stack">
      <section className="hero-panel results-hero" aria-labelledby="results-title">
        <div>
          <p className="section-kicker">经营结果</p>
          <h2 id="results-title">获客进展</h2>
          <p>
            {researchOnly
              ? "当前为仅研究授权，机器在影子模式下检索与研判，暂不产生客户触达。"
              : "从企业发现、验证、触达到客户回应的完整进展；每一项均来自服务端确认的记录。"}
          </p>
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
        {researchOnly ? (
          <>
            <SectionHeading
              id="funnel-title"
              kicker="研究进度"
              title="影子研究进展"
              aside={<span className="subtle-label">研究阶段 · 不触达客户</span>}
            />
            <dl className="research-progress">
              <div>
                <dt>研究轮次</dt>
                <dd>{teamRuns.length}</dd>
              </div>
              <div>
                <dt>完成</dt>
                <dd>{completedRuns}</dd>
              </div>
              <div>
                <dt>有进展</dt>
                <dd>{progressedRuns}</dd>
              </div>
              <div>
                <dt>失败 / 受限</dt>
                <dd>{failedRuns}</dd>
              </div>
            </dl>
            {liveResearchSummary.kind === "ready" && (
              <>
                <p className="section-kicker">研究产出</p>
                <dl className="research-progress">
                  <div>
                    <dt>搜索任务</dt>
                    <dd>{liveResearchSummary.data.search_runs.total}</dd>
                  </div>
                  <div>
                    <dt>搜索尝试成功</dt>
                    <dd>{liveResearchSummary.data.search_attempts.succeeded ?? 0}</dd>
                  </div>
                  <div>
                    <dt>候选企业</dt>
                    <dd>{liveResearchSummary.data.candidate_observations}</dd>
                  </div>
                  <div>
                    <dt>来源证据</dt>
                    <dd>{liveResearchSummary.data.source_evidence_snapshots}</dd>
                  </div>
                  <div>
                    <dt>验证通过实体</dt>
                    <dd>{liveResearchSummary.data.legal_entity_identities}</dd>
                  </div>
                </dl>
              </>
            )}
            <p className="empty-copy" role="note">
              当前为仅研究授权，机器在影子模式下检索与研判，不创建客户旅程、不触达客户；
              激活触达授权后，这里会显示从发现到成交的获客漏斗。
            </p>
          </>
        ) : (
          <>
            <SectionHeading
              id="funnel-title"
              kicker="获客漏斗"
              title="从发现到成交"
              aside={<span className="subtle-label">状态投影，不是业务转化率</span>}
            />
            <FunnelChart steps={funnel} />
          </>
        )}
      </section>

      <section aria-labelledby="run-outcomes-title">
        <SectionHeading
          id="run-outcomes-title"
          kicker="每一轮产出"
          title="最近运行成果"
          aside={<span className="subtle-label">{recentRuns.length} 轮</span>}
        />
        {recentRuns.length ? (
          <ul className="dash-timeline">
            {recentRuns.map((run, index) => (
              <li key={run.id}>
                <a href={"#run/" + run.id}>
                  <span className="dash-run-ordinal">第 {teamRuns.length - index} 轮</span>
                  <span className="dash-run-state">{labelStatus(run.outcome) || "未记录"}</span>
                  <time>{formatShortTime(run.completed_at ?? run.updated_at)}</time>
                  <ChevronRight size={16} aria-hidden="true" />
                </a>
              </li>
            ))}
          </ul>
        ) : (
          <StatePanel kind="empty" title="还没有运行记录" message="系统还没跑过任何一轮。" />
        )}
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
                  <p className="channel-summary">
                    已送达 {providerHealth.data.providers.reduce((sum, p) => sum + p.delivered, 0)} ·
                    已发送 {providerHealth.data.providers.reduce((sum, p) => sum + p.sent, 0)} · 失败{" "}
                    {providerHealth.data.providers.reduce((sum, p) => sum + p.failed, 0)}
                  </p>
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
              {budgetPresentationView && (
                <span className={`budget-state ${budgetPresentationView.tone}`}>
                  {budgetPresentationView.label}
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
              (budgetPresentationView &&
              (budgetPresentationView.tone === "empty" ||
                budgetPresentationView.tone === "research") ? (
                <>
                  <dl className="compact-definitions">
                    <div>
                      <dt>授权</dt>
                      <dd>{budgetPresentationView.tone === "empty" ? "未激活" : "已激活"}</dd>
                    </div>
                    <div>
                      <dt>预算周期</dt>
                      <dd>{budgetPeriodLabel(budgetStatus.data.budget_period)}</dd>
                    </div>
                    {budgetStatus.data.updated_at && (
                      <div>
                        <dt>更新时间</dt>
                        <dd>{formatTime(budgetStatus.data.updated_at)}</dd>
                      </div>
                    )}
                  </dl>
                  <p className="empty-copy">{budgetPresentationView.note}</p>
                </>
              ) : (
                <>
                  <dl className="compact-definitions">
                    <div>
                      <dt>授权</dt>
                      <dd>已激活</dd>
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
                      <dd>{budgetPeriodLabel(budgetStatus.data.budget_period)}</dd>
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

type HandoffFilter = "ACTIONABLE" | "RESOLVED";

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
            排序分仅用于资源排序，不表示采购或成交概率；详情与时间线按运行批次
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
  const resolvedCount = displayedHandoffs.filter(
    (item) => item.status === "RESOLVED" || item.status === "CANCELLED",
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
            <strong>{resolvedCount}</strong>
            <span>已处理</span>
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
              ["RESOLVED", "已处理"],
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
            message="暂时没有需要您处理的事项；出现新的客户动作时会在这里提示您。"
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
  ACCOUNT_RESEARCHER: "客户研究",
  SOURCE_VERIFIER: "来源核实",
  EXPERIMENT_MANAGER: "实验管理",
  CONTENT_SPECIALIST: "内容策划",
  ENGAGEMENT_AGENT: "互动跟进",
  RISK_REVIEWER: "风险审核",
  PORTFOLIO_STRATEGIST: "组合策略",
  MARKET_RESEARCHER: "市场研究",
};

function agentRoleLabel(role: string): string {
  return agentRoleLabels[role] ?? role;
}

const agentPhaseOrder: Record<string, number> = {
  ACCOUNT_RESEARCHER: 0,
  MARKET_RESEARCHER: 0,
  PORTFOLIO_STRATEGIST: 1,
  SOURCE_VERIFIER: 2,
  EXPERIMENT_MANAGER: 3,
  CONTENT_SPECIALIST: 4,
  ENGAGEMENT_AGENT: 5,
  RISK_REVIEWER: 6,
};

const agentPhaseLabels: Record<string, string> = {
  ACCOUNT_RESEARCHER: "找客户",
  MARKET_RESEARCHER: "找客户",
  PORTFOLIO_STRATEGIST: "定方向",
  SOURCE_VERIFIER: "核来源",
  EXPERIMENT_MANAGER: "做实验",
  CONTENT_SPECIALIST: "做页面",
  ENGAGEMENT_AGENT: "做触达",
  RISK_REVIEWER: "做审核",
};

function agentPhaseLabel(role: string): string {
  return agentPhaseLabels[role] ?? "执行";
}

function orderedWorkItems<T extends { assigned_role: string }>(items: T[]): T[] {
  return [...items].sort(
    (a, b) =>
      (agentPhaseOrder[a.assigned_role] ?? 99) - (agentPhaseOrder[b.assigned_role] ?? 99),
  );
}


export { ActionsPage, ResultsPage };
