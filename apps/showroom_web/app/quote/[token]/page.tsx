import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { SERVER_API_BASE } from "../../public-api";
import { QuoteClient, type PublicQuote } from "./quote-client";

export const metadata: Metadata = {
  title: "安全报价｜Showra",
  description: "查看供应商发给你的正式报价并作出决定。",
  robots: { index: false, follow: false },
};

export default async function QuotePage({
  params,
  searchParams,
}: {
  params: Promise<{ token: string }>;
  searchParams: Promise<{ lang?: string }>;
}) {
  const { token } = await params;
  const { lang } = await searchParams;
  const response = await fetch(`${SERVER_API_BASE}/public/quotes/${encodeURIComponent(token)}`, {
    cache: "no-store",
    headers: { "X-Forwarded-Proto": "https" },
  });
  if (response.status === 404) notFound();
  if (!response.ok) {
    return <main className="secure-quote"><section className="quote-paper"><h1>报价暂时无法打开</h1><p>请稍后重试，或联系给你发送链接的供应商。</p></section></main>;
  }
  const quote = (await response.json()) as PublicQuote;
  return <QuoteClient token={token} quote={quote} language={lang === "en" ? "en" : "zh-CN"} />;
}
