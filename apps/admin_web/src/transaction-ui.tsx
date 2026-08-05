import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Check, Copy, Download, RefreshCw, Send, XCircle } from "lucide-react";
import { Badge, Button, EmptyState, PageHeader } from "./components";
import { downloadApiFile, idempotencyKey, useShowra, type RawInquiry } from "./api";
import { Link } from "./router";

type QuoteLine = {
  id?: string;
  product?: string;
  product_id?: string;
  product_name: string;
  model_number: string;
  sku?: string;
  quantity: string;
  unit_price: string;
  list_unit_price?: string | null;
  unit_cost?: string | null;
  moq: number;
  lead_time_days: number;
  variant_selection?: Record<string, unknown>;
};
type Approval = {
  status: string;
  reasons: string[];
  risk_snapshot: Record<string, unknown>;
  submitted_by_email?: string;
  decided_by_email?: string;
  comment?: string;
};
export type QuoteVersion = {
  id: string;
  version: number;
  status: string;
  currency: string;
  subtotal: string;
  tax_amount: string;
  shipping_amount: string;
  total_amount: string;
  deposit_percent: string;
  discount_percent: string;
  trade_terms: string;
  payment_terms: string;
  validity_days: number;
  valid_until?: string;
  notes: string;
  snapshot_hash?: string;
  pdf_hash?: string;
  lines: QuoteLine[];
  approval?: Approval | null;
  orchestration_steps?: Array<{
    id: string;
    step: string;
    status: string;
    attempts: number;
    last_error?: string;
    external_id?: string;
  }>;
};
export type QuoteRecord = {
  id: string;
  number: string;
  status: string;
  current_version: number;
  latest_version: QuoteVersion | null;
};
type TimelineEvent = {
  id: string;
  event_type: string;
  title: string;
  status: string;
  entity_type?: string;
  entity_id?: string;
  external_id?: string;
  details?: Record<string, unknown>;
  occurred_at: string;
  actor_email?: string;
};
type TransactionTimeline = {
  inquiry_id: string;
  inquiry_number: string;
  quotes: QuoteRecord[];
  events: TimelineEvent[];
};
type ProviderState = {
  id?: string;
  kind: string;
  provider_key?: string;
  enabled: boolean;
  environment?: string;
  health_status?: string;
  failure_mode?: boolean;
  state_label?: string;
};
type ProviderResponse = { production_ready: boolean; notice: string; providers: ProviderState[] };
type LineDraft = {
  product_id: string;
  product_name: string;
  model_number: string;
  quantity: string;
  unit_price: string;
  list_unit_price: string;
  unit_cost: string;
  moq: string;
  lead_time_days: string;
  variant_selection: Record<string, unknown>;
};

const money = (value: string | number | undefined, currency = "USD") =>
  new Intl.NumberFormat("zh-CN", { style: "currency", currency }).format(Number(value || 0));
const fieldNumber = (value: unknown, fallback = 0) => {
  const raw =
    value && typeof value === "object" && "value" in value
      ? (value as { value: unknown }).value
      : value;
  const parsed = Number(raw);
  return Number.isFinite(parsed) ? parsed : fallback;
};
const riskLabels: Record<string, string> = {
  AMOUNT_THRESHOLD: "金额超过老板审批线",
  DISCOUNT_THRESHOLD: "折扣超过审批线",
  MARGIN_FLOOR: "毛利低于安全线",
};
const riskSnapshotLabels: Record<string, string> = {
  total_amount: "本版总额",
  amount_threshold: "金额审批线",
  discount_percent: "本版折扣",
  discount_threshold_percent: "折扣审批线",
  minimum_margin_percent: "最低单品毛利",
  margin_floor_percent: "毛利安全线",
};
const statusLabels: Record<string, string> = {
  DRAFT: "草稿",
  PENDING_APPROVAL: "待老板审批",
  APPROVED: "已批准",
  REJECTED: "已拒绝",
  SENT: "已发送",
  ACCEPTED: "买家已接受",
  WITHDRAWN: "已撤回",
  EXPIRED: "已过期",
  FAILED: "失败",
  SUCCEEDED: "完成",
};

function initialLines(inquiry: RawInquiry): LineDraft[] {
  return inquiry.items.map((item) => {
    const terms = item.product.commercial_terms || {};
    const listPrice = fieldNumber(terms.price ?? terms.price_min, 0);
    return {
      product_id: item.product.id,
      product_name: String(item.product.name.value || "未命名产品"),
      model_number: String(item.product.model_number.value || ""),
      quantity: String(item.quantity || 1),
      unit_price: String(listPrice),
      list_unit_price: String(listPrice),
      unit_cost: String(fieldNumber(terms.unit_cost ?? terms.cost, 0)),
      moq: String(fieldNumber(terms.moq, 1)),
      lead_time_days: String(fieldNumber(terms.lead_time_days, 0)),
      variant_selection: item.variant_selection || {},
    };
  });
}

function versionLines(version: QuoteVersion): LineDraft[] {
  return version.lines.map((line) => ({
    product_id: String(line.product || line.product_id || ""),
    product_name: line.product_name,
    model_number: line.model_number,
    quantity: String(line.quantity),
    unit_price: String(line.unit_price),
    list_unit_price: String(line.list_unit_price ?? line.unit_price),
    unit_cost: String(line.unit_cost ?? "0"),
    moq: String(line.moq),
    lead_time_days: String(line.lead_time_days),
    variant_selection: line.variant_selection || {},
  }));
}

