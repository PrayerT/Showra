import {
  SHOWRA_GROWTH_PAGE_TEMPLATE_V1,
  SHOWRA_GROWTH_PAGE_VARIANT_V1,
  type ShowraControlledPrivatePageAdmissionV1,
  type ShowraControlledPrivatePageUnknownGateV1,
  type ShowraGrowthPageTemplateV1,
  type ShowraGrowthPageVariantV1,
} from "@showra/contracts/showra-growth-page";
import { ArrowRight, BadgeCheck, CircleHelp, Info, ShieldCheck } from "lucide-react";
import type { ReactNode } from "react";
import type { PublicPage, PublicProduct } from "./public-api";

export type GrowthModuleBoundary = "FACT" | "SUPPORTED_INFERENCE" | "UNKNOWN" | "NEXT_STEP";

export const CONTROLLED_PRIVATE_PAGE_VARIANT_V1 = "CONTROLLED_PRIVATE_PAGE_CASE_V1" as const;
type SupportedGrowthPageVariant =
  ShowraGrowthPageVariantV1 | typeof CONTROLLED_PRIVATE_PAGE_VARIANT_V1;

export interface GrowthLandingModule {
  moduleKey: string;
  heading: string;
  body: string;
  boundary: GrowthModuleBoundary;
  sourceIndex: number;
}

export interface ResolvedGrowthLandingConfiguration {
  pageVariant: SupportedGrowthPageVariant;
  templateVersion: ShowraGrowthPageTemplateV1;
  controlledPrivate: boolean;
  admissionClass: ShowraControlledPrivatePageAdmissionV1 | null;
  unknownGateCodes: ShowraControlledPrivatePageUnknownGateV1[];
  eyebrow: string;
  heroTitle: string;
  heroDescription: string;
  ctaLabel: string;
  responsePromise: string;
  trustItems: string[];
  heroModule: GrowthLandingModule;
  modules: GrowthLandingModule[];
  sourceModuleCount: number;
  legacyPayload: boolean;
}

export type GrowthLandingResolution =
  | { kind: "growth"; configuration: ResolvedGrowthLandingConfiguration }
  | { kind: "not-growth" }
  | {
      kind: "unsupported";
      reason: "unsupported-variant" | "unsupported-template" | "invalid-configuration";
    };

const boundaryOrder: Record<GrowthModuleBoundary, number> = {
  FACT: 0,
  SUPPORTED_INFERENCE: 1,
  UNKNOWN: 2,
  NEXT_STEP: 3,
};

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const nonEmptyString = (value: unknown): string | null => {
  if (typeof value !== "string") return null;
  const normalized = value.trim();
  return normalized || null;
};

export function allowsPublicInteractionTracking(
  page: PublicPage | undefined,
  previewMode = false,
): boolean {
  if (!page || previewMode || page.tracking_level === "OFF") return false;
  const variant = nonEmptyString(page.configuration.page_variant);
  if (
    variant?.startsWith("CONTROLLED_PRIVATE_") ||
    page.configuration.interaction_authorization === "NONE"
  ) {
    return false;
  }
  return true;
}

const normalizedModuleKey = (value: string) =>
  value.trim().toLowerCase().replaceAll("_", "-").replaceAll(".", "-").replaceAll(":", "-");

const factModuleKeys = new Set([
  "supplier-identity",
  "product-facts",
  "technical-facts",
  "approved-claims",
  "supply-capability",
  "supply-ability",
]);
const inferenceModuleKeys = new Set([
  "customer-opening",
  "scenario",
  "scenario-description",
  "application-fit",
  "fit-boundary",
  "value-proposition",
  "recommended-product",
]);
const unknownModuleKeys = new Set([
  "unknowns",
  "open-questions",
  "questions",
  "questions-to-confirm",
  "pending-confirmation",
  "research-review",
]);
const nextStepModuleKeys = new Set([
  "specification-entry",
  "spec-entry",
  "conversion-action",
  "next-step",
  "sample-request",
  "drawing-entry",
]);

export function classifyGrowthModuleKey(moduleKey: string): GrowthModuleBoundary {
  const key = normalizedModuleKey(moduleKey);
  if (nextStepModuleKeys.has(key)) return "NEXT_STEP";
  if (unknownModuleKeys.has(key)) return "UNKNOWN";
  if (inferenceModuleKeys.has(key)) return "SUPPORTED_INFERENCE";
  if (factModuleKeys.has(key)) return "FACT";
  // Unrecognized modules are never upgraded to customer facts.
  return "UNKNOWN";
}

