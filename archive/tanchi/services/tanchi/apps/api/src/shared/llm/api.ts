import Anthropic from "@anthropic-ai/sdk";
import type {
  LlmAgentEvent,
  LlmAgentInput,
  LlmGenerateInput,
  LlmProvider,
  LlmResearchInput,
  LlmResearchStructuredInput,
  LlmStructuredInput,
} from "./types.ts";
import { fetchPageText } from "../web/index.ts";
import { dashscopeWebSearch } from "../web/dashscope-search.ts";

const RESEARCH_MAX_TOKENS = 8000;
const GENERATE_MAX_TOKENS = 4000;
const AGENT_DEFAULT_MAX_STEPS = 6;
const RESEARCH_MAX_STEPS = 4;
const WEB_FETCH_MAX_CHARS = 12000;

export type SearchCredentials = Readonly<{
  apiKey: string;
}>;

const WEB_SEARCH_TOOL: Anthropic.Tool = {
  name: "web_search",
  description:
    "Search the public web for real pages. Returns title, URL and summary for each result. Use it to find real companies and real facts.",
  input_schema: {
    type: "object",
    properties: {
      query: { type: "string", description: "The search query." },
    },
    required: ["query"],
  },
};

const WEB_FETCH_TOOL: Anthropic.Tool = {
  name: "web_fetch",
  description:
    "Fetch the text content of a public web page by its full https URL. Use it to verify a fact from the page itself.",
  input_schema: {
    type: "object",
    properties: {
      url: { type: "string", description: "Full https URL of the page." },
    },
    required: ["url"],
  },
};

function extractText(message: Anthropic.Message): string {
  return message.content
    .filter(
      (block): block is Anthropic.TextBlock => block.type === "text"
    )
    .map((block) => block.text)
    .join("");
}

export class AnthropicApiProvider implements LlmProvider {
  private cachedClient: Anthropic | null = null;

  constructor(
    private readonly apiKey: string | undefined,
    private readonly model: string,
    private readonly baseUrl: string | undefined,
    private readonly searchCredentials: SearchCredentials
  ) {}

  private getClient(): Anthropic {
    if (this.apiKey === undefined) {
      throw new Error("[llm] LLM_PROVIDER=api requires ANTHROPIC_API_KEY");
    }
    if (this.cachedClient === null) {
      this.cachedClient = new Anthropic({
        apiKey: this.apiKey,
        ...(this.baseUrl === undefined ? {} : { baseURL: this.baseUrl }),
      });
    }
    return this.cachedClient;
  }

  async research(input: LlmResearchInput): Promise<string> {
    const searchQuery = input.searchQuery?.trim();
    if (searchQuery !== undefined && searchQuery !== "") {
      return this.researchDeterministic(input, searchQuery);
    }
    return this.researchWithTools(input);
  }

  async researchStructured(
    input: LlmResearchStructuredInput
  ): Promise<Record<string, unknown>> {
    const context = await this.searchContext(input.searchQuery);
    return this.structured({
      prompt: `${input.prompt}\n\n${context}`,
      system:
        "You output ONLY the requested structured result — never prose, never markdown fences.",
      schema: input.schema,
      temperature: 0,
      ...(input.model === undefined ? {} : { model: input.model }),
      maxTokens: RESEARCH_MAX_TOKENS,
    });
  }

  private async searchContext(searchQuery: string): Promise<string> {
    const { answer, results } = await dashscopeWebSearch(
      searchQuery,
      this.searchCredentials.apiKey,
      6
    );

    const fetchedPages: string[] = [];
    for (const result of results.slice(0, 3)) {
      const text = await fetchPageText(result.url, 10_000);
      if (text !== null) {
        fetchedPages.push(
          `[Page: ${result.title}]\nURL: ${result.url}\n${text.slice(0, WEB_FETCH_MAX_CHARS)}`
        );
      }
    }

    const contextParts: string[] = [];
    if (answer !== "") contextParts.push(`Search summary:\n${answer}`);
    if (results.length > 0) {
      contextParts.push(
        `Source results:\n` +
          results
            .map((item, index) => `${index + 1}. ${item.title} (${item.site_name})\n   URL: ${item.url}`)
            .join("\n")
      );
    }
    contextParts.push(...fetchedPages);
    return `<SEARCH_DATA>\n${contextParts.join("\n\n")}\n</SEARCH_DATA>`;
  }