export function InquiryTransactionWorkspace({
  inquiry,
  canAct,
}: {
  inquiry: RawInquiry;
  canAct: boolean;
}) {
  const ctx = useShowra();
  const owner = ["OWNER", "ADMIN"].includes(ctx.organization?.role || "");
  const [data, setData] = useState<TransactionTimeline | null>(null);
  const [versions, setVersions] = useState<QuoteVersion[]>([]);
  const [selectedVersion, setSelectedVersion] = useState(0);
  const [lines, setLines] = useState<LineDraft[]>(() => initialLines(inquiry));
  const [tax, setTax] = useState("0");
  const [shipping, setShipping] = useState("0");
  const [deposit, setDeposit] = useState("30");
  const [discount, setDiscount] = useState("0");
  const [tradeTerms, setTradeTerms] = useState(inquiry.trade_terms || "FOB Shanghai");
  const [paymentTerms, setPaymentTerms] = useState("30% deposit, balance before shipment");
  const [validityDays, setValidityDays] = useState("14");
  const [notes, setNotes] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [buyerLink, setBuyerLink] = useState("");

  const quote = data?.quotes[0];
  const latest = quote?.latest_version || null;
  const current = versions.find((item) => item.version === selectedVersion) || latest;
  const previous = current
    ? versions.find((item) => item.version === current.version - 1)
    : undefined;
  const subtotal = lines.reduce(
    (sum, line) => sum + Number(line.quantity || 0) * Number(line.unit_price || 0),
    0,
  );
  const total = subtotal + Number(tax || 0) + Number(shipping || 0);
  const minMargin = lines.length
    ? Math.min(
        ...lines.map((line) =>
          Number(line.unit_price) > 0
            ? ((Number(line.unit_price) - Number(line.unit_cost || 0)) / Number(line.unit_price)) *
              100
            : 0,
        ),
      )
    : 0;

  const fillFromVersion = (version: QuoteVersion) => {
    setLines(versionLines(version));
    setTax(String(version.tax_amount));
    setShipping(String(version.shipping_amount));
    setDeposit(String(version.deposit_percent));
    setDiscount(String(version.discount_percent));
    setTradeTerms(version.trade_terms);
    setPaymentTerms(version.payment_terms);
    setValidityDays(String(version.validity_days));
    setNotes(version.notes || "");
  };
  const load = async () => {
    setError("");
    try {
      const loaded = await ctx.api<TransactionTimeline>(
        `/inquiries/${inquiry.id}/transaction-timeline`,
      );
      setData(loaded);
      const active = loaded.quotes[0];
      if (active) {
        const history = await ctx.api<QuoteVersion[]>(`/quotes/${active.id}/versions`);
        setVersions(history);
        const latestVersion = history.reduce(
          (best, item) => (item.version > best.version ? item : best),
          history[0],
        );
        if (latestVersion) {
          setSelectedVersion(latestVersion.version);
          fillFromVersion(latestVersion);
        }
      } else {
        setVersions([]);
        setLines(initialLines(inquiry));
      }
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "交易信息加载失败");
    }
  };
  useEffect(() => {
    void load();
  }, [inquiry.id, ctx.organization?.id]);

  const payload = () => ({
    currency: "USD",
    tax_amount: tax || "0",
    shipping_amount: shipping || "0",
    deposit_percent: deposit || "30",
    discount_percent: discount || "0",
    trade_terms: tradeTerms,
    payment_terms: paymentTerms,
    validity_days: Number(validityDays || 14),
    notes,
    lines: lines.map((line) => ({
      product_id: line.product_id,
      quantity: line.quantity,
      unit_price: line.unit_price,
      list_unit_price: line.list_unit_price || null,
      unit_cost: line.unit_cost || null,
      moq: Number(line.moq || 1),
      lead_time_days: Number(line.lead_time_days || 0),
      variant_selection: line.variant_selection,
    })),
  });
  const act = async (name: string, fn: () => Promise<unknown>, success: string) => {
    setBusy(name);
    setError("");
    setMessage("");
    try {
      await fn();
      setMessage(success);
      await load();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : "操作失败");
    } finally {
      setBusy("");
    }
  };
  const save = () =>
    act(
      "save",
      async () => {
        if (!quote)
          await ctx.api(`/inquiries/${inquiry.id}/quotes`, {
            method: "POST",
            idempotencyKey: idempotencyKey("quote"),
            body: JSON.stringify(payload()),
          });
        else if (latest?.status === "DRAFT")
          await ctx.api(`/quotes/${quote.id}/versions/${latest.version}`, {
            method: "PATCH",
            body: JSON.stringify(payload()),
          });
        else if (
          owner &&
          ["WITHDRAWN", "APPROVED", "REJECTED", "EXPIRED"].includes(latest?.status || "")
        )
          await ctx.api(`/quotes/${quote.id}/revise`, {
            method: "POST",
            idempotencyKey: idempotencyKey("quote-revise"),
            body: JSON.stringify(payload()),
          });
        else throw new Error("当前版本已冻结，只有老板可以从允许的状态发起修订。");
      },
      latest?.status === "DRAFT" ? "报价草稿已保存" : `报价 V${(latest?.version || 0) + 1} 已创建`,
    );
  const simpleAction = (action: string, success: string, body: Record<string, unknown> = {}) => {
    if (!quote) return;
    const impacts: Record<string, string> = {
      approve: "批准后该版本可正式发送给买家。确认批准？",
      reject: "拒绝后当前版本不能发送，销售需修改后重新提交。确认拒绝？",
    };
    if (impacts[action] && !window.confirm(impacts[action])) return;
    void act(
      action,
      () =>
        ctx.api(`/quotes/${quote.id}/${action}`, { method: "POST", body: JSON.stringify(body) }),
      success,
    );
  };
  const sendQuote = () => {
    if (!quote) return;
    if (!window.confirm("发送后报价版本将冻结，并只显示一次买家安全链接。确认发送？")) return;
    void act(
      "send",
      async () => {
        const result = await ctx.api<{
          buyer_token: string | null;
          buyer_path?: string;
          notice?: string;
        }>(`/quotes/${quote.id}/send`, {
          method: "POST",
          idempotencyKey: idempotencyKey("quote-send"),
          body: "{}",
        });
        if (!result.buyer_token)
          throw new Error(result.notice || "报价已发送，安全链接不会再次显示。");
        setBuyerLink(`${SHOWROOM_BASE}/quote/${encodeURIComponent(result.buyer_token)}?lang=zh-CN`);
      },
      "报价已发送；请现在复制安全链接，它关闭后不会再次显示",
    );
  };
  const updateLine = (index: number, key: keyof LineDraft, value: string) =>
    setLines((items) =>
      items.map((item, itemIndex) => (itemIndex === index ? { ...item, [key]: value } : item)),
    );
  const editable =
    canAct &&
    (!latest ||
      latest.status === "DRAFT" ||
      (owner && ["WITHDRAWN", "REJECTED", "APPROVED", "EXPIRED"].includes(latest.status)));
  const accepted = data?.events.find(
    (event) =>
      event.status === "ACCEPTED" ||
      (event.event_type === "BUYER_DECISION" && event.status === "ACCEPTED"),
  );

  return (
    <section className="panel transaction-workspace">
      <div className="transaction-head">
        <div>
          <p className="eyebrow">从报价到履约</p>
          <h2>交易工作台</h2>
          <p>金额统一使用 USD；系统会保留每一版报价快照和老板审批记录。</p>
        </div>
        <Button variant="secondary" disabled={busy === "refresh"} onClick={() => void load()}>
          <RefreshCw />
          刷新
        </Button>
      </div>
      {accepted && (
        <p className="transaction-success">
          <Check /> 买家已接受当前报价，后续请以履约步骤为准。
        </p>
      )}
      {inquiry.accepted_quote && (
        <div className="accepted-quote-proof">
          <span>
            <small>权威成交报价</small>
            <strong>
              {inquiry.accepted_quote.number} · V{inquiry.accepted_quote.version}
            </strong>
          </span>
          <span>
            <small>买家接受金额</small>
            <strong>
              {money(inquiry.accepted_quote.total_amount, inquiry.accepted_quote.currency)}
            </strong>
          </span>
          <span>
            <small>接受时间</small>
            <strong>{new Date(inquiry.accepted_quote.accepted_at).toLocaleString("zh-CN")}</strong>
          </span>
          <code>{inquiry.accepted_quote.snapshot_hash}</code>
        </div>
      )}
      {error && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      {message && (
        <p className="insight" role="status">
          {message}
        </p>
      )}
      {buyerLink && (
        <div className="buyer-link-once">
          <strong>安全买家链接（仅本次显示）</strong>
          <code>{buyerLink}</code>
          <Button onClick={() => void navigator.clipboard.writeText(buyerLink)}>
            <Copy />
            复制链接
          </Button>
          <small>刷新或离开后无法再次查看明文令牌。</small>
        </div>
      )}
      {latest?.status === "SENT" && (
        <p className="muted">
          已发送报价已冻结，旧链接仍有效。销售不能直接创建
          V2；需要老板先撤回使旧链接作废，再发起修订。
        </p>
      )}
      {latest?.status === "ACCEPTED" && (
        <p className="transaction-success">
          <Check /> 买家已经接受，报价永久锁定，不能撤回或修订。
        </p>
      )}
      <div className="transaction-summary">
        <span>
          <small>报价单</small>
          <strong>{quote?.number || "尚未创建"}</strong>
        </span>
        <span>
          <small>当前状态</small>
          <strong>{statusLabels[latest?.status || "DRAFT"] || latest?.status || "待起草"}</strong>
        </span>
        <span>
          <small>总额</small>
          <strong>{money(latest?.total_amount || total)}</strong>
        </span>
        <span>
          <small>定金</small>
          <strong>{latest?.deposit_percent || deposit}%</strong>
        </span>
      </div>
      {versions.length > 0 && (
        <div className="version-tabs">
          {[...versions]
            .sort((a, b) => a.version - b.version)
            .map((version) => (
              <button
                className={current?.version === version.version ? "active" : ""}
                key={version.id}
                onClick={() => {
                  setSelectedVersion(version.version);
                  fillFromVersion(version);
                }}
              >
                V{version.version} · {statusLabels[version.status] || version.status}
              </button>
            ))}
        </div>
      )}
      <div className="quote-lines">
        {lines.map((line, index) => (
          <div className="quote-line-editor" key={`${line.product_id}-${index}`}>
            <strong>
              {line.product_name}
              <small>{line.model_number || "型号待确认"}</small>
            </strong>
            <label>
              数量
              <input
                type="number"
                min="0.001"
                value={line.quantity}
                disabled={!editable}
                onChange={(event) => updateLine(index, "quantity", event.target.value)}
              />
            </label>
            <label>
              报价/件 USD
              <input
                type="number"
                min="0"
                step="0.01"
                value={line.unit_price}
                disabled={!editable}
                onChange={(event) => updateLine(index, "unit_price", event.target.value)}
              />
            </label>
            <label>
              目录价
              <input
                type="number"
                min="0"
                step="0.01"
                value={line.list_unit_price}
                disabled={!editable}
                onChange={(event) => updateLine(index, "list_unit_price", event.target.value)}
              />
            </label>
            <label>
              成本（内部）
              <input
                type="number"
                min="0"
                step="0.01"
                value={line.unit_cost}
                disabled={!editable}
                onChange={(event) => updateLine(index, "unit_cost", event.target.value)}
              />
            </label>
            <label>
              MOQ
              <input
                type="number"
                min="1"
                value={line.moq}
                disabled={!editable}
                onChange={(event) => updateLine(index, "moq", event.target.value)}
              />
            </label>
            <label>
              交期（天）
              <input
                type="number"
                min="0"
                value={line.lead_time_days}
                disabled={!editable}
                onChange={(event) => updateLine(index, "lead_time_days", event.target.value)}
              />
            </label>
          </div>
        ))}
      </div>
      <div className="quote-terms-grid">
        <label>
          税费 USD
          <input
            type="number"
            min="0"
            step="0.01"
            value={tax}
            disabled={!editable}
            onChange={(e) => setTax(e.target.value)}
          />
        </label>
        <label>
          运费 USD
          <input
            type="number"
            min="0"
            step="0.01"
            value={shipping}
            disabled={!editable}
            onChange={(e) => setShipping(e.target.value)}
          />
        </label>
        <label>
          定金比例 %
          <input
            type="number"
            min="0"
            max="100"
            value={deposit}
            disabled={!editable}
            onChange={(e) => setDeposit(e.target.value)}
          />
        </label>
        <label>
          折扣比例 %
          <input
            type="number"
            min="0"
            max="100"
            value={discount}
            disabled={!editable}
            onChange={(e) => setDiscount(e.target.value)}
          />
        </label>
        <label>
          有效期（天）
          <input
            type="number"
            min="1"
            max="365"
            value={validityDays}
            disabled={!editable}
            onChange={(e) => setValidityDays(e.target.value)}
          />
        </label>
        <label>
          贸易条款
          <input
            value={tradeTerms}
            disabled={!editable}
            onChange={(e) => setTradeTerms(e.target.value)}
          />
        </label>
        <label className="wide">
          付款条款
          <input
            value={paymentTerms}
            disabled={!editable}
            onChange={(e) => setPaymentTerms(e.target.value)}
          />
        </label>
        <label className="wide">
          报价说明
          <textarea value={notes} disabled={!editable} onChange={(e) => setNotes(e.target.value)} />
        </label>
      </div>
      <div className="risk-strip">
        <span className={Number(discount) >= 10 ? "risk" : ""}>折扣 {discount || 0}%</span>
        <span className={minMargin < 20 ? "risk" : ""}>最低毛利 {minMargin.toFixed(1)}%</span>
        <span>小计 {money(subtotal)}</span>
        <strong>含税运总额 {money(total)}</strong>
      </div>
      {current?.approval && (
        <div className="approval-box">
          <strong>审批：{statusLabels[current.approval.status] || current.approval.status}</strong>
          {current.approval.reasons?.map((reason) => (
            <Badge tone="warning" key={reason}>
              {riskLabels[reason] || reason}
            </Badge>
          ))}
          {current.approval.comment && <p>老板意见：{current.approval.comment}</p>}
        </div>
      )}
      {previous && current && (
        <details>
          <summary>
            查看 V{previous.version} → V{current.version} 差异
          </summary>
          <ul>
            {current.lines.map((line, index) => (
              <li key={line.id || index}>
                {line.product_name}：单价{" "}
                {money(previous.lines[index]?.unit_price, current.currency)} →{" "}
                {money(line.unit_price, current.currency)}
              </li>
            ))}
            <li>
              总额：{money(previous.total_amount, current.currency)} →{" "}
              {money(current.total_amount, current.currency)}
            </li>
          </ul>
        </details>
      )}
      {current?.snapshot_hash && (
        <details>
          <summary>不可篡改快照凭证</summary>
          <code>{current.snapshot_hash}</code>
          {current.pdf_hash && (
            <>
              <br />
              <code>PDF {current.pdf_hash}</code>
            </>
          )}
        </details>
      )}
      <div className="transaction-actions">
        {editable && (
          <Button disabled={Boolean(busy)} onClick={() => void save()}>
            {busy === "save"
              ? "保存中…"
              : latest && latest.status !== "DRAFT"
                ? "老板发起修订版本"
                : "保存草稿"}
          </Button>
        )}
        {latest?.status === "DRAFT" && (
          <Button
            variant="secondary"
            disabled={Boolean(busy)}
            onClick={() => simpleAction("submit-approval", "报价已提交审批")}
          >
            提交审批
          </Button>
        )}
        {owner && latest?.approval?.status === "PENDING" && (
          <>
            <input
              className="approval-comment"
              value={comment}
              onChange={(e) => setComment(e.target.value)}
              placeholder="老板审批意见"
            />
            <Button
              disabled={Boolean(busy)}
              onClick={() => simpleAction("approve", "报价已批准", { comment })}
            >
              <Check />
              批准
            </Button>
            <Button
              variant="secondary"
              disabled={Boolean(busy) || !comment.trim()}
              onClick={() => simpleAction("reject", "报价已拒绝", { comment })}
            >
              <XCircle />
              拒绝
            </Button>
          </>
        )}
        {owner && latest?.status === "APPROVED" && (
          <Button disabled={Boolean(busy)} onClick={sendQuote}>
            <Send />
            发送给买家
          </Button>
        )}
        {owner && latest?.status === "SENT" && (
          <Button
            variant="danger"
            disabled={Boolean(busy)}
            onClick={() =>
              window.confirm(
                "撤回会立即作废买家旧链接，买家将无法再查看或接受该版本。确认撤回？",
              ) &&
              void act(
                "withdraw",
                async () => {
                  setBuyerLink("");
                  await ctx.api(`/quotes/${quote!.id}/withdraw`, {
                    method: "POST",
                    idempotencyKey: idempotencyKey("quote-withdraw"),
                    body: "{}",
                  });
                },
                "报价已撤回，旧买家链接已作废；现在可以修改并发起 V2",
              )
            }
          >
            撤回并作废旧链接
          </Button>
        )}
        {quote && current && current.status !== "DRAFT" && (
          <Button
            variant="secondary"
            onClick={() =>
              void downloadApiFile(
                `/quotes/${quote.id}/versions/${current.version}/pdf`,
                `${quote.number}-V${current.version}.pdf`,
              )
            }
          >
            <Download />
            下载 PDF
          </Button>
        )}
      </div>
      {data?.events.length ? (
        <div className="transaction-timeline">
          <h3>统一交易时间线</h3>
          {data.events.map((event) => {
            const classification = String(
              event.details?.classification || event.status || "RECORDED",
            );
            const visualState = /FAILED|REJECTED/.test(classification)
              ? "failed"
              : /IGNORED/.test(classification)
                ? "ignored"
                : /RECOVER|SUCCEEDED|ACCEPTED|DELIVERED|APPLIED/.test(
                      `${event.event_type} ${classification}`,
                    )
                  ? "recovered"
                  : "";
            return (
              <div key={event.id} className={visualState}>
                <i />
                <span>
                  <strong>{event.title}</strong>
                  <Badge
                    tone={
                      visualState === "failed"
                        ? "danger"
                        : visualState === "recovered"
                          ? "success"
                          : "neutral"
                    }
                  >
                    {classification}
                  </Badge>
                  <small>
                    {event.status ? `${event.status} · ` : ""}
                    {new Date(event.occurred_at).toLocaleString("zh-CN")}
                    {event.external_id ? ` · 外部 ID ${event.external_id}` : ""}
                    {event.actor_email ? ` · 操作人 ${event.actor_email}` : " · 系统/买家事件"}
                  </small>
                  {event.details && Object.keys(event.details).length > 0 && (
                    <details>
                      <summary>事件详情与版本证据</summary>
                      <pre>{JSON.stringify(event.details, null, 2)}</pre>
                    </details>
                  )}
                </span>
              </div>
            );
          })}
        </div>
      ) : (
        <p className="muted">保存第一版报价后，这里会出现审批、发送、买家决定和履约记录。</p>
      )}
      {latest && quote && (
        <TransactionFulfillment version={latest} quote={quote} timeline={data} onReload={load} />
      )}
    </section>
  );
}

