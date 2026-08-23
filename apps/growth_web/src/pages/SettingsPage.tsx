import { useEffect, useState } from "react";
import { getSettings, updateSettings, type Settings } from "../tanchi-client";

export default function SettingsPage() {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  const load = () => {
    setError(null);
    getSettings()
      .then(setSettings)
      .catch((err) => setError(err instanceof Error ? err.message : "加载失败。"));
  };

  useEffect(load, []);

  const patchMarket = (marketId: string, patch: Partial<Settings["markets"][number]>) => {
    setSettings((current) =>
      current === null
        ? current
        : {
            ...current,
            markets: current.markets.map((m) => (m.id === marketId ? { ...m, ...patch } : m)),
          },
    );
  };

  const save = async () => {
    if (settings === null) return;
    setSaving(true);
    setSaved(false);
    try {
      const next = await updateSettings({
        company: settings.company,
        resources: settings.resources,
        markets: settings.markets,
      });
      setSettings(next);
      setSaved(true);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败。");
    } finally {
      setSaving(false);
    }
  };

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

  if (settings === null) {
    return <div className="page loading">加载中…</div>;
  }

  return (
    <div className="page">
      <div className="page-head">
        <h1>设置</h1>
        <button className="primary" onClick={save} disabled={saving}>
          {saving ? "保存中…" : "保存"}
        </button>
        {saved && <span className="muted">已保存</span>}
      </div>

      <section className="card">
        <h2>产品</h2>
        <p>
          <strong>{settings.product.name || "未配置"}</strong>
        </p>
        {settings.product.sellingPoints.length > 0 && (
          <ul className="plain-list">
            {settings.product.sellingPoints.map((point, index) => (
              <li key={index}>{point}</li>
            ))}
          </ul>
        )}
        <p className="muted">产品图册由引擎运行时从 Showra Catalog 自动挑选，无需手动维护。</p>
      </section>

      {settings.markets.map((market) => (
        <section className="card" key={market.id}>
          <div className="row">
            <h2>{market.name}</h2>
            <span className="muted">{market.region || market.country}</span>
          </div>

          <div className="form-grid">
            <label>
              每天发现企业数
              <input
                type="number"
                min={1}
                max={200}
                value={market.leadsPerDay}
                onChange={(e) => patchMarket(market.id, { leadsPerDay: Number(e.target.value) })}
              />
            </label>
            <label>
              每天运行次数
              <select
                value={market.runsPerDay}
                onChange={(e) => patchMarket(market.id, { runsPerDay: Number(e.target.value) })}
              >
                {[1, 2, 3, 4].map((n) => (
                  <option key={n} value={n}>
                    {n} 次
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="muted">
            每天运行 {market.runsPerDay} 次：
            {market.runsPerDay === 1 && " 09:00"}
            {market.runsPerDay === 2 && " 09:00、15:00"}
            {market.runsPerDay === 3 && " 08:00、14:00、20:00"}
            {market.runsPerDay === 4 && " 08:00、12:00、16:00、20:00"}
          </p>

          {market.icps.length > 0 && (
            <div className="kv">
              {market.icps.map((icp) => (
                <span key={icp.id}>
                  <em>目标客户</em>
                  {icp.name} · {icp.description}
                </span>
              ))}
            </div>
          )}
        </section>
      ))}
    </div>
  );
}