  private async researchDeterministic(
    input: LlmResearchInput,
    searchQuery: string
  ): Promise<string> {
    const context = await this.searchContext(searchQuery);

    const prompt =
      `${input.prompt}\n\n` +
      `${context}\n\n` +
      `Respond with ONLY the requested JSON object and nothing else — no prose, no markdown fences. If you have no data, return the empty structure (e.g. {"contacts": []}).`;
    const generateJson = (extra: string): Promise<string> =>
      this.generate({
        prompt: `${prompt}${extra}`,
        system:
          "You output ONLY a single valid JSON object and nothing else — never prose, never markdown fences, never explanations.",
        temperature: 0,
        ...(input.model === undefined ? {} : { model: input.model }),
        maxTokens: RESEARCH_MAX_TOKENS,
      });
    const first = await generateJson("");
    if (first.includes("{") && first.includes("}")) return first;
    return generateJson(
      "\n\nMUST respond with a JSON object starting with { and ending with }."
    );
  }

  private async researchWithTools(input: LlmResearchInput): Promise<string> {
    const tools: Anthropic.Tool[] = [WEB_SEARCH_TOOL, WEB_FETCH_TOOL];
    let messages: Anthropic.MessageParam[] = [
      { role: "user", content: input.prompt },
    ];
    let lastText = "";

    for (let step = 0; step < RESEARCH_MAX_STEPS; step += 1) {
      const message = await this.getClient().messages.create({
        model: input.model ?? this.model,
        max_tokens: RESEARCH_MAX_TOKENS,
        messages,
        tools,
      });
      const text = extractText(message);
      if (text.trim() !== "") lastText = text;

      const toolUses = message.content.filter(
        (block): block is Anthropic.ToolUseBlock => block.type === "tool_use"
      );
      if (toolUses.length === 0) {
        return text.trim() !== "" ? text : lastText;
      }

      messages = [...messages, { role: "assistant", content: message.content }];
      const results: Anthropic.ToolResultBlockParam[] = [];
      for (const toolUse of toolUses) {
        const output = await this.executeResearchTool(
          toolUse.name,
          toolUse.input as Record<string, unknown>
        );
        results.push({
          type: "tool_result",
          tool_use_id: toolUse.id,
          content: output,
        });
      }
      messages = [...messages, { role: "user", content: results }];
    }

    // 模型持续调用工具却没有给出最终结论时，去掉工具强制输出。
    if (lastText.trim() !== "") return lastText;
    const finalMessage = await this.getClient().messages.create({
      model: input.model ?? this.model,
      max_tokens: RESEARCH_MAX_TOKENS,
      messages: [
        ...messages,
        {
          role: "user",
          content:
            "You now have enough information. Stop searching and respond with ONLY the requested output (JSON object, no surrounding text).",
        },
      ],
    });
    const finalText = extractText(finalMessage);
    return finalText.trim() !== "" ? finalText : lastText;
  }

  private async executeResearchTool(
    name: string,
    input: Record<string, unknown>
  ): Promise<string> {
    if (name === "web_search") {
      const query = typeof input.query === "string" ? input.query : "";
      const { answer, results } = await dashscopeWebSearch(
        query,
        this.searchCredentials.apiKey
      );
      if (answer === "" && results.length === 0) return "No results returned.";
      const resultLines = results
        .map(
          (item, index) =>
            `${index + 1}. ${item.title} (${item.site_name})\n   URL: ${item.url}`
        )
        .join("\n");
      return answer === ""
        ? resultLines
        : `Search answer:\n${answer}\n\nSource results:\n${resultLines}`;
    }
    if (name === "web_fetch") {
      const url = typeof input.url === "string" ? input.url : "";
      const text = await fetchPageText(url, 15_000);
      if (text === null) return "Fetch failed or the page is not reachable.";
      return text.slice(0, WEB_FETCH_MAX_CHARS);
    }
    return "";
  }