function TransactionFulfillment({
  version,
  quote,
  timeline,
  onReload,
}: {
  version: QuoteVersion;
  quote: QuoteRecord;
  timeline: TransactionTimeline | null;
  onReload: () => Promise<void>;
}) {
  const ctx = useShowra();
  const [provider, setProvider] = useState("esign");
  const [externalId, setExternalId] = useState("");
  const [status, setStatus] = useState("SIGNED");
  const [eventId, setEventId] = useState(() => `sandbox-ui-${Date.now()}`);
  const [receipts, setReceipts] = useState<
    Array<{
      id: string;
      provider: string;
      event_id: string;
      status: string;
      signature_verified: boolean;
      rejection_reason?: string;
      error?: string;
    }>
  >([]);
  const [mappings, setMappings] = useState<
    Array<{ id: string; entity_type: string; external_id: string; sync_status: string }>
  >([]);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [shipmentNote, setShipmentNote] = useState("");
  const relevantEvents = timeline?.events.filter((event) => event.external_id) || [];
  const loadEvidence = async () => {
    const [loadedReceipts, loadedMappings] = await Promise.all([
      ctx.api<typeof receipts>("/transactions/webhook-receipts"),
      ctx.api<typeof mappings>("/crm/mappings"),
    ]);
    setReceipts(loadedReceipts);
    setMappings(loadedMappings);
  };
  useEffect(() => {
    if (version.status === "ACCEPTED") void loadEvidence().catch(() => undefined);
  }, [version.id]);
  const defaultStatus: Record<string, string> = {
    esign: "SIGNED",
    payment: "SUCCEEDED",
    carrier: "IN_TRANSIT",
    crm: "SYNCED",
  };
  const chooseProvider = (value: string) => {
    setProvider(value);
    setStatus(defaultStatus[value]);
    const entityNames: Record<string, string> = {
      esign: "ContractEnvelope",
      payment: "PaymentAttempt",
      carrier: "Shipment",
    };
    setExternalId(
      relevantEvents.find((event) => event.entity_type === entityNames[value])?.external_id ||
        (value === "crm" ? mappings[0]?.external_id : "") ||
        "",
    );
  };
  const run = async (label: string, request: () => Promise<unknown>) => {
    setError("");
    setMessage("");
    try {
      const result = await request();
      setMessage(`${label}完成：${JSON.stringify(result)}`);
      await onReload();
      await loadEvidence();
    } catch (runError) {
      setError(runError instanceof Error ? runError.message : `${label}失败`);
      await loadEvidence().catch(() => undefined);
    }
  };
  const sendEvent = (occurredAt?: string) =>
    run("Sandbox 事件", () =>
      ctx.api("/transactions/sandbox/events", {
        method: "POST",
        body: JSON.stringify({
          provider,
          event_id: eventId,
          occurred_at: occurredAt,
          payload: { external_id: externalId, status },
        }),
      }),
    );
  const badSignature = () => {
    const raw = JSON.stringify({
      organization_id: ctx.organization?.id,
      external_id: externalId || "invalid",
      status,
      occurred_at: new Date().toISOString(),
    });
    return run("坏签名验证", () =>
      ctx.api(`/public/transactions/webhooks/${provider}`, {
        method: "POST",
        headers: {
          "X-Showra-Timestamp": String(Math.floor(Date.now() / 1000)),
          "X-Showra-Event-ID": `bad-signature-${Date.now()}`,
          "X-Showra-Signature": "sha256=invalid",
        },
        body: raw,
      }),
    );
  };
  const contract = relevantEvents.find((event) => event.entity_type === "ContractEnvelope");
  const payment = relevantEvents.find((event) => event.entity_type === "PaymentAttempt");
  const shipment = relevantEvents.find((event) => event.entity_type === "Shipment");
  const shipmentEvents = relevantEvents.filter((event) => event.entity_type === "Shipment");
  const shipmentStatus = shipmentEvents[shipmentEvents.length - 1]?.status || "CREATED";
  const nextShipmentStatus: Record<string, string | undefined> = {
    CREATED: "PICKED_UP",
    PICKED_UP: "IN_TRANSIT",
    IN_TRANSIT: "DELIVERED",
  };
  if (!["ACCEPTED", "SENT"].includes(version.status) && !version.orchestration_steps?.length)
    return null;
  return (
    <div className="fulfillment-panel">
      <div>
        <p className="eyebrow">Sandbox 履约</p>
        <h3>合同、30% 定金、订单、物流与 CRM</h3>
        <p className="sandbox-notice">
          <AlertTriangle /> 本区只验证本地 Sandbox 流程，不会真实签约、扣款、下单或发货。
        </p>
      </div>
      <div className="fulfillment-steps">
        {version.orchestration_steps?.map((step) => (
          <div className={step.status.toLowerCase()} key={step.id}>
            <strong>{step.step}</strong>
            <Badge
              tone={
                step.status === "SUCCEEDED"
                  ? "success"
                  : step.status === "FAILED"
                    ? "danger"
                    : "neutral"
              }
            >
              {statusLabels[step.status] || step.status}
            </Badge>
            <small>
              尝试 {step.attempts} 次{step.external_id ? ` · ${step.external_id}` : ""}
            </small>
            {step.last_error && <p>{step.last_error}</p>}
            {step.status === "FAILED" && (
              <Button
                variant="secondary"
                onClick={() =>
                  void run("重试失败步骤", () =>
                    ctx.api(`/transactions/steps/${step.id}/retry`, { method: "POST", body: "{}" }),
                  )
                }
              >
                <RefreshCw />
                仅重试失败步骤
              </Button>
            )}
          </div>
        ))}
      </div>
      <div className="transaction-actions">
        {contract?.entity_id && (
          <Button
            variant="secondary"
            onClick={() =>
              void run("发送合同", () =>
                ctx.api(`/contracts/${contract.entity_id}/send`, { method: "POST", body: "{}" }),
              )
            }
          >
            发送 Sandbox 合同
          </Button>
        )}
        {payment?.entity_id && (
          <Button
            variant="secondary"
            onClick={() =>
              void run("打开支付页", () =>
                ctx.api(`/payments/${payment.entity_id}/checkout`, { method: "POST", body: "{}" }),
              )
            }
          >
            查看 30% Sandbox 支付
          </Button>
        )}
        <Button
          variant="secondary"
          onClick={() =>
            void run("CRM 同步", () =>
              ctx.api("/crm/sync", {
                method: "POST",
                body: JSON.stringify({ quote_id: quote.id, stage: version.status }),
              }),
            )
          }
        >
          同步 CRM
        </Button>
        {shipment?.entity_id && (
          <Button
            variant="secondary"
            onClick={() => void run("读取物流", () => ctx.api(`/shipments/${shipment.entity_id}`))}
          >
            刷新物流详情
          </Button>
        )}
      </div>
      <details open>
        <summary>模拟经过验签入口的事件</summary>
        <div className="sandbox-event-form">
          <label>
            平台
            <select value={provider} onChange={(e) => chooseProvider(e.target.value)}>
              <option value="esign">电子签</option>
              <option value="payment">支付</option>
              <option value="carrier">物流</option>
              <option value="crm">CRM</option>
            </select>
          </label>
          <label>
            外部 ID
            <input
              value={externalId}
              onChange={(e) => setExternalId(e.target.value)}
              placeholder="从上方时间线复制"
            />
          </label>
          <label>
            状态
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              {(provider === "esign"
                ? ["SIGNED", "DECLINED", "EXPIRED"]
                : provider === "payment"
                  ? ["FAILED", "SUCCEEDED", "REFUNDED"]
                  : provider === "carrier"
                    ? ["PICKED_UP", "IN_TRANSIT", "DELIVERED"]
                    : ["SYNCED"]
              ).map((item) => (
                <option key={item}>{item}</option>
              ))}
            </select>
          </label>
          <label>
            事件 ID
            <input value={eventId} onChange={(e) => setEventId(e.target.value)} />
          </label>
          <div className="transaction-actions">
            <Button disabled={!externalId} onClick={() => void sendEvent()}>
              发送事件
            </Button>
            <Button variant="secondary" disabled={!externalId} onClick={() => void sendEvent()}>
              重复同一事件
            </Button>
            <Button
              variant="secondary"
              disabled={!externalId}
              onClick={() => void sendEvent(new Date(Date.now() - 240000).toISOString())}
            >
              发送乱序事件
            </Button>
            <Button variant="secondary" onClick={() => void badSignature()}>
              发送坏签名
            </Button>
          </div>
        </div>
      </details>
      {message && (
        <p className="insight" role="status">
          {message}
        </p>
      )}
      {error && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      {(mappings.length > 0 || receipts.length > 0) && (
        <details>
          <summary>外部 ID 与验签证据</summary>
          {mappings.slice(0, 8).map((mapping) => (
            <p key={mapping.id}>
              CRM {mapping.entity_type} · {mapping.external_id} · {mapping.sync_status}
            </p>
          ))}
          {receipts.slice(0, 10).map((receipt) => (
            <p key={receipt.id}>
              {receipt.provider} · {receipt.event_id} · {receipt.status} ·{" "}
              {receipt.signature_verified
                ? "签名通过"
                : `签名拒绝 ${receipt.rejection_reason || receipt.error || ""}`}
            </p>
          ))}
        </details>
      )}
      {shipment?.entity_id && nextShipmentStatus[shipmentStatus] && (
        <div className="manual-shipment">
          <label>
            人工物流备注
            <input
              value={shipmentNote}
              onChange={(event) => setShipmentNote(event.target.value)}
              placeholder="例如承运商电话确认已揽收"
            />
          </label>
          <Button
            variant="secondary"
            onClick={() =>
              window.confirm(
                `物流将从 ${shipmentStatus} 推进到 ${nextShipmentStatus[shipmentStatus]}，不能倒退。确认补录？`,
              ) &&
              void run("人工物流推进", () =>
                ctx.api(`/shipments/${shipment.entity_id}/manual`, {
                  method: "POST",
                  body: JSON.stringify({
                    status: nextShipmentStatus[shipmentStatus],
                    note: shipmentNote,
                  }),
                }),
              )
            }
          >
            推进到 {nextShipmentStatus[shipmentStatus]}
          </Button>
        </div>
      )}
    </div>
  );
}

export function TransactionProviderPanel() {
  const ctx = useShowra();
  const [data, setData] = useState<ProviderResponse | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const kinds = ["ESIGN", "PAYMENT", "ORDER", "CARRIER", "CRM"];
  const labels: Record<string, string> = {
    ESIGN: "电子签",
    PAYMENT: "支付",
    ORDER: "ERP/WMS 订单",
    CARRIER: "物流",
    CRM: "CRM",
  };
  const load = async () => {
    try {
      setData(await ctx.api<ProviderResponse>("/transaction-providers"));
      setError("");
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "交易连接加载失败");
    }
  };
  useEffect(() => {
    void load();
  }, [ctx.organization?.id]);
  const action = async (
    kind: string,
    name: "configure" | "enable" | "disable" | "test" | "outage" | "recover",
  ) => {
    if (
      (name === "disable" || name === "outage") &&
      !window.confirm(
        name === "disable"
          ? "停用后新的交易步骤不会调用此服务。已完成记录会保留。确认停用？"
          : "模拟停机会让后续步骤真实进入失败/可重试状态。确认继续？",
      )
    )
      return;
    setBusy(`${kind}-${name}`);
    setError("");
    try {
      if (name === "configure")
        await ctx.api("/transaction-providers", {
          method: "POST",
          body: JSON.stringify({ kind, enabled: false }),
        });
      else
        await ctx.api(`/transaction-providers/${kind.toLowerCase()}/${name}`, {
          method: "POST",
          body: "{}",
        });
      await load();
    } catch (actionError) {
      setError(actionError instanceof Error ? actionError.message : "操作失败");
    } finally {
      setBusy("");
    }
  };
  return (
    <section className="panel transaction-providers">
      <div className="transaction-head">
        <div>
          <p className="eyebrow">交易连接</p>
          <h2>合同、支付、订单、物流与 CRM Sandbox</h2>
          <p>{data?.notice || "正在读取 Sandbox 状态…"}</p>
        </div>
        <Badge tone="warning">非生产环境</Badge>
      </div>
      {error && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      <div className="provider-grid">
        {kinds.map((kind) => {
          const item = data?.providers.find((provider) => provider.kind === kind);
          const unconfigured = !item || item.health_status === "NOT_CONFIGURED";
          return (
            <article key={kind}>
              <div>
                <strong>{labels[kind]}</strong>
                <small>{item?.provider_key || "尚未配置"}</small>
              </div>
              <Badge
                tone={
                  item?.health_status === "HEALTHY"
                    ? "success"
                    : item?.health_status === "DOWN"
                      ? "danger"
                      : "neutral"
                }
              >
                {item?.health_status || "未配置"}
              </Badge>
              <p>
                {item?.enabled ? "Sandbox 已启用" : "未启用"}
                {item?.failure_mode ? " · 模拟停机中" : ""}
              </p>
              <div className="transaction-actions">
                {unconfigured ? (
                  <Button disabled={Boolean(busy)} onClick={() => void action(kind, "configure")}>
                    建立 Sandbox
                  </Button>
                ) : (
                  <>
                    <Button
                      variant="secondary"
                      disabled={Boolean(busy)}
                      onClick={() => void action(kind, "test")}
                    >
                      健康检查
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={Boolean(busy)}
                      onClick={() => void action(kind, item.enabled ? "disable" : "enable")}
                    >
                      {item.enabled ? "停用" : "启用"}
                    </Button>
                    {item.failure_mode ? (
                      <Button onClick={() => void action(kind, "recover")}>恢复服务</Button>
                    ) : (
                      <Button variant="secondary" onClick={() => void action(kind, "outage")}>
                        模拟停机
                      </Button>
                    )}
                  </>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

export function ApprovalsPage() {
  const ctx = useShowra();
  type InboxItem = {
    id: string;
    status: string;
    reasons: string[];
    risk_snapshot: Record<string, unknown>;
    submitted_at: string;
    submitted_by_email: string;
    quote: {
      id: string;
      number: string;
      status: string;
      version: number;
      total_amount: string;
      currency: string;
    };
    inquiry: { id: string; number: string; buyer_company: string };
    versions?: QuoteVersion[];
  };
  const [items, setItems] = useState<InboxItem[]>([]);
  const [comments, setComments] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const load = async () => {
    setLoading(true);
    setError("");
    try {
      const inbox = await ctx.api<{ results: InboxItem[] }>("/approvals?status=PENDING");
      const enriched = await Promise.all(
        inbox.results.map(async (item) => ({
          ...item,
          versions: await ctx.api<QuoteVersion[]>(`/quotes/${item.quote.id}/versions`),
        })),
      );
      setItems(enriched);
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : "审批箱加载失败");
    }
    setLoading(false);
  };
  useEffect(() => {
    void load();
  }, [ctx.organization?.id]);
  const decide = async (item: InboxItem, decision: "approve" | "reject") => {
    const comment = comments[item.quote.id] || "";
    if (decision === "reject" && !comment.trim()) return;
    const impact =
      decision === "approve"
        ? "批准后报价可被发送给买家，并冻结为正式版本。确认批准？"
        : "拒绝后销售必须修改并重新提交，当前版本不能发送。确认拒绝？";
    if (!window.confirm(impact)) return;
    try {
      await ctx.api(`/quotes/${item.quote.id}/${decision}`, {
        method: "POST",
        body: JSON.stringify({ comment }),
      });
      await load();
    } catch (decisionError) {
      setError(decisionError instanceof Error ? decisionError.message : "审批操作失败");
    }
  };
  return (
    <>
      <PageHeader
        eyebrow="老板审批"
        title="报价审批箱"
        description="只显示超过金额、折扣或毛利安全线，等待你决定的报价。"
        actions={
          <Button variant="secondary" onClick={() => void load()}>
            <RefreshCw />
            刷新
          </Button>
        }
      />
      {error && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      {loading ? (
        <p className="muted" role="status">
          正在核对待审批报价…
        </p>
      ) : !items.length ? (
        <EmptyState title="没有待审批报价" description="需要老板决定的报价会集中出现在这里。" />
      ) : (
        <div className="approval-inbox">
          {items.map((item) => {
            const version = item.versions?.find((row) => row.version === item.quote.version);
            const previous = item.versions?.find((row) => row.version === item.quote.version - 1);
            return (
              <section className="panel" key={item.id}>
                <div className="transaction-head">
                  <div>
                    <p className="eyebrow">
                      {item.inquiry.number} · {item.quote.number} · V{item.quote.version}
                    </p>
                    <h2>{item.inquiry.buyer_company || "未填写公司"}</h2>
                  </div>
                  <strong>{money(item.quote.total_amount, item.quote.currency)}</strong>
                </div>
                <div className="approval-box">
                  {item.reasons.map((reason) => (
                    <Badge tone="warning" key={reason}>
                      {riskLabels[reason] || reason}
                    </Badge>
                  ))}
                  <dl className="risk-snapshot">
                    {Object.entries(item.risk_snapshot).map(([key, value]) => (
                      <div key={key}>
                        <dt>{riskSnapshotLabels[key] || key}</dt>
                        <dd>
                          {value == null
                            ? "未提供"
                            : key === "total_amount" || key === "amount_threshold"
                              ? money(String(value), item.quote.currency)
                              : `${String(value)}%`}
                        </dd>
                      </div>
                    ))}
                  </dl>
                </div>
                {previous && version && (
                  <details>
                    <summary>
                      查看 V{previous.version} → V{version.version} 差异
                    </summary>
                    <p>
                      总额 {money(previous.total_amount, version.currency)} →{" "}
                      {money(version.total_amount, version.currency)}；折扣{" "}
                      {previous.discount_percent}% → {version.discount_percent}%
                    </p>
                  </details>
                )}
                <label>
                  审批意见{<small>拒绝时必填，批准时也建议说明依据。</small>}
                  <textarea
                    value={comments[item.quote.id] || ""}
                    onChange={(e) =>
                      setComments((all) => ({ ...all, [item.quote.id]: e.target.value }))
                    }
                  />
                </label>
                <div className="transaction-actions">
                  <Button onClick={() => void decide(item, "approve")}>
                    <Check />
                    批准
                  </Button>
                  <Button
                    variant="secondary"
                    disabled={!comments[item.quote.id]?.trim()}
                    onClick={() => void decide(item, "reject")}
                  >
                    <XCircle />
                    拒绝
                  </Button>
                </div>
              </section>
            );
          })}
        </div>
      )}
    </>
  );
}

type FulfillmentOrder = {
  order: {
    id: string;
    external_id: string;
    status: string;
    created_at: string;
    shipments: Array<{ id: string; tracking_number: string; status: string }>;
  };
  quote: { number: string; version: number; total_amount: string; currency: string };
  inquiry: { id: string; number: string; buyer_company: string };
  payments: Array<{ id: string; status: string; amount: string; currency: string }>;
  steps: Array<{ id: string; step: string; status: string; last_error?: string }>;
};
export function OrdersPage({ orderId }: { orderId?: string }) {
  const ctx = useShowra();
  const [items, setItems] = useState<FulfillmentOrder[]>([]);
  const [detail, setDetail] = useState<FulfillmentOrder | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    setLoading(true);
    setError("");
    void ctx
      .api<{ results: FulfillmentOrder[] }>("/orders")
      .then((data) => setItems(data.results))
      .catch((e) => setError(e instanceof Error ? e.message : "订单加载失败"))
      .finally(() => setLoading(false));
  }, [ctx.organization?.id]);
  useEffect(() => {
    if (!orderId) {
      setDetail(null);
      return;
    }
    void ctx
      .api<FulfillmentOrder>(`/orders/${orderId}`)
      .then(setDetail)
      .catch((e) => setError(e instanceof Error ? e.message : "订单详情加载失败"));
  }, [orderId, ctx.organization?.id]);
  const shown = detail ? [detail] : items;
  return (
    <>
      <PageHeader
        eyebrow="成交履约"
        title={detail ? `订单 ${detail.order.external_id}` : "订单与履约"}
        description="只展示由买家接受报价后真实编排创建的订单、定金和物流状态。"
      />
      {error && (
        <p className="form-error" role="alert">
          <AlertTriangle /> {error}
        </p>
      )}
      {loading ? (
        <p role="status">正在加载订单…</p>
      ) : !shown.length ? (
        <EmptyState
          title="还没有履约订单"
          description="买家接受报价并完成前置步骤后，订单会出现在这里。"
        />
      ) : (
        <div className="approval-inbox">
          {shown.map((item) => (
            <section className="panel" key={item.order.id}>
              <div className="transaction-head">
                <div>
                  <p className="eyebrow">
                    {item.inquiry.number} · {item.quote.number} V{item.quote.version}
                  </p>
                  <h2>{item.inquiry.buyer_company || "未填写公司"}</h2>
                </div>
                <Badge>{item.order.status}</Badge>
              </div>
              <dl>
                <dt>外部订单 ID</dt>
                <dd>{item.order.external_id}</dd>
                <dt>成交金额</dt>
                <dd>{money(item.quote.total_amount, item.quote.currency)}</dd>
                <dt>支付</dt>
                <dd>
                  {item.payments.map((p) => `${p.status} ${p.currency} ${p.amount}`).join("；") ||
                    "尚未创建"}
                </dd>
                <dt>物流</dt>
                <dd>
                  {item.order.shipments
                    .map((s) => `${s.tracking_number} · ${s.status}`)
                    .join("；") || "尚未创建"}
                </dd>
              </dl>
              {!detail && (
                <Link className="button secondary" to={`/orders/${item.order.id}`}>
                  查看订单详情
                </Link>
              )}
              {detail && (
                <div className="fulfillment-steps">
                  {item.steps.map((step) => (
                    <div className={step.status.toLowerCase()} key={step.id}>
                      <strong>{step.step}</strong>
                      <Badge>{step.status}</Badge>
                      {step.last_error && <small>{step.last_error}</small>}
                    </div>
                  ))}
                </div>
              )}
            </section>
          ))}
        </div>
      )}
    </>
  );
}

const SHOWROOM_BASE =
  import.meta.env.VITE_SHOWROOM_BASE_URL ||
  `${window.location.protocol}//${window.location.hostname}:3000`;
