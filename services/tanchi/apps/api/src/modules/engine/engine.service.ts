import type { EngineRepository } from "./repository/engine/engine.repository.ts";
import type { ChasseurService } from "./agents/chasseur/chasseur.service.ts";
import type { ProfilerService } from "./agents/profiler/profiler.service.ts";
import type { CopywriterService } from "./agents/copywriter/copywriter.service.ts";
import { recordActivity } from "@shared/activity";
import { getBillingAccess } from "@shared/billing";
import { sendSystemEmail } from "@shared/mailer";
import { buildAgentRecapEmail } from "@shared/emails";
import { env } from "../../env.ts";
import type { EngineOffer, EngineProduct } from "./engine.types.ts";
import type { PgEngineLead } from "./repository/engine/engine.entities.ts";
import type * as ResponseDto from "./dto/response/index.ts";
import { RunEngineErrors } from "./engine.errors.ts";
import { buildRunStatusDto } from "./engine.utils.ts";

function stringArray(value: unknown): ReadonlyArray<string> {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string");
}

function parseProduct(raw: unknown): EngineProduct {
  const data = (raw ?? null) as Record<string, unknown> | null;
  const parametersRaw = Array.isArray(data?.parameters) ? data.parameters : [];
  const parameters = parametersRaw
    .filter(
      (item): item is Record<string, unknown> =>
        typeof item === "object" && item !== null
    )
    .map((item) => {
      const record = item as Record<string, unknown>;
      return {
        key: typeof record.key === "string" ? record.key : "",
        value: String(record.value ?? ""),
      };
    })
    .filter((item) => item.key !== "");
  return {
    name: typeof data?.name === "string" ? data.name : "",
    sellingPoints: stringArray(data?.sellingPoints),
    applicationScenarios: stringArray(data?.applicationScenarios),
    parameters,
    images: stringArray(data?.images),
  };
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function leadLabel(lead: PgEngineLead): string {
  const name = [lead.first_name, lead.last_name]
    .filter((part) => part !== null && part !== "")
    .join(" ");
  const who = name !== "" ? name : lead.role?.trim() || "联系人";
  return lead.company_name === null ? who : `${who} · ${lead.company_name}`;
}

export class EngineService {
  constructor(
    private readonly engineRepository: EngineRepository,
    private readonly chasseur: ChasseurService,
    private readonly profiler: ProfilerService,
    private readonly copywriter: CopywriterService
  ) {}

  async run(
    activeOrganizationId: string | null | undefined
  ): Promise<ResponseDto.EngineRunSummaryDto | RunEngineErrors> {
    const organizationId = resolveActiveOrganization(activeOrganizationId);
    if (organizationId === null) {
      return RunEngineErrors.noActiveOrganization;
    }

    const access = await getBillingAccess(organizationId);
    if (access.state === "expired") {
      return RunEngineErrors.subscriptionExpired;
    }

    const icps =
      await this.engineRepository.getIcpsByOrganization(organizationId);
    if (icps.length === 0) return RunEngineErrors.noIcps;

    const run = await this.engineRepository.getOrCreateActiveRun(organizationId);

    try {
      const offer = await this.buildOffer(organizationId);
      if (!run.sourced) {
        await this.engineRepository.setRunPhase(run.id, "sourcing");
        await recordActivity({
          organizationId,
          type: "run_started",
          title: "开始运行",
        });
        const sourced = await this.chasseur.source(organizationId, icps, offer);
        await this.engineRepository.markRunSourced(run.id, sourced.companies);
        await recordActivity({
          organizationId,
          type: "sourced",
          title: `发现 ${sourced.companies} 家企业`,
        });
      }
      await this.engineRepository.setRunPhase(run.id, "profiling");
      const profiled = await this.profileLeads(organizationId, offer);
      await this.engineRepository.setRunPhase(run.id, "drafting");
      const drafted = await this.draftLeads(organizationId, offer);
      await this.engineRepository.addRunProgress(run.id, profiled, drafted);
      const completed = await this.engineRepository.completeRun(run.id);
      const summary = {
        sourced: completed?.sourcedCount ?? run.sourcedCount,
        profiled: completed?.profiledCount ?? profiled,
        drafted: completed?.draftedCount ?? drafted,
      };
      await recordActivity({
        organizationId,
        type: "run_done",
        title: `本轮完成 · 企业 ${summary.sourced} · 联系人 ${summary.profiled} · 草稿 ${summary.drafted}`,
      });
      await this.notifyRunComplete(organizationId, summary);
      return summary;
    } catch (error) {
      await this.engineRepository.failRun(run.id);
      await recordActivity({
        organizationId,
        type: "run_failed",
        title: "运行失败",
      });
      console.error(
        `[engine] run failed orgId=${organizationId}: ${errorMessage(error)}`
      );
      return RunEngineErrors.runFailed;
    }
  }

  async getStatus(
    activeOrganizationId: string | null | undefined
  ): Promise<ResponseDto.EngineRunStatusDto | RunEngineErrors> {
    const organizationId = resolveActiveOrganization(activeOrganizationId);
    if (organizationId === null) {
      return RunEngineErrors.noActiveOrganization;
    }
    const [run, runsPerDay] = await Promise.all([
      this.engineRepository.getLatestRun(organizationId),
      this.engineRepository.getRunsPerDay(organizationId),
    ]);
    return buildRunStatusDto(run, runsPerDay, new Date());
  }

  private async notifyRunComplete(
    organizationId: string,
    summary: Readonly<{ sourced: number; profiled: number; drafted: number }>
  ): Promise<void> {
    try {
      const recipient =
        await this.engineRepository.getOrganizationRecipient(organizationId);
      if (recipient === null) return;
      const email = await buildAgentRecapEmail({
        firstName: recipient.name.trim().split(/\s+/)[0] ?? "",
        organizationName: recipient.organizationName,
        sourced: summary.sourced,
        profiled: summary.profiled,
        drafted: summary.drafted,
        appUrl: env.APP_URL,
      });
      await sendSystemEmail({ to: recipient.email, ...email });
    } catch (error) {
      console.error(
        `[engine] recap email failed orgId=${organizationId}: ${errorMessage(error)}`
      );
    }
  }

  private async profileLeads(
    organizationId: string,
    offer: EngineOffer
  ): Promise<number> {
    const leads =
      await this.engineRepository.getLeadsNeedingProfile(organizationId);
    let profiled = 0;
    for (const lead of leads) {
      const outcome = await this.profiler.profile(lead, offer);
      if (outcome === null) continue;
      profiled += 1;
      const title =
        outcome.verdict === "skip"
          ? `已跳过 ${leadLabel(lead)} · ${outcome.blockReason}`
          : `已调研 ${leadLabel(lead)}`;
      await recordActivity({
        organizationId,
        type: "profiled",
        title,
        leadId: lead.id,
      });
    }
    return profiled;
  }

  private async draftLeads(
    organizationId: string,
    offer: EngineOffer
  ): Promise<number> {
    const leads =
      await this.engineRepository.getLeadsNeedingCopy(organizationId);
    let drafted = 0;
    for (const lead of leads) {
      if (await this.copywriter.write(lead, offer)) {
        drafted += 1;
        await recordActivity({
          organizationId,
          type: "drafted",
          title: `草稿就绪 ${leadLabel(lead)}`,
          leadId: lead.id,
        });
      }
    }
    return drafted;
  }

  private async buildOffer(organizationId: string): Promise<EngineOffer> {
    const [name, profile] = await Promise.all([
      this.engineRepository.getOrganizationName(organizationId),
      this.engineRepository.getOrganizationProfile(organizationId),
    ]);
    return {
      companyName: name ?? "",
      website: profile?.website ?? "",
      productPageUrl: profile?.product_page_url ?? "",
      salesDeckUrl: profile?.sales_deck_url ?? "",
      product: parseProduct(profile?.product_data),
    };
  }
}

function resolveActiveOrganization(
  activeOrganizationId: string | null | undefined
): string | null {
  if (
    activeOrganizationId === null ||
    activeOrganizationId === undefined ||
    activeOrganizationId === ""
  ) {
    return null;
  }
  return activeOrganizationId;
}
