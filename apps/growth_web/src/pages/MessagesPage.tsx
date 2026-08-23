import { useEffect, useState } from "react";
import { getMessages, type Message } from "../tanchi-client";
import { channelLabels, formatDate } from "../labels";

const statusLabels: Record<string, string> = {
  draft: "草稿",
  edited: "已编辑",
  sent: "已发送",
  skipped: "已跳过",
};

export default function MessagesPage() {
  const [messages, setMessages] = useState<Message[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => {
    setError(null);
    getMessages()
      .then(setMessages)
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

  if (messages === null) {
    return <div className="page loading">加载中…</div>;
  }

  if (messages.length === 0) {
    return (
      <div className="page">
        <div className="empty">
          <p>还没有草稿。运行引擎后会自动生成外联草稿。</p>
        </div>
      </div>
    );
  }

  return (
    <div className="page">
      <div className="page-head">
        <h1>草稿</h1>
        <span className="muted">{messages.length} 条</span>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>企业</th>
            <th>联系人</th>
            <th>主题</th>
            <th>渠道</th>
            <th>状态</th>
            <th>时间</th>
          </tr>
        </thead>
        <tbody>
          {messages.map((m) => (
            <tr key={m.id}>
              <td>
                <a href={`#/lead/${m.leadId}`} className="strong">
                  {m.company || "—"}
                </a>
              </td>
              <td>{m.prospectName || "—"}</td>
              <td>{m.subject || "—"}</td>
              <td>{channelLabels[m.channel] ?? m.channel}</td>
              <td>{statusLabels[m.status] ?? m.status}</td>
              <td>{formatDate(m.createdAt)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