function parseModules(value: unknown): GrowthLandingModule[] | null {
  if (!Array.isArray(value) || value.length < 1 || value.length > 16) return null;
  const modules: GrowthLandingModule[] = [];
  const seenKeys = new Set<string>();
  for (const [sourceIndex, raw] of value.entries()) {
    const item = asRecord(raw);
    if (!item) return null;
    const moduleKey = nonEmptyString(item.module_key);
    const heading = nonEmptyString(item.heading);
    const body = nonEmptyString(item.body);
    const evidenceRefs = item.evidence_refs;
    if (
      !moduleKey ||
      !heading ||
      !body ||
      seenKeys.has(moduleKey) ||
      !Array.isArray(evidenceRefs) ||
      evidenceRefs.length < 1 ||
      evidenceRefs.some((reference) => !nonEmptyString(reference))
    ) {
      return null;
    }
    seenKeys.add(moduleKey);
    modules.push({
      moduleKey,
      heading,
      body,
      boundary: classifyGrowthModuleKey(moduleKey),
      sourceIndex,
    });
  }
  return modules;
}

const stringList = (value: unknown, limit: number): string[] => {
  if (!Array.isArray(value)) return [];
  const result: string[] = [];
  for (const item of value) {
    const text = nonEmptyString(item);
    if (text && !result.includes(text)) result.push(text);
    if (result.length === limit) break;
  }
  return result;
};

const controlledUnknownGateCodes = (
  admissionClass: unknown,
  value: unknown,
): ShowraControlledPrivatePageUnknownGateV1[] | null => {
  const expected: ShowraControlledPrivatePageUnknownGateV1[] | null =
    admissionClass === "RESEARCH_REVIEW"
      ? ["APPLICATION_TECHNICAL_FIT"]
      : admissionClass === "EVIDENCE_REVIEW"
        ? ["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"]
        : null;
  if (
    !expected ||
    !Array.isArray(value) ||
    value.length !== expected.length ||
    value.some((item, index) => item !== expected[index])
  ) {
    return null;
  }
  return expected;
};

function matchesLegacyGrowthSignature(page: PublicPage, modules: GrowthLandingModule[] | null) {
  const configuration = page.configuration;
  return (
    modules !== null &&
    page.type === "TARGETED" &&
    page.seo_index === false &&
    page.access.downloads_allowed === false &&
    page.access.ai_labels_visible === true &&
    configuration.downloads_allowed === false &&
    configuration.ai_labels_visible === true
  );
}

/**
 * Resolves a frozen Growth landing-page payload without trusting arbitrary
 * configuration fields. New payloads use the explicit variant and template;
 * the strict legacy signature keeps already-created pages readable.
 */
