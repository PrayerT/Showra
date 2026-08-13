export type ShowraGrowthPageContractVersion = "1.0";
export type ShowraControlledPrivatePageContractVersion = "2.0";
export type ShowraGrowthPageExecutionMode = "SANDBOX" | "LIVE";
export type ShowraGrowthPageProviderStatus =
  "GENERATED" | "VALIDATING" | "READY" | "BLOCKED" | "DISABLED" | "EXPIRED" | "FAILED";

/** Public, non-secret discriminator exposed in the frozen Showroom payload. */
export const SHOWRA_GROWTH_PAGE_VARIANT_V1 = "GROWTH_PERSONALIZED_V1" as const;
export const SHOWRA_CONTROLLED_PRIVATE_PAGE_VARIANT_V1 =
  "CONTROLLED_PRIVATE_PAGE_CASE_V1" as const;

/** The only Catalog-rendered Growth template admitted by contract v1. */
export const SHOWRA_GROWTH_PAGE_TEMPLATE_V1 = "sintera-pm-dfm-v1" as const;

export type ShowraGrowthPageVariantV1 =
  | typeof SHOWRA_GROWTH_PAGE_VARIANT_V1
  | typeof SHOWRA_CONTROLLED_PRIVATE_PAGE_VARIANT_V1;
export type ShowraGrowthPageTemplateV1 = typeof SHOWRA_GROWTH_PAGE_TEMPLATE_V1;
export type ShowraControlledPrivatePageAdmissionV1 =
  | "RESEARCH_REVIEW"
  | "EVIDENCE_REVIEW";
export type ShowraControlledPrivatePageUnknownGateV1 =
  | "ACCOUNT_TYPE"
  | "APPLICATION_TECHNICAL_FIT"
  | "EXCLUSION";

export const SHOWRA_GROWTH_PAGE_CTA_INTENTS_V1 = [
  "TECHNICAL_REQUIREMENTS",
  "DRAWING_REVIEW",
  "SAMPLE_REQUEST",
] as const;

export type ShowraGrowthPageCtaIntentV1 =
  (typeof SHOWRA_GROWTH_PAGE_CTA_INTENTS_V1)[number];

export interface ShowraGrowthPageModuleV1 {
  module_key: string;
  heading: string;
  body: string;
  evidence_refs: string[];
}

/**
 * Customer-visible configuration frozen into a Growth-managed Showra page.
 *
 * `evidence_refs` remain part of the signed page material for audit, but are
 * deliberately not presentation fields. The Showroom must never expose those
 * internal references to a buyer.
 */
export interface ShowraGrowthPublicPageConfigurationV1 {
  page_variant: ShowraGrowthPageVariantV1;
  template_version: ShowraGrowthPageTemplateV1;
  eyebrow: string;
  hero_title: string;
  hero_description: string;
  cta_label: string;
  response_promise: string;
  trust_items: string[];
  downloads_allowed: false;
  ai_labels_visible: true;
  admission_class?: ShowraControlledPrivatePageAdmissionV1;
  unknown_gate_codes?: ShowraControlledPrivatePageUnknownGateV1[];
  modules: ShowraGrowthPageModuleV1[];
}

/**
 * Versioned S2S create body for POST /api/v1/catalog/growth-pages.
 *
 * Idempotency-Key is carried in the HTTP header and is deliberately not part of
 * this body. LIVE requests must set scenario_id to null; SANDBOX requests must
 * provide a non-empty scenario_id.
 */
export interface ShowraGrowthPageCreateV1 {
  contract_version: ShowraGrowthPageContractVersion;
  execution_mode: ShowraGrowthPageExecutionMode;
  scenario_id: string | null;
  growth_organization_id: string;
  journey_id: string;
  campaign_id: string;
  product_snapshot_id: string;
  template_version: ShowraGrowthPageTemplateV1;
  approved_claim_refs: string[];
  modules: ShowraGrowthPageModuleV1[];
  logical_operation_id: string;
  action_version: number;
  recipient_name: string;
  recipient_label?: string;
  language?: "zh-CN" | "en";
  cta_intent?: ShowraGrowthPageCtaIntentV1;
  expires_at?: string | null;
}

