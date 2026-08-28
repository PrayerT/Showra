import {
  getBillingAccess,
  getRemainingMonthlyLeads,
  incrementMonthlyUsage,
} from "@shared/billing";
import type { LlmProvider } from "@shared/llm";
import { agentModel } from "@shared/llm";
import type { SourcingProvider } from "@shared/sourcing";
import type { CompanyRegistryClient } from "@shared/company-registry";
import type { RegisteredCompany } from "@shared/company-registry";
import type { EngineRepository } from "../../repository/engine/engine.repository.ts";
import type { PgEngineIcp } from "../../repository/engine/engine.entities.ts";
import type { EngineOffer, MarketContext } from "../../engine.types.ts";
import type { DiscoveryOutput } from "./chasseur.schemas.ts";
import { AiEnrichmentSchema, DiscoveryOutputSchema } from "./chasseur.schemas.ts";
import { normalizeDomain } from "../../engine.utils.ts";
import { todayLabel } from "@shared/utils";
import {
  buildDiscoveryPrompt,
  buildEnrichmentPrompt,
} from "./chasseur.prompt.ts";
import { buildWinningProfileBrief } from "./chasseur.utils.ts";
import {
  CHASSEUR_LEARNING_WINDOW_DAYS,
  COMPANIES_PER_ICP_MAX,
  HUNTER_MIN_CONFIDENCE,
  MAX_LEADS_PER_COMPANY,
} from "../../engine.constants.ts";

type DiscoveredCompany = DiscoveryOutput["companies"][number];

type Contact = Readonly<{
  firstName: string | null;
  lastName: string | null;
  role: string | null;
  email: string | null;
  emailStatus: "verified" | "guessed" | "none";
  linkedinUrl: string | null;
  instagramUrl: string | null;
  phone: string | null;
  channel: string;
  provider: string;
}>;

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function aiContactToContact(
  raw: Readonly<{
    firstName: string | null;
    lastName: string | null;
    role: string | null;
    email: string | null;
    linkedinUrl: string | null;
    instagramUrl: string | null;
    phone: string | null;
  }>
): Contact | null {
  const channel =
    raw.email !== null
      ? "email"
      : raw.linkedinUrl !== null
        ? "linkedin"
        : raw.phone !== null
          ? "call"
          : raw.instagramUrl !== null
            ? "instagram"
            : null;
  if (channel === null) return null;
  return {
    firstName: raw.firstName,
    lastName: raw.lastName,
    role: raw.role,
    email: raw.email,
    emailStatus: raw.email === null ? "none" : "guessed",
    linkedinUrl: raw.linkedinUrl,
    instagramUrl: raw.instagramUrl,
    phone: raw.phone,
    channel,
    provider: "ai",
  };
}

type SourceResult = Readonly<{ companies: number; leads: number }>;

const INACTIVE_STATUS_MARKERS = [
  "注销",
  "吊销",
  "撤销",
  "停业",
  "清算",
  "解散",
] as const;

function isActiveBusinessStatus(status: string): boolean {
  return !INACTIVE_STATUS_MARKERS.some((marker) => status.includes(marker));
}

export class ChasseurService {
  constructor(
    private readonly engineRepository: EngineRepository,
    private readonly llm: LlmProvider,
    private readonly sourcing: SourcingProvider | null,
    private readonly companyRegistry: CompanyRegistryClient | null
  ) {}

  async source(
    organizationId: string,
    icps: ReadonlyArray<PgEngineIcp>,
    offer: EngineOffer
  ): Promise<SourceResult> {
    if (this.sourcing === null) {
      console.log(
        "[engine:chasseur] no enrichment provider, using AI enrichment fallback"
      );
    }

    const [companyDomains, excludedDomains, companyCreditCodes, leadEmails, excludedEmails] =
      await Promise.all([
        this.engineRepository.getExistingCompanyDomains(organizationId),
        this.engineRepository.getExcludedCompanyDomains(organizationId),
        this.engineRepository.getExistingCompanyCreditCodes(organizationId),
        this.engineRepository.getExistingLeadEmails(organizationId),
        this.engineRepository.getExcludedEmails(organizationId),
      ]);
    const existingDomains = new Set(
      [...companyDomains, ...excludedDomains].map((domain) =>
        domain.toLowerCase()
      )
    );
    const existingCreditCodes = new Set(
      companyCreditCodes.map((code) => code.toLowerCase())
    );
    const existingEmails = new Set(
      [...leadEmails, ...excludedEmails].map((email) => email.toLowerCase())
    );

    const access = await getBillingAccess(organizationId);
    const remainingMonthlyLeads = await getRemainingMonthlyLeads(
      organizationId,
      access.entitlements
    );
    if (remainingMonthlyLeads <= 0) {
      console.log(
        `[engine:chasseur] monthly lead quota reached orgId=${organizationId}, sourcing skipped`
      );
      return { companies: 0, leads: 0 };
    }
    let companies = 0;
    let leads = 0;
    const dailyUsedByMarket = new Map<string, number>();
    for (const icp of icps) {
      if (remainingMonthlyLeads - leads <= 0) break;
      const dailyUsed = dailyUsedByMarket.get(icp.market_id) ?? 0;
      const marketBudget = Math.min(
        icp.leads_per_day - dailyUsed,
        remainingMonthlyLeads - leads
      );
      if (marketBudget <= 0) continue;
      const sourced = await this.sourceForIcp(
        organizationId,
        icp,
        offer,
        {
          country: icp.country,
          region: icp.region,
          outreachLanguage: icp.outreach_language,
          companyProfile: icp.company_profile,
        },
        existingDomains,
        existingCreditCodes,
        existingEmails,
        marketBudget
      );
      companies += sourced.companies;
      leads += sourced.leads;
      dailyUsedByMarket.set(icp.market_id, dailyUsed + sourced.leads);
    }
    await incrementMonthlyUsage(organizationId, "leads", leads);
    return { companies, leads };
  }

