import {
  SHOWRA_GROWTH_PAGE_TEMPLATE_V1,
  SHOWRA_GROWTH_PAGE_VARIANT_V1,
} from "@showra/contracts/showra-growth-page";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { PublicPage, PublicProduct } from "./public-api";
import {
  CONTROLLED_PRIVATE_PAGE_VARIANT_V1,
  GrowthLanding,
  allowsPublicInteractionTracking,
  classifyGrowthModuleKey,
  resolveGrowthLanding,
} from "./growth-landing";

const modules = [
  {
    module_key: "customer-opening",
    heading: "面向传动项目的按图评估",
    body: "可能适配贵司场景，建议先确认图纸、公差和工况。",
    evidence_refs: ["claim:opening:internal"],
  },
  {
    module_key: "open-questions",
    heading: "仍需确认",
    body: "图纸版本、目标寿命与年度用量尚待确认。",
    evidence_refs: ["claim:questions:internal"],
  },
  {
    module_key: "technical-facts",
    heading: "已批准技术事实",
    body: "产品事实来自冻结的供应商快照。",
    evidence_refs: ["claim:facts:internal"],
  },
  {
    module_key: "specification-entry",
    heading: "建议下一步",
    body: "提交工况与规格需求，由供应商进一步确认。",
    evidence_refs: ["claim:next:internal"],
  },
];

const product: PublicProduct = {
  id: "product-1",
  name: { value: "粉末冶金内外转子组件", confirmation_status: "confirmed" },
  model_number: { value: "PM-GEROTOR-001", confirmation_status: "confirmed" },
  description: { value: "已批准产品说明", confirmation_status: "confirmed" },
  commercial_terms: {},
  certifications: [],
  selling_points: ["支持按批准图纸进行尺寸评估"],
  attributes: [],
  variants: [],
  assets: [],
};

function growthPage(configurationOverrides: Record<string, unknown> = {}): PublicPage {
  return {
    id: "page-1",
    name: "华东制造 · 粉末冶金内外转子组件",
    type: "TARGETED",
    status: "PUBLISHED",
    language: "zh-CN",
    currency: "CNY",
    tracking_level: "BASIC",
    seo_index: false,
    configuration: {
      page_variant: SHOWRA_GROWTH_PAGE_VARIANT_V1,
      template_version: SHOWRA_GROWTH_PAGE_TEMPLATE_V1,
      eyebrow: "SHOWRA · 已核验产品事实",
      hero_title: modules[0].heading,
      hero_description: modules[0].body,
      cta_label: "提交技术需求",
      response_promise: "提交后由供应商确认技术与商务条件",
      trust_items: ["产品事实来自冻结快照", "对外表述仅来自批准 Claim"],
      downloads_allowed: false,
      ai_labels_visible: true,
      modules,
      ...configurationOverrides,
    },
    expires_at: "2026-08-25T00:00:00Z",
    share_token: "must-not-appear-in-markup",
    recipient: {
      name: "华东制造有限公司",
      label: "技术采购团队",
      expires_at: "2026-08-25T00:00:00Z",
    },
    organization: {
      id: "organization-1",
      name: "SINTERA",
      brand_name: "SINTERA",
      description: "可信粉末冶金产品供应商",
      brand_settings: {},
      contact_settings: {},
    },
    products: [product],
    access: { downloads_allowed: false, ai_labels_visible: true },
  };
}

function controlledPrivatePage(configurationOverrides: Record<string, unknown> = {}): PublicPage {
  const page = growthPage({
    page_variant: CONTROLLED_PRIVATE_PAGE_VARIANT_V1,
    hero_title: "候选产品与图纸评审边界",
    hero_description:
      "候选产品事实来自批准 Claim；应用适配尚未确认，必须复核泵体、介质、图纸与寿命要求。",
    cta_label: "内部预览 · 不可发送",
    response_promise: "仅供内部研究，不构成真实买家判断或联系授权",
    review_intent: "DRAWING_REVIEW",
    application_fit_gate_outcome: "UNKNOWN",
    admission_class: "EVIDENCE_REVIEW",
    unknown_gate_codes: ["ACCOUNT_TYPE", "APPLICATION_TECHNICAL_FIT", "EXCLUSION"],
    unknown_disclosure: "企业账户类型、应用技术适配与排除项均尚未核实。",
    interaction_authorization: "NONE",
    modules: [
      {
        module_key: "research-review",
        heading: "候选产品与图纸评审边界",
        body: "候选产品事实来自批准 Claim；应用适配尚未确认，必须复核泵体、介质、图纸与寿命要求。",
        evidence_refs: ["catalog-evidence:internal-only"],
      },
    ],
    ...configurationOverrides,
  });
  page.recipient = {
    name: "江苏恒立液压股份有限公司",
    label: "",
    expires_at: "2026-08-25T00:00:00Z",
  };
  page.tracking_level = "OFF";
  return page;
}