export interface ShowraGrowthPageVersionV1 {
  page_version_id: string;
  provider_id: "showra-catalog-pages-v1";
  catalog_organization_id: string;
  execution_mode: ShowraGrowthPageExecutionMode;
  journey_id: string;
  status: "GENERATED";
  template_version: ShowraGrowthPageTemplateV1;
  content_hash: string;
  public_access: false;
  controlled_preview_ref: string;
  simulation: boolean;
  created_at: string;
}

/**
 * LIVE-only internal preview subject. It is intentionally separate from the
 * Campaign/Journey contract and carries no buyer-label or delivery authority.
 */
export interface ShowraControlledPrivatePageCreateV1 {
  contract_version: ShowraControlledPrivatePageContractVersion;
  execution_mode: "LIVE";
  scenario_id: null;
  growth_organization_id: string;
  subject_type: "CONTROLLED_PRIVATE_PAGE_CASE";
  subject_id: string;
  subject_version: number;
  subject_content_hash: string;
  authority_ref: string;
  authority_hash: string;
  study_ref: string;
  study_research_scope_hash: string;
  qualification_supplement_ref: string;
  qualification_supplement_hash: string;
  content_plan_artifact_ref: string;
  content_plan_artifact_hash: string;
  content_plan_application_ref: string;
  content_plan_application_hash: string;
  admission_class: ShowraControlledPrivatePageAdmissionV1;
  unknown_gate_codes: ShowraControlledPrivatePageUnknownGateV1[];
  review_intent: "DRAWING_REVIEW";
  application_fit_gate_outcome: "UNKNOWN";
  product_snapshot_id: string;
  template_version: ShowraGrowthPageTemplateV1;
  approved_claim_refs: string[];
  modules: ShowraGrowthPageModuleV1[];
  logical_operation_id: string;
  action_version: number;
  recipient_name: string;
  recipient_label?: string;
  language?: "zh-CN" | "en";
  public_access: false;
  delivery_authorization: "NONE";
  buyer_label_authorization: "NONE";
  customer_side_effects: false;
  interaction_authorization: "NONE";
  expires_at: string;
}

export interface ShowraControlledPrivatePageVersionV1 {
  page_version_id: string;
  provider_id: "showra-catalog-pages-v1";
  catalog_organization_id: string;
  execution_mode: "LIVE";
  subject_type: "CONTROLLED_PRIVATE_PAGE_CASE";
  subject_id: string;
  subject_version: number;
  subject_content_hash: string;
  authority_hash: string;
  study_research_scope_hash: string;
  qualification_supplement_hash: string;
  content_plan_artifact_ref: string;
  content_plan_artifact_hash: string;
  content_plan_application_ref: string;
  content_plan_application_hash: string;
  admission_class: ShowraControlledPrivatePageAdmissionV1;
  unknown_gate_codes: ShowraControlledPrivatePageUnknownGateV1[];
  review_intent: "DRAWING_REVIEW";
  application_fit_gate_outcome: "UNKNOWN";
  status: "GENERATED";
  template_version: ShowraGrowthPageTemplateV1;
  content_hash: string;
  public_access: false;
  controlled_preview_ref: string;
  delivery_authorization: "NONE";
  buyer_label_authorization: "NONE";
  customer_side_effects: false;
  interaction_authorization: "NONE";
  simulation: false;
  created_at: string;
}

export interface ShowraGrowthPublishedPageV1 {
  page_version_id: string;
  provider_id: "showra-catalog-pages-v1";
  catalog_organization_id: string;
  execution_mode: ShowraGrowthPageExecutionMode;
  status: "VALIDATING";
  controlled_preview_ref: string;
  public_access: false;
  published_at: string;
  simulation: boolean;
  content_hash: string;
}

export interface ShowraGrowthPageValidationV1 {
  page_version_id: string;
  provider_id: "showra-catalog-pages-v1";
  catalog_organization_id: string;
  execution_mode: ShowraGrowthPageExecutionMode;
  status: Exclude<ShowraGrowthPageProviderStatus, "GENERATED" | "VALIDATING">;
  reachable: boolean;
  public_access: false;
  controlled_preview_ref: string;
  simulation: boolean;
  reason_codes: string[];
  validated_at: string;
  content_hash: string;
}

/** Required body for publish, validate and disable lifecycle operations. */
export interface ShowraGrowthPageBoundOperationV1 {
  catalog_organization_id: string;
  execution_mode: ShowraGrowthPageExecutionMode;
}

export interface ShowraGrowthPageDisableV1 extends ShowraGrowthPageBoundOperationV1 {
  reason: string;
}