  private async sourceForIcp(
    organizationId: string,
    icp: PgEngineIcp,
    offer: EngineOffer,
    market: MarketContext,
    existingDomains: Set<string>,
    existingCreditCodes: Set<string>,
    existingEmails: Set<string>,
    budget: number
  ): Promise<SourceResult> {
    const conversion =
      await this.engineRepository.getProfileConversionForIcp(
        organizationId,
        icp.id,
        CHASSEUR_LEARNING_WINDOW_DAYS
      );
    const winningProfile = buildWinningProfileBrief(conversion);
    const companies = await this.discoverCompanies(
      icp,
      offer,
      market,
      winningProfile,
      budget
    );
    let createdCompanies = 0;
    let createdLeads = 0;
    for (const company of companies) {
      if (createdLeads >= budget) break;
      const domain = normalizeDomain(company.domain);
      let verified: RegisteredCompany | null = null;
      if (this.companyRegistry !== null) {
        const result = await this.companyRegistry.verifyByName(company.name);
        if (result === null || !isActiveBusinessStatus(result.businessStatus)) {
          continue;
        }
        if (existingCreditCodes.has(result.creditCode)) continue;
        existingCreditCodes.add(result.creditCode);
        verified = result;
      } else if (domain === "" || existingDomains.has(domain)) {
        continue;
      } else {
        existingDomains.add(domain);
      }
      const created = await this.createLeadsForCompany(
        organizationId,
        icp.id,
        company,
        domain,
        verified,
        existingEmails,
        budget - createdLeads
      );
      if (created > 0) createdCompanies += 1;
      createdLeads += created;
    }
    return { companies: createdCompanies, leads: createdLeads };
  }

  private async discoverCompanies(
    icp: PgEngineIcp,
    offer: EngineOffer,
    market: MarketContext,
    winningProfile: string,
    budget: number
  ): Promise<ReadonlyArray<DiscoveredCompany>> {
    const prompt = buildDiscoveryPrompt(
      icp,
      offer,
      market,
      Math.min(budget, COMPANIES_PER_ICP_MAX),
      todayLabel(),
      winningProfile
    );
    const searchQuery = [
      icp.name,
      "生产厂家 制造商 名录",
      market.region !== "" ? market.region : market.country === "CN" ? "中国" : market.country,
    ]
      .filter((part) => part !== null && part !== "" && part !== undefined)
      .join(" ");
    const first = await this.tryDiscovery(prompt, searchQuery);
    if (first !== null) return first;
    return (
      (await this.tryDiscovery(
        `${prompt}\n\nReminder: respond STRICTLY with the requested JSON, nothing else.`,
        searchQuery
      )) ?? []
    );
  }

  private async tryDiscovery(
    prompt: string,
    searchQuery: string
  ): Promise<ReadonlyArray<DiscoveredCompany> | null> {
    try {
      const result = await this.llm.researchStructured({
        prompt,
        model: agentModel("chasseur"),
        searchQuery,
        schema: {
          type: "object",
          properties: {
            companies: {
              type: "array",
              items: {
                type: "object",
                properties: {
                  name: { type: "string" },
                  domain: { type: "string" },
                  sector: { type: "string" },
                  size: { type: "string" },
                  hq: { type: "string" },
                },
                required: ["name"],
              },
            },
          },
          required: ["companies"],
        },
      });
      return DiscoveryOutputSchema.parse(result).companies;
    } catch (error) {
      console.error(
        `[engine:chasseur] discovery failed: ${errorMessage(error)}`
      );
      return null;
    }
  }