  async generate(input: LlmGenerateInput): Promise<string> {
    const message = await this.getClient().messages.create({
      model: input.model ?? this.model,
      max_tokens: input.maxTokens ?? GENERATE_MAX_TOKENS,
      thinking: { type: "disabled" },
      ...(input.temperature !== undefined && {
        temperature: input.temperature,
      }),
      ...(input.system !== undefined && { system: input.system }),
      messages: [{ role: "user", content: input.prompt }],
    });
    return extractText(message);
  }

  async structured(input: LlmStructuredInput): Promise<Record<string, unknown>> {
    const respondTool: Anthropic.Tool = {
      name: "respond",
      description: "Return the requested structured result.",
      input_schema: input.schema as Anthropic.Tool.InputSchema,
    };
    const message = await this.getClient().messages.create({
      model: input.model ?? this.model,
      max_tokens: input.maxTokens ?? GENERATE_MAX_TOKENS,
      thinking: { type: "disabled" },
      ...(input.temperature !== undefined && {
        temperature: input.temperature,
      }),
      ...(input.system !== undefined && { system: input.system }),
      messages: [{ role: "user", content: input.prompt }],
      tools: [respondTool],
      tool_choice: { type: "tool", name: "respond" },
    });
    const toolUse = message.content.find(
      (block): block is Anthropic.ToolUseBlock => block.type === "tool_use"
    );
    if (toolUse === undefined) return {};
    return (toolUse.input ?? {}) as Record<string, unknown>;
  }

  async *stream(input: LlmGenerateInput): AsyncIterable<string> {
    const stream = this.getClient().messages.stream({
      model: input.model ?? this.model,
      max_tokens: input.maxTokens ?? GENERATE_MAX_TOKENS,
      thinking: { type: "disabled" },
      ...(input.temperature !== undefined && {
        temperature: input.temperature,
      }),
      ...(input.system !== undefined && { system: input.system }),
      messages: [{ role: "user", content: input.prompt }],
    });
    for await (const event of stream) {
      if (
        event.type === "content_block_delta" &&
        event.delta.type === "text_delta"
      ) {
        yield event.delta.text;
      }
    }
  }

  async *agent(input: LlmAgentInput): AsyncIterable<LlmAgentEvent> {
    const tools: ReadonlyArray<Anthropic.Tool> = input.tools.map((tool) => ({
      name: tool.name,
      description: tool.description,
      input_schema: tool.inputSchema as Anthropic.Tool.InputSchema,
    }));
    const maxSteps = input.maxSteps ?? AGENT_DEFAULT_MAX_STEPS;
    let messages: Array<Anthropic.MessageParam> = [
      { role: "user", content: input.prompt },
    ];

    let step = 0;
    while (step < maxSteps) {
      step += 1;
      const stream = this.getClient().messages.stream({
        model: input.model ?? this.model,
        max_tokens: input.maxTokens ?? GENERATE_MAX_TOKENS,
        thinking: { type: "disabled" },
        ...(input.temperature !== undefined && {
          temperature: input.temperature,
        }),
        ...(input.system !== undefined && { system: input.system }),
        messages,
        tools: [...tools],
      });
      for await (const event of stream) {
        if (
          event.type === "content_block_delta" &&
          event.delta.type === "text_delta"
        ) {
          yield { type: "text", text: event.delta.text };
        }
      }

      const final = await stream.finalMessage();
      const toolUses = final.content.filter(
        (block): block is Anthropic.ToolUseBlock => block.type === "tool_use"
      );
      if (toolUses.length === 0) return;

      messages = [...messages, { role: "assistant", content: final.content }];
      const results: Array<Anthropic.ToolResultBlockParam> = [];
      for (const toolUse of toolUses) {
        yield { type: "action", name: toolUse.name };
        const output = await input.execute({
          name: toolUse.name,
          input: toolUse.input as Record<string, unknown>,
        });
        results.push({
          type: "tool_result",
          tool_use_id: toolUse.id,
          content: output,
        });
      }
      messages = [...messages, { role: "user", content: results }];
    }
  }
}