export function resolveGrowthLanding(page: PublicPage): GrowthLandingResolution {
  const configuration = page.configuration;
  const rawVariant = nonEmptyString(configuration.page_variant);
  const modules = parseModules(configuration.modules);
  const explicitGrowthVariant = rawVariant === SHOWRA_GROWTH_PAGE_VARIANT_V1;
  const controlledPrivate = rawVariant === CONTROLLED_PRIVATE_PAGE_VARIANT_V1;
  const admissionClass = controlledPrivate ? nonEmptyString(configuration.admission_class) : null;
  const unknownGateCodes = controlledPrivate
    ? controlledUnknownGateCodes(admissionClass, configuration.unknown_gate_codes)
    : [];

  if (rawVariant?.startsWith("GROWTH_") && !explicitGrowthVariant) {
    return { kind: "unsupported", reason: "unsupported-variant" };
  }
  if (rawVariant?.startsWith("CONTROLLED_PRIVATE_") && !controlledPrivate) {
    return { kind: "unsupported", reason: "unsupported-variant" };
  }
  if (rawVariant && !explicitGrowthVariant && !controlledPrivate) return { kind: "not-growth" };
  const legacyPayload = !rawVariant && matchesLegacyGrowthSignature(page, modules);
  if (!explicitGrowthVariant && !controlledPrivate && !legacyPayload) {
    return { kind: "not-growth" };
  }
  if (
    !modules ||
    page.type !== "TARGETED" ||
    page.seo_index !== false ||
    page.products.length !== 1 ||
    page.access.downloads_allowed !== false ||
    page.access.ai_labels_visible !== true ||
    configuration.downloads_allowed !== false ||
    configuration.ai_labels_visible !== true
  ) {
    return { kind: "unsupported", reason: "invalid-configuration" };
  }
  if (
    controlledPrivate &&
    (page.tracking_level !== "OFF" ||
      configuration.review_intent !== "DRAWING_REVIEW" ||
      configuration.application_fit_gate_outcome !== "UNKNOWN" ||
      configuration.interaction_authorization !== "NONE" ||
      unknownGateCodes === null ||
      !nonEmptyString(configuration.unknown_disclosure) ||
      nonEmptyString(page.recipient?.label))
  ) {
    return { kind: "unsupported", reason: "invalid-configuration" };
  }

  const rawTemplate = nonEmptyString(configuration.template_version);
  if (
    ((explicitGrowthVariant || controlledPrivate) &&
      rawTemplate !== SHOWRA_GROWTH_PAGE_TEMPLATE_V1) ||
    (legacyPayload && rawTemplate && rawTemplate !== SHOWRA_GROWTH_PAGE_TEMPLATE_V1)
  ) {
    return { kind: "unsupported", reason: "unsupported-template" };
  }

  const configuredHeroTitle = nonEmptyString(configuration.hero_title);
  const configuredHeroDescription = nonEmptyString(configuration.hero_description);
  const heroIndex = modules.findIndex(
    (module) => module.heading === configuredHeroTitle && module.body === configuredHeroDescription,
  );
  if ((configuredHeroTitle || configuredHeroDescription) && heroIndex < 0) {
    return { kind: "unsupported", reason: "invalid-configuration" };
  }
  const resolvedHeroIndex = heroIndex >= 0 ? heroIndex : 0;
  const heroModule = modules[resolvedHeroIndex];
  const remainingModules = modules
    .filter((_, index) => index !== resolvedHeroIndex)
    .sort(
      (left, right) =>
        boundaryOrder[left.boundary] - boundaryOrder[right.boundary] ||
        left.sourceIndex - right.sourceIndex,
    );
  const english = page.language === "en";

  return {
    kind: "growth",
    configuration: {
      pageVariant: controlledPrivate
        ? CONTROLLED_PRIVATE_PAGE_VARIANT_V1
        : SHOWRA_GROWTH_PAGE_VARIANT_V1,
      templateVersion: SHOWRA_GROWTH_PAGE_TEMPLATE_V1,
      controlledPrivate,
      admissionClass: controlledPrivate
        ? (admissionClass as ShowraControlledPrivatePageAdmissionV1)
        : null,
      unknownGateCodes: unknownGateCodes || [],
      eyebrow:
        nonEmptyString(configuration.eyebrow) ||
        (english ? "SHOWRA · VERIFIED PRODUCT" : "SHOWRA · 已核验产品事实"),
      heroTitle: configuredHeroTitle || heroModule.heading,
      heroDescription: configuredHeroDescription || heroModule.body,
      ctaLabel:
        nonEmptyString(configuration.cta_label) ||
        (english ? "Discuss your requirements" : "提交技术需求"),
      responsePromise:
        nonEmptyString(configuration.response_promise) ||
        (english
          ? "The supplier will confirm technical and commercial conditions"
          : "提交后由供应商确认技术与商务条件"),
      trustItems: stringList(configuration.trust_items, 4),
      heroModule,
      modules: remainingModules,
      sourceModuleCount: modules.length,
      legacyPayload,
    },
  };
}

const tx = (language: string, zh: string, en: string) => (language === "en" ? en : zh);
const localeFor = (language: string) => (language === "en" ? "en-US" : "zh-CN");
const boundaryClassName = (boundary: GrowthModuleBoundary) =>
  boundary.toLowerCase().replaceAll("_", "-");