  private async createLeadsForCompany(
    organizationId: string,
    icpId: string,
    company: DiscoveredCompany,
    domain: string,
    verified: RegisteredCompany | null,
    existingEmails: Set<string>,
    maxLeads: number
  ): Promise<number> {
    const cap = Math.min(MAX_LEADS_PER_COMPANY, maxLeads);
    const contacts = (await this.getContacts(company, domain, cap))
      .filter(
        (contact) =>
          contact.email === null ||
          !existingEmails.has(contact.email.toLowerCase())
      )
      .slice(0, cap);
    if (contacts.length === 0) return 0;

    const companyId = await this.engineRepository.createOneCompany({
      organizationId,
      name: verified?.companyName ?? company.name,
      domain: domain === "" ? null : domain,
      website: domain === "" ? null : `https://${domain}`,
      sector: company.sector,
      size: company.size,
      hq: company.hq,
      creditCode: verified?.creditCode ?? null,
      businessScope: verified?.businessScope ?? null,
      registeredAddress: verified?.registeredAddress ?? null,
      businessStatus: verified?.businessStatus ?? null,
      industry: verified?.industry ?? null,
    });

    let created = 0;
    for (const contact of contacts) {
      if (contact.email !== null) {
        existingEmails.add(contact.email.toLowerCase());
      }
      await this.engineRepository.createOneLead({
        organizationId,
        companyId,
        icpId,
        firstName: contact.firstName,
        lastName: contact.lastName,
        role: contact.role,
        email: contact.email,
        emailStatus: contact.emailStatus,
        linkedinUrl: contact.linkedinUrl,
        instagramUrl: contact.instagramUrl,
        phone: contact.phone,
        channel: contact.channel,
        sourceProvider: contact.provider,
      });
      created += 1;
    }
    return created;
  }

  private async getContacts(
    company: DiscoveredCompany,
    domain: string,
    cap: number
  ): Promise<ReadonlyArray<Contact>> {
    const sourcing = this.sourcing;
    if (sourcing !== null) {
      const emails = await this.tryEnrich(sourcing, domain);
      return emails
        .filter((email) => (email.confidence ?? 0) >= HUNTER_MIN_CONFIDENCE)
        .map((email) => ({
          firstName: email.firstName,
          lastName: email.lastName,
          role: email.role,
          email: email.email,
          emailStatus: "verified" as const,
          linkedinUrl: null,
          instagramUrl: null,
          phone: null,
          channel: "email",
          provider: sourcing.name,
        }));
    }
    const contacts = await this.enrichWithAi(company, domain, cap);
    if (contacts.length > 0) return contacts;
    return [
      {
        firstName: null,
        lastName: null,
        role: "采购 / 技术负责人",
        email: null,
        emailStatus: "none",
        linkedinUrl: null,
        instagramUrl: null,
        phone: null,
        channel: "email",
        provider: "ai",
      },
    ];
  }

  private async enrichWithAi(
    company: DiscoveredCompany,
    domain: string,
    cap: number
  ): Promise<ReadonlyArray<Contact>> {
    try {
      const result = await this.llm.researchStructured({
        prompt: buildEnrichmentPrompt(company, domain, cap, todayLabel()),
        searchQuery: `${company.name} 联系电话 邮箱 联系人`,
        model: agentModel("chasseur"),
        schema: {
          type: "object",
          properties: {
            contacts: {
              type: "array",
              items: {
                type: "object",
                properties: {
                  firstName: { type: "string" },
                  lastName: { type: "string" },
                  role: { type: "string" },
                  email: { type: "string" },
                  linkedinUrl: { type: "string" },
                  instagramUrl: { type: "string" },
                  phone: { type: "string" },
                  sourceUrl: { type: "string" },
                },
                required: ["sourceUrl"],
              },
            },
          },
          required: ["contacts"],
        },
      });
      const parsed = AiEnrichmentSchema.parse(result);
      return parsed.contacts
        .map((contact) =>
          aiContactToContact({
            firstName: contact.firstName,
            lastName: contact.lastName,
            role: contact.role,
            email: contact.email,
            linkedinUrl: contact.linkedinUrl,
            instagramUrl: contact.instagramUrl,
            phone: contact.phone,
          })
        )
        .filter((contact): contact is Contact => contact !== null);
    } catch (error) {
      console.error(
        `[engine:chasseur] AI enrichment failed domain=${domain}: ${errorMessage(error)}`
      );
      return [];
    }
  }

  private async tryEnrich(sourcing: SourcingProvider, domain: string) {
    try {
      return await sourcing.enrichDomain(domain);
    } catch (error) {
      console.error(
        `[engine:chasseur] enrichDomain failed domain=${domain}: ${errorMessage(error)}`
      );
      return [];
    }
  }
}
