import type { LlmProvider } from "@shared/llm";
import { agentModel } from "@shared/llm";
import { hostOf } from "@shared/web";
import type { EngineRepository } from "../../repository/engine/engine.repository.ts";
import type {
  PgEngineLead,
  ProfileAngleInput,
} from "../../repository/engine/engine.entities.ts";
import type { EngineOffer, MarketContext } from "../../engine.types.ts";
import type { ProfilerOutput } from "./profiler.schemas.ts";
import { ProfilerOutputSchema } from "./profiler.schemas.ts";
import { todayLabel } from "@shared/utils";
import { buildProfilerPrompt } from "./profiler.prompt.ts";

const NO_FACTS_MAX_SCORE = 20;

type ProfilerOutcome = Readonly<{
  verdict: "contact" | "skip";
  blockReason: string;
}>;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function onlyHost(url: string | null, domain: string): string | null {
  if (url === null) return null;
  const host = hostOf(url);
  if (host === null) return null;
  return host === domain || host.endsWith(`.${domain}`) ? url : null;
}

function resolveChannel(lead: PgEngineLead, profilerChannel: string): string {
  const hasNoContact =
    lead.email === null && lead.linkedin_url === null && lead.channel === "email";
  return hasNoContact ? profilerChannel : lead.channel;
}

export class ProfilerService {
  constructor(
    private readonly engineRepository: EngineRepository,
    private readonly llm: LlmProvider
  ) {}

  async profile(
    lead: PgEngineLead,
    offer: EngineOffer
  ): Promise<ProfilerOutcome | null> {
    const parsed = await this.runProfiler(lead, offer, {
      country: lead.country,
      region: lead.region,
      outreachLanguage: lead.outreach_language,
      companyProfile: lead.company_profile,
    });
    if (parsed === null) return null;

    // Showra→tanchi Demo 从简：不做独立证据验证（用户明确要求）。
    // 直接落库 profiler 输出的结构化事实与角度，事实保留来源 URL 与 verbatim 引文。
    const facts = parsed.facts.map((fact) => ({
      text: fact.text,
      sourceUrl: fact.sourceUrl,
      evidence: fact.quote,
      provenance: fact.provenance,
    }));

    const angles = parsed.angles
      .map((angle): ProfileAngleInput | null => {
        if (angle.factIndex < 0 || angle.factIndex >= facts.length) return null;
        return {
          rank: angle.rank,
          title: angle.title,
          note: angle.note,
          angleType: angle.angleType,
          factIndex: angle.factIndex,
          chosen: angle.chosen,
        };
      })
      .filter((angle): angle is ProfileAngleInput => angle !== null);

    const noFacts = facts.length === 0;

    const verdict = noFacts ? "skip" : parsed.verdict;

    await this.engineRepository.persistProfile({
      organizationId: lead.organization_id,
      leadId: lead.id,
      summary: parsed.summary,
      qualification: noFacts ? "C" : parsed.qualification,
      score: noFacts ? Math.min(parsed.score, NO_FACTS_MAX_SCORE) : parsed.score,
      verdict,
      blockReason: noFacts ? "未能核实到可读信息" : parsed.blockReason,
      channel: resolveChannel(lead, parsed.channel),
      linkedinUrl: onlyHost(parsed.linkedinUrl, "linkedin.com"),
      instagramUrl: onlyHost(parsed.instagramUrl, "instagram.com"),
      facts,
      angles,
    });
    return { verdict, blockReason: noFacts ? "未能核实到可读信息" : parsed.blockReason };
  }

  private async runProfiler(
    lead: PgEngineLead,
    offer: EngineOffer,
    market: MarketContext
  ): Promise<ProfilerOutput | null> {
    const prompt = buildProfilerPrompt(lead, offer, market, todayLabel());
    const searchQuery = [lead.company_name, lead.company_domain]
      .filter((part) => part !== null && part !== "")
      .join(" ");
    const first = await this.tryResearch(prompt, searchQuery);
    if (first !== null) return first;
    return this.tryResearch(
      `${prompt}\n\nReminder: respond STRICTLY with the requested JSON, nothing else.`,
      searchQuery
    );
  }

  private async tryResearch(
    prompt: string,
    searchQuery: string
  ): Promise<ProfilerOutput | null> {
    try {
      const result = await this.llm.researchStructured({
        prompt,
        model: agentModel("profiler"),
        searchQuery,
        schema: {
          type: "object",
          properties: {
            summary: { type: "string" },
            qualification: { type: "string", enum: ["A", "B", "C"] },
            score: { type: "number" },
            verdict: { type: "string", enum: ["contact", "skip"] },
            blockReason: { type: "string" },
            channel: {
              type: "string",
              enum: ["email", "linkedin", "whatsapp", "instagram", "sms", "call"],
            },
            channelReason: { type: "string" },
            linkedinUrl: { type: "string" },
            instagramUrl: { type: "string" },
            facts: {
              type: "array",
              items: {
                type: "object",
                properties: {
                  text: { type: "string" },
                  sourceUrl: { type: "string" },
                  quote: { type: "string" },
                  provenance: {
                    type: "string",
                    enum: ["own_source", "third_party"],
                  },
                },
                required: ["text", "sourceUrl", "quote"],
              },
            },
            angles: {
              type: "array",
              items: {
                type: "object",
                properties: {
                  rank: { type: "number" },
                  title: { type: "string" },
                  note: { type: "string" },
                  angleType: { type: "string" },
                  factIndex: { type: "number" },
                  chosen: { type: "boolean" },
                },
                required: ["rank", "title"],
              },
            },
          },
          required: ["summary", "verdict", "facts", "angles"],
        },
      });
      return ProfilerOutputSchema.parse(result);
    } catch (error) {
      console.error(
        `[engine:profiler] research/parse failed: ${errorMessage(error)}`
      );
      return null;
    }
  }
}
