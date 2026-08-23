import { useEffect, useState } from "react";
import { editMessage, getProspect, type LeadDetail } from "../tanchi-client";
import { channelLabels, formatDate, fullName } from "../labels";

export default function LeadPage({ id }: { id: string }) {
  const [lead, setLead] = useState<LeadDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);

  const load = () => {
    setError(null);
    getProspect(id)
      .then((data) => {
        setLead(data);
        setSubject(data.message?.subject ?? "");
        setBody(data.message?.body ?? "");
      })
      .catch((err) => setError(err instanceof Error ? err.message : "加载失败。"));
  };

  useEffect(load, [id]);

  const save = async () => {
    if (!lead?.message) return;
    setSaving(true);
    setSaved(false);
    try {
      await editMessage(lead.message.id, subject, body);
      setSaved(true);
      await load();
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

  if (lead === null) {
    return <div className="page loading">加载中…</div>;
  }

  return (
    <div className="page">
      <div className="page-head">
        <h1>{lead.company.name || "—"}</h1>
        <a href="#/" className="link">
          返回企业列表
        </a>
      </div>

      <section className="card">
        <div className="kv">
          <span>
            <em>联系人</em>
            {fullName(lead.firstName, lead.lastName)}
            {lead.role ? ` · ${lead.role}` : ""}
          </span>
          <span>
            <em>行业</em>
            {lead.company.sector ?? "—"}
          </span>
          <span>
            <em>地区</em>
            {lead.company.hq ?? "—"}
          </span>
          <span>
            <em>渠道</em>
            {channelLabels[lead.channel] ?? lead.channel}
          </span>
          {lead.email && (
            <span>
              <em>邮箱</em>
              {lead.email}
            </span>
          )}
          {lead.phone && (
            <span>
              <em>电话</em>
              {lead.phone}
            </span>
          )}
          {lead.siteUrl && (
            <span>
              <em>官网</em>
              <a href={lead.siteUrl} target="_blank" rel="noreferrer">
                打开
              </a>
            </span>
          )}
        </div>
      </section>

      {lead.facts.length > 0 && (
        <section className="card">
          <h2>研究事实</h2>
          <table className="data-table">
            <thead>
              <tr>
                <th>事实</th>
                <th>来源</th>
              </tr>
            </thead>
            <tbody>
              {lead.facts.map((fact, index) => (
                <tr key={index}>
                  <td>{fact.text}</td>
                  <td>
                    <a href={fact.sourceUrl} target="_blank" rel="noreferrer" className="link">
                      查看来源
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      {lead.angles.length > 0 && (
        <section className="card">
          <h2>切入角度</h2>
          <ul className="plain-list">
            {lead.angles.map((angle) => (
              <li key={angle.rank}>
                <strong>{angle.title}</strong>
                {angle.note && <span className="muted"> · {angle.note}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="card">
        <h2>外联草稿</h2>
        {lead.message ? (
          <>
            <label>
              主题
              <input value={subject} onChange={(e) => setSubject(e.target.value)} />
            </label>
            <label>
              正文
              <textarea
                rows={10}
                value={body}
                onChange={(e) => setBody(e.target.value)}
              />
            </label>
            <div className="row">
              <button className="primary" onClick={save} disabled={saving}>
                {saving ? "保存中…" : "保存草稿"}
              </button>
              {saved && <span className="muted">已保存</span>}
              {lead.message.catalogRef && (
                <a
                  className="link"
                  href={lead.message.catalogRef}
                  target="_blank"
                  rel="noreferrer"
                >
                  打开产品图册
                </a>
              )}
            </div>
            <p className="muted">草稿仅保存，不会自动发送给客户。</p>
          </>
        ) : (
          <p className="muted">暂无草稿。</p>
        )}
      </section>
    </div>
  );
}