describe("resolveGrowthLanding", () => {
  it("prefers the explicit variant/template and applies a trust-first module order", () => {
    const result = resolveGrowthLanding(growthPage());

    expect(result.kind).toBe("growth");
    if (result.kind !== "growth") return;
    expect(result.configuration.legacyPayload).toBe(false);
    expect(result.configuration.sourceModuleCount).toBe(modules.length);
    expect(result.configuration.heroModule.moduleKey).toBe("customer-opening");
    expect(result.configuration.modules.map((module) => module.moduleKey)).toEqual([
      "technical-facts",
      "open-questions",
      "specification-entry",
    ]);
  });

  it("keeps a strict compatibility path for an older frozen payload", () => {
    const page = growthPage();
    delete page.configuration.page_variant;
    delete page.configuration.template_version;

    const result = resolveGrowthLanding(page);

    expect(result.kind).toBe("growth");
    if (result.kind !== "growth") return;
    expect(result.configuration.legacyPayload).toBe(true);
    expect(result.configuration.templateVersion).toBe(SHOWRA_GROWTH_PAGE_TEMPLATE_V1);
  });

  it("fails closed for an unsupported template or malformed explicit payload", () => {
    expect(
      resolveGrowthLanding(growthPage({ template_version: "future-unreviewed-template" })),
    ).toEqual({ kind: "unsupported", reason: "unsupported-template" });
    expect(resolveGrowthLanding(growthPage({ template_version: undefined }))).toEqual({
      kind: "unsupported",
      reason: "unsupported-template",
    });
    expect(resolveGrowthLanding(growthPage({ modules: [{ heading: "missing fields" }] }))).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
    expect(resolveGrowthLanding(growthPage({ hero_title: "未绑定到模块的标题" }))).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
    expect(resolveGrowthLanding({ ...growthPage(), seo_index: true })).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
    expect(resolveGrowthLanding({ ...growthPage(), products: [] })).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
  });

  it("never upgrades an unrecognized module key to a fact", () => {
    expect(classifyGrowthModuleKey("experimental-agent-opinion")).toBe("UNKNOWN");
    expect(classifyGrowthModuleKey("product-opinion")).toBe("UNKNOWN");
    expect(classifyGrowthModuleKey("application-fit")).toBe("SUPPORTED_INFERENCE");
    expect(classifyGrowthModuleKey("technical-facts")).toBe("FACT");
    expect(classifyGrowthModuleKey("research-review")).toBe("UNKNOWN");
  });

  it("admits only the exact no-interaction controlled private shape", () => {
    const page = controlledPrivatePage();
    const result = resolveGrowthLanding(page);

    expect(result.kind).toBe("growth");
    if (result.kind !== "growth") return;
    expect(result.configuration.controlledPrivate).toBe(true);
    expect(result.configuration.pageVariant).toBe(CONTROLLED_PRIVATE_PAGE_VARIANT_V1);
    expect(result.configuration.heroModule.boundary).toBe("UNKNOWN");
    expect(result.configuration.admissionClass).toBe("EVIDENCE_REVIEW");
    expect(result.configuration.unknownGateCodes).toEqual([
      "ACCOUNT_TYPE",
      "APPLICATION_TECHNICAL_FIT",
      "EXCLUSION",
    ]);
    expect(allowsPublicInteractionTracking(page)).toBe(false);
    expect(allowsPublicInteractionTracking(page, true)).toBe(false);

    for (const drift of [
      { interaction_authorization: "CONTACT" },
      { review_intent: "SAMPLE_REQUEST" },
      { application_fit_gate_outcome: "PASS" },
      { admission_class: undefined },
      { admission_class: "RESEARCH_REVIEW" },
      { unknown_gate_codes: ["APPLICATION_TECHNICAL_FIT"] },
      { unknown_gate_codes: ["EXCLUSION", "APPLICATION_TECHNICAL_FIT", "ACCOUNT_TYPE"] },
      { unknown_disclosure: "" },
    ]) {
      expect(resolveGrowthLanding(controlledPrivatePage(drift))).toEqual({
        kind: "unsupported",
        reason: "invalid-configuration",
      });
    }
    expect(
      resolveGrowthLanding(
        controlledPrivatePage({ page_variant: "CONTROLLED_PRIVATE_PAGE_CASE_V2" }),
      ),
    ).toEqual({ kind: "unsupported", reason: "unsupported-variant" });

    const trackingDrift = controlledPrivatePage();
    trackingDrift.tracking_level = "BASIC";
    expect(resolveGrowthLanding(trackingDrift)).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
    expect(allowsPublicInteractionTracking(trackingDrift)).toBe(false);

    const labeled = controlledPrivatePage();
    labeled.recipient = { name: "江苏恒立液压股份有限公司", label: "买家" };
    expect(resolveGrowthLanding(labeled)).toEqual({
      kind: "unsupported",
      reason: "invalid-configuration",
    });
  });

  it("allows tracking only for interactive non-preview pages", () => {
    expect(allowsPublicInteractionTracking(growthPage())).toBe(true);
    expect(allowsPublicInteractionTracking(growthPage(), true)).toBe(false);
    expect(allowsPublicInteractionTracking(growthPage({ interaction_authorization: "NONE" }))).toBe(
      false,
    );
  });
});

