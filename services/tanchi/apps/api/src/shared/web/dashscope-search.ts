// 阿里云 DashScope 联网搜索（qwen-plus + enable_search）。
// 只读通用网页索引检索；返回 qwen-plus 的合成答案与结构化来源，供 LLM 工具调用引用真实来源。
const DASHSCOPE_WEB_SEARCH_URL =
  "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation";

export type WebSearchResult = Readonly<{
  title: string;
  url: string;
  snippet: string;
  site_name: string;
}>;

export type WebSearchOutput = Readonly<{
  answer: string;
  results: ReadonlyArray<WebSearchResult>;
}>;

function normalizeResults(raw: unknown): {
  answer: string;
  results: WebSearchResult[];
} {
  const output = (raw as Record<string, unknown>)?.output as
    | Record<string, unknown>
    | undefined;

  const choices = output?.choices;
  let answer = "";
  if (Array.isArray(choices)) {
    const message = (choices[0] as Record<string, unknown>)?.message as
      | Record<string, unknown>
      | undefined;
    if (typeof message?.content === "string") answer = message.content;
  }

  const searchInfo = output?.search_info as Record<string, unknown> | undefined;
  const results = searchInfo?.search_results;
  const items: WebSearchResult[] = [];
  if (Array.isArray(results)) {
    for (const entry of results) {
      if (typeof entry !== "object" || entry === null) continue;
      const item = entry as Record<string, unknown>;
      const url = item.url ?? item.link;
      const title = item.title;
      if (typeof url !== "string" || typeof title !== "string") continue;
      const snippet = item.snippet ?? item.summary ?? item.content;
      items.push({
        title: title.trim(),
        url: url.trim(),
        snippet: typeof snippet === "string" ? snippet : "",
        site_name: typeof item.site_name === "string" ? item.site_name : "",
      });
    }
  }
  return { answer, results: items };
}

export async function dashscopeWebSearch(
  query: string,
  apiKey: string | undefined,
  count = 10
): Promise<WebSearchOutput> {
  if (apiKey === undefined || apiKey === "") {
    return { answer: "", results: [] };
  }
  if (!query || !query.trim() || query.length > 100) {
    return { answer: "", results: [] };
  }

  const body = JSON.stringify({
    model: "qwen-plus",
    input: { messages: [{ role: "user", content: query }] },
    parameters: {
      result_format: "message",
      enable_search: true,
      search_options: {
        forced_search: true,
        enable_source: true,
        search_strategy: "turbo",
      },
    },
  });

  const response = await fetch(DASHSCOPE_WEB_SEARCH_URL, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${apiKey}`,
      "Content-Type": "application/json",
    },
    body,
    signal: AbortSignal.timeout(60_000),
  });
  if (!response.ok) return { answer: "", results: [] };
  const data = (await response.json()) as Record<string, unknown>;
  const normalized = normalizeResults(data);
  return { answer: normalized.answer, results: normalized.results.slice(0, count) };
}
