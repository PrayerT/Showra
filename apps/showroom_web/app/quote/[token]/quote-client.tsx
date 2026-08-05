"use client";

import { useState } from "react";
import { CLIENT_API_BASE } from "../../public-api";

type PublicLine = {
  product_name: string;
  model_number: string;
  sku: string;
  quantity: string;
  unit_price: string;
  moq: number;
  lead_time_days: number;
};
export type PublicQuote = {
  number: string;
  expired: boolean;
  buyer_company: string;
  version: {
    version: number;
    status: string;
    currency: string;
    subtotal: string;
    tax_amount: string;
    shipping_amount: string;
    total_amount: string;
    deposit_percent: string;
    trade_terms: string;
    payment_terms: string;
    valid_until?: string;
    notes: string;
    lines: PublicLine[];
  };
};

export function QuoteClient({
  token,
  quote,
  language,
}: {
  token: string;
  quote: PublicQuote;
  language: "zh-CN" | "en";
}) {
  const en = language === "en";
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(
    quote.version.status === "SENT" ? "" : quote.version.status.toLowerCase(),
  );
  const [error, setError] = useState("");
  const format = (value: string) =>
    new Intl.NumberFormat(en ? "en-US" : "zh-CN", {
      style: "currency",
      currency: quote.version.currency,
    }).format(Number(value));
  const decide = async (decision: "accept" | "reject") => {
    if (
      !window.confirm(
        decision === "accept"
          ? en
            ? "Accepting is final and starts the supplier's contract and deposit workflow. Continue?"
            : "接受后将启动供应商的合同与定金流程，且不能通过此链接撤销。确认接受？"
          : en
            ? "Rejecting is final for this quote version. Continue?"
            : "拒绝后当前报价版本将终止，且不能通过此链接撤销。确认拒绝？",
      )
    )
      return;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        `${CLIENT_API_BASE}/public/quotes/${encodeURIComponent(token)}/${decision}`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": `buyer-quote-${crypto.randomUUID()}`,
          },
          body: JSON.stringify({ note }),
        },
      );
      const body = await response.json().catch(() => ({}));
      if (!response.ok)
        throw new Error(
          body?.message ||
            body?.detail ||
            (response.status === 410
              ? en
                ? "This quote has expired."
                : "这份报价已经过期。"
              : en
                ? "Decision failed."
                : "提交决定失败。"),
        );
      setResult(String(body.state || (decision === "accept" ? "accepted" : "rejected")));
    } catch (decisionError) {
      setError(
        decisionError instanceof Error
          ? decisionError.message
          : en
            ? "Decision failed."
            : "提交决定失败。",
      );
    } finally {
      setBusy(false);
    }
  };
  const locked = Boolean(result) || quote.expired;
  return (
    <main className="secure-quote">
      <section className="quote-paper">
        <header>
          <span className="quote-brand">SHOWRA · {en ? "SECURE QUOTE" : "安全报价"}</span>
          <p>
            {quote.number} · V{quote.version.version}
          </p>
          <h1>{en ? "Commercial quotation" : "正式商业报价"}</h1>
          <p>
            {en ? "Prepared for" : "报价对象"}：{quote.buyer_company || (en ? "Buyer" : "采购方")}
          </p>
        </header>
        {quote.expired && (
          <p className="quote-alert" role="alert">
            {en
              ? "This quote has expired and can no longer be accepted."
              : "这份报价已过期，无法继续接受。"}
          </p>
        )}
        {result && (
          <p className="quote-success" role="status">
            {result === "accepted"
              ? en
                ? "You accepted this quote. The supplier will follow up with the contract and deposit steps."
                : "你已接受这份报价。供应商将继续处理合同与定金步骤。"
              : en
                ? "You rejected this quote. The supplier has received your decision."
                : "你已拒绝这份报价，供应商已经收到结果。"}
          </p>
        )}
        <div className="quote-meta">
          <span>
            <small>{en ? "Currency" : "币种"}</small>
            <strong>{quote.version.currency}</strong>
          </span>
          <span>
            <small>{en ? "Valid until" : "有效期至"}</small>
            <strong>
              {quote.version.valid_until
                ? new Date(quote.version.valid_until).toLocaleDateString(en ? "en-US" : "zh-CN")
                : "—"}
            </strong>
          </span>
          <span>
            <small>{en ? "Deposit" : "定金比例"}</small>
            <strong>{quote.version.deposit_percent}%</strong>
          </span>
          <span>
            <small>{en ? "Trade terms" : "贸易条款"}</small>
            <strong>{quote.version.trade_terms || "—"}</strong>
          </span>
        </div>
        <div className="quote-table-wrap">
          <table className="quote-table">
            <thead>
              <tr>
                <th>{en ? "Product" : "产品"}</th>
                <th>{en ? "Qty" : "数量"}</th>
                <th>{en ? "Unit price" : "单价"}</th>
                <th>{en ? "Amount" : "金额"}</th>
                <th>{en ? "Lead time" : "交期"}</th>
              </tr>
            </thead>
            <tbody>
              {quote.version.lines.map((line, index) => (
                <tr key={`${line.product_name}-${index}`}>
                  <td>
                    <strong>{line.product_name}</strong>
                    <small>{[line.model_number, line.sku].filter(Boolean).join(" · ")}</small>
                  </td>
                  <td>{line.quantity}</td>
                  <td>{format(line.unit_price)}</td>
                  <td>{format(String(Number(line.quantity) * Number(line.unit_price)))}</td>
                  <td>
                    {line.lead_time_days} {en ? "days" : "天"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <dl className="quote-totals">
          <div>
            <dt>{en ? "Subtotal" : "小计"}</dt>
            <dd>{format(quote.version.subtotal)}</dd>
          </div>
          <div>
            <dt>{en ? "Tax" : "税费"}</dt>
            <dd>{format(quote.version.tax_amount)}</dd>
          </div>
          <div>
            <dt>{en ? "Shipping" : "运费"}</dt>
            <dd>{format(quote.version.shipping_amount)}</dd>
          </div>
          <div className="total">
            <dt>{en ? "Total" : "总计"}</dt>
            <dd>{format(quote.version.total_amount)}</dd>
          </div>
        </dl>
        <section className="quote-terms">
          <h2>{en ? "Terms" : "交易条款"}</h2>
          <p>{quote.version.payment_terms}</p>
          {quote.version.notes && <p>{quote.version.notes}</p>}
        </section>
        <div className="quote-actions">
          <a
            className="quote-download"
            href={`${CLIENT_API_BASE}/public/quotes/${encodeURIComponent(token)}/pdf`}
          >
            {en ? "Download PDF" : "下载 PDF"}
          </a>
          <label>
            {en ? "Note to supplier (optional)" : "给供应商的备注（选填）"}
            <textarea
              disabled={locked}
              value={note}
              onChange={(event) => setNote(event.target.value)}
              placeholder={en ? "Add context for your decision" : "可说明接受或拒绝原因"}
            />
          </label>
          {error && (
            <p className="quote-error" role="alert">
              {error}
            </p>
          )}
          <div>
            <button disabled={locked || busy} onClick={() => void decide("accept")}>
              {busy ? "…" : en ? "Accept quote" : "接受报价"}
            </button>
            <button
              className="secondary"
              disabled={locked || busy}
              onClick={() => void decide("reject")}
            >
              {en ? "Reject" : "拒绝"}
            </button>
          </div>
          <small>
            {en
              ? "Your decision is recorded securely and cannot be changed from this link."
              : "你的决定会被安全记录，提交后不能通过此链接更改。"}
          </small>
        </div>
        <footer>
          {en
            ? "This secure link is unique to this quote. Do not forward it."
            : "这是本报价专用安全链接，请勿转发。"}
        </footer>
      </section>
    </main>
  );
}