describe("GrowthLanding", () => {
  it("renders every module once with one CTA and without internal references", () => {
    const page = growthPage({
      content_hash: "sha256:must-not-render",
      gate_code: "DIRECT_PROCUREMENT_CHAIN",
    });
    const result = resolveGrowthLanding(page);
    expect(result.kind).toBe("growth");
    if (result.kind !== "growth") return;

    const markup = renderToStaticMarkup(
      <GrowthLanding
        page={page}
        product={product}
        configuration={result.configuration}
        productVisual={<div aria-label="产品图片" />}
        language="zh-CN"
        onPrimaryAction={vi.fn()}
      />,
    );

    for (const module of modules) {
      expect(markup).toContain(module.heading);
      expect(markup).toContain(module.body);
      for (const reference of module.evidence_refs) expect(markup).not.toContain(reference);
    }
    expect(markup).toContain("已批准事实");
    expect(markup).toContain("适配建议 · 需验证");
    expect(markup).toContain("待确认");
    expect(markup).toContain("不表示收件企业正在采购");
    expect((markup.match(/<button/g) || []).length).toBe(1);
    expect(markup).not.toContain("must-not-appear-in-markup");
    expect(markup).not.toContain("sha256:must-not-render");
    expect(markup).not.toContain("DIRECT_PROCUREMENT_CHAIN");
    expect(markup).not.toContain(SHOWRA_GROWTH_PAGE_TEMPLATE_V1);
  });

  it("renders a controlled preview without any CTA, buyer label, token, or evidence ref", () => {
    const page = controlledPrivatePage();
    const result = resolveGrowthLanding(page);
    expect(result.kind).toBe("growth");
    if (result.kind !== "growth") return;

    const markup = renderToStaticMarkup(
      <GrowthLanding
        page={page}
        product={product}
        configuration={result.configuration}
        productVisual={<div aria-label="产品图片" />}
        language="zh-CN"
        onPrimaryAction={vi.fn()}
      />,
    );

    expect(markup).toContain("企业研究对象：江苏恒立液压股份有限公司");
    expect(markup).toContain("内部研究预览 · 不可发送");
    expect(markup).toContain("没有买家标签、联系、渠道、下载或客户侧动作权限");
    expect(markup).toContain("不构成真实买家判断、采购信号、技术适配结论或联系授权");
    expect(markup).toContain("待确认");
    expect(markup).not.toContain("为 江苏恒立液压股份有限公司 准备");
    expect(markup).not.toContain("catalog-evidence:internal-only");
    expect(markup).not.toContain("must-not-appear-in-markup");
    expect((markup.match(/<button/g) || []).length).toBe(0);
    expect(markup).not.toContain("href=");
  });
});
