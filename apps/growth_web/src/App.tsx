import { Activity, Boxes, Cable, Database, FileCheck2, RefreshCw, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useState } from "react";

import { getGrowthHealth, type GrowthHealth } from "./api";

type HealthState =
  | { kind: "loading" }
  | { kind: "healthy"; data: GrowthHealth }
  | { kind: "error"; message: string };

const futureModules = [
  "可信事实与能力模型",
  "动态行业模型",
  "目标账户与需求信号",
  "机会筛选与验证",
];

export default function App() {
  const [health, setHealth] = useState<HealthState>({ kind: "loading" });

  const loadHealth = useCallback(async (signal?: AbortSignal) => {
    setHealth({ kind: "loading" });
    try {
      const data = await getGrowthHealth(signal);
      setHealth({ kind: "healthy", data });
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") return;
      setHealth({
        kind: "error",
        message: error instanceof Error ? error.message : "Growth API 暂时不可用。",
      });
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void loadHealth(controller.signal);
    return () => controller.abort();
  }, [loadHealth]);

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
          <a className="nav-item active" href="#overview" aria-current="page">
            <Activity size={18} aria-hidden="true" />
            工程状态
          </a>
          <p className="nav-label">后续阶段</p>
          {futureModules.map((module) => (
            <span className="nav-item disabled" key={module} aria-disabled="true">
              <span className="nav-dot" aria-hidden="true" />
              {module}
            </span>
          ))}
        </nav>

        <div className="phase-note">
          <ShieldCheck size={18} aria-hidden="true" />
          <div>
            <strong>Phase 0</strong>
            <span>工程基线与边界验证</span>
          </div>
        </div>
      </aside>

      <main id="main-content">
        <header className="topbar">
          <div>
            <p className="eyebrow">工业采购机会发现系统</p>
            <h1>Growth 工程基线</h1>
          </div>
          <span className="environment-badge">Development</span>
        </header>

        <div className="content" id="overview">
          <section className="intro" aria-labelledby="intro-title">
            <div>
              <p className="section-kicker">当前实施范围</p>
              <h2 id="intro-title">边界先于功能</h2>
              <p>
                Growth 与 Catalog 位于同一仓库，但保持独立服务、独立数据和版本化接口。
                当前页面只验证应用壳层、API 连通性和工程边界。
              </p>
            </div>
            <FileCheck2 size={40} aria-hidden="true" />
          </section>

          <section aria-labelledby="health-title">
            <div className="section-heading">
              <div>
                <p className="section-kicker">运行状态</p>
                <h2 id="health-title">服务连通性</h2>
              </div>
              <button
                className="icon-button"
                type="button"
                onClick={() => void loadHealth()}
                disabled={health.kind === "loading"}
                aria-label="重新检查 Growth API"
              >
                <RefreshCw
                  size={18}
                  aria-hidden="true"
                  className={health.kind === "loading" ? "spinning" : undefined}
                />
              </button>
            </div>

            <div className="status-card" aria-live="polite">
              <span className={`status-indicator ${health.kind}`} aria-hidden="true" />
              <div>
                <strong>
                  {health.kind === "loading" && "正在连接 Growth API"}
                  {health.kind === "healthy" && "Growth API 运行正常"}
                  {health.kind === "error" && "Growth API 暂不可用"}
                </strong>
                <p>
                  {health.kind === "loading" && "正在检查 /api/v1/growth/health/live"}
                  {health.kind === "healthy" &&
                    `${health.data.service} · Phase ${health.data.phase}`}
                  {health.kind === "error" && health.message}
                </p>
              </div>
            </div>
          </section>

          <section aria-labelledby="boundaries-title">
            <div className="section-heading">
              <div>
                <p className="section-kicker">Monorepo 契约</p>
                <h2 id="boundaries-title">三个明确边界</h2>
              </div>
            </div>
            <div className="boundary-grid">
              <article>
                <Cable size={21} aria-hidden="true" />
                <h3>版本化接口</h3>
                <p>Catalog 与 Growth 只通过 Product Fact API 和共享 Schema 交换数据。</p>
              </article>
              <article>
                <Database size={21} aria-hidden="true" />
                <h3>独立数据</h3>
                <p>两个服务使用独立数据库与迁移，不通过跨库查询绕过领域边界。</p>
              </article>
              <article>
                <ShieldCheck size={21} aria-hidden="true" />
                <h3>确定性权限</h3>
                <p>组织隔离、RBAC、审计和外发许可由服务端代码执行。</p>
              </article>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
