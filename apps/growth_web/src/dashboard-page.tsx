import { ChevronRight } from "lucide-react";

import {
  budgetPresentation,
  formatMoney,
  formatShortTime,
  handoffTypeLabels,
  isResearchOnlyBudget,
  journeyFunnel,
  labelStatus,
  StatePanel,
  type ResourceState,
} from "./console-utils";
import {
  type BudgetStatusView,
  type GrowthControlPlaneView,
  type GrowthPortfolioView,
  type JourneyOperationsView,
} from "./api";

export default function DashboardPage({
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
  const latestRun = control.kind === "ready" ? control.data.latestTeamRun : null;
  const teamRuns = control.kind === "ready" ? control.data.teamRuns : [];
  const recentRuns = teamRuns.slice(0, 5);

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
  const researchOnly =
    budgetStatus.kind === "ready" ? isResearchOnlyBudget(budgetStatus.data) : false;
  const budgetPresentationView =
    budgetStatus.kind === "ready" ? budgetPresentation(budgetStatus.data) : null;
  const completedRuns = teamRuns.filter((run) => run.status === "COMPLETED").length;
  const failedRuns = teamRuns.filter((run) => run.status === "FAILED").length;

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
        <section className="surface-card dashboard-card" aria-label="我投入了什么">
          <p className="section-kicker">我投入了什么</p>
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
            <>
              <p className="budget-caption">
                {budgetPresentationView ? budgetPresentationView.label : "尚未激活授权"}
              </p>
              <p className="empty-copy">
                {budgetPresentationView?.note ??
                  "尚未激活授权；激活后这里展示预算占用与耗尽信号。"}
              </p>
            </>
          )}
        </section>

        <section className="surface-card dashboard-card" aria-label="你干了什么">
          <p className="section-kicker">你干了什么</p>
          <h3>最近动态</h3>
          {recentRuns.length ? (
            <ul className="dash-timeline">
              {recentRuns.map((run, index) => (
                <li key={run.id}>
                  <a href={"#run/" + run.id}>
                    <span className="dash-run-ordinal">第 {teamRuns.length - index} 轮</span>
                    <span className="dash-run-state">{labelStatus(run.status)}</span>
                    <time>{formatShortTime(run.completed_at ?? run.updated_at)}</time>
                    <ChevronRight size={16} aria-hidden="true" />
                  </a>
                </li>
              ))}
            </ul>
          ) : (
            <p className="empty-copy">还没有运行记录。</p>
          )}
          <a className="dash-more-link" href="#run">
            查看全部运行记录
          </a>
        </section>

        <section className="surface-card dashboard-card" aria-label="结果是什么">
          <p className="section-kicker">结果是什么</p>
          <h3>{researchOnly ? "研究进展" : "获客漏斗"}</h3>
          {researchOnly ? (
            <dl className="mini-research">
              <div>
                <dt>研究轮次</dt>
                <dd>{teamRuns.length}</dd>
              </div>
              <div>
                <dt>完成</dt>
                <dd>{completedRuns}</dd>
              </div>
              <div>
                <dt>失败</dt>
                <dd>{failedRuns}</dd>
              </div>
            </dl>
          ) : (
            <div className="mini-funnel">
              {funnel.slice(0, 5).map((step) => (
                <div className="mini-funnel-step" key={step.label}>
                  <strong>{step.value}</strong>
                  <small>{step.label}</small>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="surface-card dashboard-card" aria-label="我该做什么">
          <p className="section-kicker">我该做什么</p>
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
      </div>
    </div>
  );
}
