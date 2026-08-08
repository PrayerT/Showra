export type ShowraGrowthPageContractVersion = "1.0";
export type ShowraGrowthPageExecutionMode = "SANDBOX" | "LIVE";
export type ShowraGrowthPageProviderStatus =
  "GENERATED" | "VALIDATING" | "READY" | "BLOCKED" | "DISABLED" | "EXPIRED" | "FAILED";

export interface ShowraGrowthPageModuleV1 {
  module_key: string;
  heading: string;
  body: string;
  evidence_refs: string[];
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
  template_version: string;
  approved_claim_refs: string[];
  modules: ShowraGrowthPageModuleV1[];
  logical_operation_id: string;
  action_version: number;
  recipient_name: string;
  recipient_label?: string;
  language?: "zh-CN" | "en";
  expires_at?: string | null;
}

export interface ShowraGrowthPageVersionV1 {
  page_version_id: string;
  provider_id: "showra-catalog-pages-v1";
  catalog_organization_id: string;
  execution_mode: ShowraGrowthPageExecutionMode;
  journey_id: string;
  status: "GENERATED";
  template_version: string;
  content_hash: string;
  public_access: false;
  controlled_preview_ref: string;
  simulation: boolean;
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
