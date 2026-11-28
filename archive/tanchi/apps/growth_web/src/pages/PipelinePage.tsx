import { useEffect, useState } from "react";
import { getProspects, type Prospect } from "../tanchi-client";
import { channelLabels, formatDate, fullName, stageLabels } from "../labels";

export default function PipelinePage() {
  const [prospects, setProspects] = useState<Prospect[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [stageFilter, setStageFilter] = useState<string>("");

  const load = () => {
    setError(null);
    getProspects()
      .then(setProspects)
      .catch((err) => setError(err instanceof Error ? err.message : "加载失败。"));
  };

  useEffect(load, []);

  if (error) {
    return (
      <div className="page">
        <p className="error">{error}</p>
        <button className="primary" onClick={load}>
          重试
        </button>
      </div>
    );
  }

  if (prospects === null) {
    return <div className="page loading">加载中…</div>;
  }

  if (prospects.length === 0) {
    return (
      <div className="page">
        <div className="empty">
          <p>还没有企业。点左下角「立即运行」开始自动发现。</p>
        </div>
      </div>
    );
  }

  const stages = Array.from(new Set(prospects.map((p) => p.stage)));
  const visible = stageFilter ? prospects.filter((p) => p.stage === stageFilter) : prospects;

  return (
    <div className="page">
      <div className="page-head">
        <h1>企业</h1>
        <span className="muted">{prospects.length} 家</span>
      </div>

      <div className="filters">
        <button className={stageFilter === "" ? "chip active" : "chip"} onClick={() => setStageFilter("")}>
          全部
        </button>
        {stages.map((s) => (
          <button
            key={s}
            className={stageFilter === s ? "chip active" : "chip"}
            onClick={() => setStageFilter(s)}
          >
            {stageLabels[s] ?? s}
          </button>
        ))}
      </div>

      <table className="data-table">
        <thead>
          <tr>
            <th>企业</th>
            <th>联系人</th>
            <th>市场</th>
            <th>渠道</th>
            <th>阶段</th>
            <th>评分</th>
            <th>发现时间</th>
          </tr>
        </thead>
        <tbody>
          {visible.map((p) => (
            <tr key={p.id}>
              <td>
                <a href={`#/lead/${p.id}`} className="strong">
                  {p.company || "—"}
                </a>
              </td>
              <td>{fullName(p.firstName, p.lastName)}</td>
              <td>{p.market || "—"}</td>
              <td>{channelLabels[p.channel] ?? p.channel}</td>
              <td>
                <span className={`badge badge-${p.stage}`}>{stageLabels[p.stage] ?? p.stage}</span>
              </td>
              <td>{p.score ?? "—"}</td>
              <td>{formatDate(p.createdAt)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