function boundaryPresentation(boundary: GrowthModuleBoundary, language: string) {
  if (boundary === "FACT") {
    return {
      label: tx(language, "已批准事实", "Approved fact"),
      icon: <BadgeCheck aria-hidden="true" />,
    };
  }
  if (boundary === "SUPPORTED_INFERENCE") {
    return {
      label: tx(language, "适配建议 · 需验证", "Fit suggestion · verify"),
      icon: <Info aria-hidden="true" />,
    };
  }
  if (boundary === "NEXT_STEP") {
    return {
      label: tx(language, "建议下一步", "Suggested next step"),
      icon: <ArrowRight aria-hidden="true" />,
    };
  }
  return {
    label: tx(language, "待确认", "To be confirmed"),
    icon: <CircleHelp aria-hidden="true" />,
  };
}

const approvedProductFacts = (product: PublicProduct | undefined) => {
  if (!product) return [];
  const values = stringList(product.selling_points, 8);
  const description = nonEmptyString(product.description.value);
  if (!values.length && description && product.description.confirmation_status === "confirmed") {
    values.push(description);
  }
  return values;
};

export function GrowthLanding({
  page,
  product,
  configuration,
  productVisual,
  language,
  onPrimaryAction,
}: {
  page: PublicPage;
  product?: PublicProduct;
  configuration: ResolvedGrowthLandingConfiguration;
  productVisual: ReactNode;
  language: string;
  onPrimaryAction: () => void;
}) {
  const supplier = page.organization.brand_name || page.organization.name;
  const recipient = nonEmptyString(page.recipient?.name);
  const recipientLabel = nonEmptyString(page.recipient?.label);
  const expiresAt = nonEmptyString(page.recipient?.expires_at || page.expires_at);
  const productName = nonEmptyString(product?.name.value);
  const productModel = nonEmptyString(product?.model_number.value);
  const facts = approvedProductFacts(product);
  const heroBoundary = boundaryPresentation(configuration.heroModule.boundary, language);
  const actionHelpId = "growth-landing-action-help";
  const controlledPrivate = configuration.controlledPrivate;

  return (
    <main className="growth-landing">
      <section className="growth-landing-hero" aria-labelledby="growth-landing-title">
        <div className="growth-landing-hero-copy">
          {recipient && (
            <p className="growth-recipient-note">
              <BadgeCheck aria-hidden="true" />
              <span>
                {controlledPrivate
                  ? tx(language, `企业研究对象：${recipient}`, `Research subject: ${recipient}`)
                  : tx(language, `为 ${recipient} 准备`, `Prepared for ${recipient}`)}
                {!controlledPrivate && recipientLabel ? ` · ${recipientLabel}` : ""}
                {expiresAt
                  ? ` · ${tx(language, "有效期至", "Valid until")} ${new Date(
                      expiresAt,
                    ).toLocaleDateString(localeFor(language))}`
                  : ""}
              </span>
            </p>
          )}
          <p className="growth-landing-eyebrow">{configuration.eyebrow}</p>
          <div
            className={`growth-boundary-badge ${boundaryClassName(configuration.heroModule.boundary)}`}
          >
            {heroBoundary.icon}
            <span>{heroBoundary.label}</span>
          </div>
          <h1 id="growth-landing-title">{configuration.heroTitle}</h1>
          <p className="growth-landing-lede">{configuration.heroDescription}</p>
          {controlledPrivate ? (
            <div className="growth-private-preview-status" role="note">
              <ShieldCheck aria-hidden="true" />
              <div>
                <strong>
                  {tx(
                    language,
                    "内部研究预览 · 不可发送",
                    "Internal research preview · no delivery",
                  )}
                </strong>
                <span>
                  {tx(
                    language,
                    "本页没有买家标签、联系、渠道、下载或客户侧动作权限。",
                    "This page grants no buyer label, contact, channel, download, or customer-side action.",
                  )}
                </span>
              </div>
            </div>
          ) : (
            <>
              <button
                type="button"
                className="growth-primary-action"
                onClick={onPrimaryAction}
                aria-describedby={actionHelpId}
              >
                {configuration.ctaLabel}
                <ArrowRight aria-hidden="true" />
              </button>
              <p className="growth-action-help" id={actionHelpId}>
                {configuration.responsePromise}。
                {tx(
                  language,
                  "当前先提交需求；图纸、价格、交期与商务条件由供应商后续确认。",
                  "Submit the request first; drawings, price, lead time, and commercial terms are confirmed with the supplier afterwards.",
                )}
              </p>
            </>
          )}
          {configuration.trustItems.length > 0 && (
            <ul
              className="growth-trust-list"
              aria-label={tx(language, "页面信任依据", "Page trust basis")}
            >
              {configuration.trustItems.map((item) => (
                <li key={item}>
                  <ShieldCheck aria-hidden="true" />
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <aside
          className="growth-landing-visual"
          aria-label={tx(language, "推荐产品图片", "Recommended product image")}
        >
          {productVisual}
          <div className="growth-product-identity">
            <small>{tx(language, "推荐产品", "Recommended product")}</small>
            <strong>
              {productName || tx(language, "产品名称待确认", "Product name to be confirmed")}
            </strong>
            {productModel && <span>{productModel}</span>}
          </div>
        </aside>
      </section>

      <section className="growth-proof-section" aria-labelledby="growth-proof-title">
        <header>
          <p className="growth-section-kicker">{tx(language, "PRODUCT PROOF", "PRODUCT PROOF")}</p>
          <h2 id="growth-proof-title">
            {tx(language, "经批准的产品事实", "Approved product facts")}
          </h2>
          <p>
            {tx(
              language,
              "以下内容来自冻结的产品快照和批准对外使用的 Claim，不包含未经确认的价格、认证或供货承诺。",
              "The following content comes from a frozen product snapshot and approved outbound Claims; it excludes unconfirmed pricing, certifications, or supply commitments.",
            )}
          </p>
        </header>
        {facts.length > 0 ? (
          <ul className="growth-fact-list">
            {facts.map((fact) => (
              <li key={fact}>
                <BadgeCheck aria-hidden="true" />
                <span>{fact}</span>
              </li>
            ))}
          </ul>
        ) : (
          <p className="growth-empty-facts">
            <CircleHelp aria-hidden="true" />
            {tx(
              language,
              "当前没有更多可公开的批准产品事实，请由供应商进一步确认。",
              "No additional approved product facts are available publicly; ask the supplier to confirm.",
            )}
          </p>
        )}
      </section>

      {configuration.modules.length > 0 && (
        <section className="growth-module-section" aria-labelledby="growth-module-title">
          <header>
            <p className="growth-section-kicker">
              {tx(language, "FIT & BOUNDARIES", "FIT & BOUNDARIES")}
            </p>
            <h2 id="growth-module-title">
              {tx(language, "项目适配与待确认项", "Project fit and open questions")}
            </h2>
            <p>
              {tx(
                language,
                "事实、适配建议和未知项分开呈现；适配建议不等于贵司正在采购，也不构成技术承诺。",
                "Facts, fit suggestions, and unknowns are shown separately. A fit suggestion does not mean your company is purchasing and is not a technical commitment.",
              )}
            </p>
          </header>
          <div className="growth-module-list">
            {configuration.modules.map((module) => {
              const presentation = boundaryPresentation(module.boundary, language);
              return (
                <article
                  className={`growth-module-card ${boundaryClassName(module.boundary)}`}
                  key={module.moduleKey}
                >
                  <div className="growth-boundary-badge">
                    {presentation.icon}
                    <span>{presentation.label}</span>
                  </div>
                  <h3>{module.heading}</h3>
                  <p>{module.body}</p>
                </article>
              );
            })}
          </div>
        </section>
      )}

      <section className="growth-confirmation-note" aria-labelledby="growth-confirmation-title">
        <ShieldCheck aria-hidden="true" />
        <div>
          <h2 id="growth-confirmation-title">
            {controlledPrivate
              ? tx(language, "内部研究边界", "Internal research boundary")
              : tx(language, "由供应商确认下一步", "The supplier confirms next steps")}
          </h2>
          <p>
            {configuration.responsePromise}。
            {controlledPrivate
              ? tx(
                  language,
                  "页面仅呈现已批准产品事实与显式未知项，不构成真实买家判断、采购信号、技术适配结论或联系授权。",
                  "The page shows approved product facts and explicit unknowns only; it is not a buyer determination, procurement signal, technical-fit conclusion, or contact authorization.",
                )
              : tx(
                  language,
                  "本页用于技术需求沟通，不表示收件企业正在采购，也不构成报价、库存或交期承诺。",
                  "This page supports technical requirement discussions. It does not indicate that the recipient is purchasing and is not a price, inventory, or lead-time commitment.",
                )}
          </p>
          <small>{supplier} · Showra</small>
        </div>
      </section>
    </main>
  );
}
