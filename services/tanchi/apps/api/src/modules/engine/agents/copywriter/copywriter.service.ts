import type { LlmProvider } from "@shared/llm";
import { agentModel } from "@shared/llm";
import type { CatalogClient } from "@shared/catalog/client";
import type { EngineRepository } from "../../repository/engine/engine.repository.ts";
import type { PgEngineLead } from "../../repository/engine/engine.entities.ts";
import type { EngineOffer } from "../../engine.types.ts";
import type { CopyOutput } from "./copywriter.schemas.ts";
import { CopyOutputSchema } from "./copywriter.schemas.ts";
import { lengthBucket } from "../../engine.utils.ts";
import { todayLabel } from "@shared/utils";
import { COPY_TEMPERATURE, EXPLORATION_RATE } from "../../engine.constants.ts";
import {
  buildAngleInferencePrompt,
  buildCopywriterPrompt,
  type CopywriterContext,
} from "./copywriter.prompt.ts";

const ANGLE_INFERENCE_MAX_TOKENS = 20;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function stripSubjectPrefix(body: string, subject: string | null): string {
  if (subject === null || subject.trim() === "") return body;
  const trimmed = subject.trim();
  const cleaned = body.trimStart();
  if (!cleaned.startsWith(trimmed)) return body;
  return cleaned.slice(trimmed.length).replace(/^[。！？：—，,\s]+/, "");
}

export class CopywriterService {
  constructor(
    private readonly engineRepository: EngineRepository,
    private readonly llm: LlmProvider,
    private readonly catalogClient: CatalogClient | null,
    private readonly catalogGrowthOrgId: string
  ) {}

  async write(lead: PgEngineLead, offer: EngineOffer): Promise<boolean> {
    const [summary, facts, angle, playbook] = await Promise.all([
      this.engineRepository.getDossierSummaryForLead(lead.id),
      this.engineRepository.getFactsForLead(lead.id),
      this.engineRepository.getChosenAngleForLead(lead.id),
      lead.icp_id === null
        ? Promise.resolve(null)
        : this.engineRepository.getLatestPlaybook(
            lead.organization_id,
            lead.icp_id
          ),
    ]);
    const catalogUrl = await this.createCatalog(lead, offer, summary);

    const isExploration = Math.random() < EXPLORATION_RATE;
    const parsed = await this.generateCopy({
      lead,
      offer,
      market: {
        country: lead.country,
        region: lead.region,
        outreachLanguage: lead.outreach_language,
        companyProfile: lead.company_profile,
      },
      summary,
      facts,
      angle,
      playbook,
      isExploration,
      today: todayLabel(),
      catalogUrl,
    });
    if (parsed === null) return false;

    const angleTypeInferred = await this.inferAngle(parsed.body);
    const subject = lead.channel === "email" ? parsed.subject : null;
    const body = stripSubjectPrefix(parsed.body, subject);

    await this.engineRepository.createOneMessageDraft({
      organizationId: lead.organization_id,
      leadId: lead.id,
      icpId: lead.icp_id,
      channel: lead.channel,
      subject,
      body,
      angleType: angle?.angle_type ?? null,
      angleTypeInferred,
      lengthBucket: lengthBucket(parsed.body),
      ctaType: parsed.ctaType,
      persoDepth: parsed.persoDepth,
      isExploration,
      catalogRef: catalogUrl,
    });
    return true;
  }

  private async createCatalog(
    lead: PgEngineLead,
    offer: EngineOffer,
    summary: string | null
  ): Promise<string | null> {
    if (this.catalogClient === null || lead.company_name === null) return null;
    try {
      const products = await this.catalogClient.listProducts(60);
      if (products.length === 0) return null;
      const snapshotIds = await this.selectProductSnapshotIds(
        lead,
        summary,
        products
      );
      if (snapshotIds.length === 0) return null;
      const created = await this.catalogClient.createProductCatalog({
        recipientName: lead.company_name,
        recipientLabel: "",
        productSnapshotIds: snapshotIds,
        titleHint: offer.product.name,
        language: lead.outreach_language === "zh" ? "zh-CN" : "en",
        growthOrganizationId: this.catalogGrowthOrgId,
        journeyId: `tanchi-${lead.id}`,
        campaignId: "tanchi",
      });
      return this.catalogClient.absolutePreviewUrl(created.controlled_preview_ref);
    } catch (error) {
      console.error(
        `[engine:copywriter] catalog creation failed leadId=${lead.id}: ${errorMessage(error)}`
      );
      return null;
    }
  }

  private async selectProductSnapshotIds(
    lead: PgEngineLead,
    summary: string | null,
    products: ReadonlyArray<{ snapshot_id: string; name: string }>
  ): Promise<ReadonlyArray<string>> {
    const prompt = [
      "Select the most relevant products for a prospect's tailored catalog (产品图册).",
      `Prospect: ${lead.company_name ?? ""}`,
      summary === null ? "" : `Dossier summary: ${summary}`,
      "",
      "Available products (snapshot_id | name):",
      ...products.map((product) => `${product.snapshot_id} | ${product.name}`),
      "",
      "Pick the 3 to 5 most relevant products for this prospect. Respond with ONLY this JSON:",
      '{"snapshot_ids": ["<snapshot_id>", "..."]}',
    ]
      .filter((line) => line !== "")
      .join("\n");
    try {
      const result = await this.llm.structured({
        prompt,
        system: "Select the most relevant products for this prospect.",
        schema: {
          type: "object",
          properties: {
            snapshot_ids: { type: "array", items: { type: "string" } },
          },
          required: ["snapshot_ids"],
        },
        temperature: 0,
        model: agentModel("copywriter"),
      });
      const ids = Array.isArray(result.snapshot_ids)
        ? result.snapshot_ids.filter((id): id is string => typeof id === "string")
        : [];
      const valid = new Set(products.map((product) => product.snapshot_id));
      return ids.filter((id) => valid.has(id)).slice(0, 5);
    } catch (error) {
      console.error(
        `[engine:copywriter] product selection failed leadId=${lead.id}: ${errorMessage(error)}`
      );
      return [];
    }
  }

  private async generateCopy(
    context: CopywriterContext
  ): Promise<CopyOutput | null> {
    try {
      const result = await this.llm.structured({
        prompt: buildCopywriterPrompt(context),
        system:
          "Write a short, personalized, fact-grounded outreach message and label what you wrote.",
        schema: {
          type: "object",
          properties: {
            subject: { type: "string" },
            body: { type: "string" },
            ctaType: { type: "string" },
            persoDepth: { type: "string" },
          },
          required: ["body"],
        },
        temperature: COPY_TEMPERATURE,
        model: agentModel("copywriter"),
      });
      return CopyOutputSchema.parse(result);
    } catch (error) {
      console.error(
        `[engine:copywriter] generation failed leadId=${context.lead.id}: ${errorMessage(error)}`
      );
      return null;
    }
  }

  private async inferAngle(body: string): Promise<string | null> {
    try {
      const raw = await this.llm.generate({
        prompt: buildAngleInferencePrompt(body),
        maxTokens: ANGLE_INFERENCE_MAX_TOKENS,
        model: agentModel("copywriter"),
      });
      return raw.trim().toLowerCase().split(/\s+/)[0] ?? null;
    } catch {
      return null;
    }
  }
}
