import type { ProductFactValue } from "./product-fact";

export type CatalogPortfolioContractVersion = "1.0";

export type CatalogPublicationStatus = "DRAFT" | "PUBLISHED" | "PAUSED" | "ARCHIVED";

export type CatalogCapacityStatus = "AVAILABLE" | "CONSTRAINED" | "UNAVAILABLE" | "UNKNOWN";

export type CatalogProductEventType =
  | "PRODUCT_PUBLISHED"
  | "PRODUCT_UPDATED"
  | "PRODUCT_ARCHIVED"
  | "PRODUCT_CAPACITY_CHANGED"
  | "PRODUCT_CERTIFICATION_CHANGED";

export interface CatalogClaimSummaryV1 {
  approved_count: number;
  critical_unknown_count: number;
}

export interface CatalogCommercialSummaryV1 {
  allowed_regions: string[];
  moq: number | null;
  lead_time_days: number | null;
  constraints_known: boolean;
}

export interface CatalogAssetSummaryV1 {
  public_qa_passed_image_count: number;
  original_image_count: number;
  page_payload_ready: boolean;
}

export interface CatalogPortfolioProductV1 {
  product_id: string;
  snapshot_id: string;
  snapshot_version: number;
  sequence: number;
  name: string;
  model_number: string | null;
  category: string | null;
  status: CatalogPublicationStatus;
  claim_summary: CatalogClaimSummaryV1;
  commercial_summary: CatalogCommercialSummaryV1;
  capacity_status: CatalogCapacityStatus;
  certification_summary: string[];
  asset_summary: CatalogAssetSummaryV1;
  content_hash: string;
  updated_at: string;
}

export interface CatalogPortfolioIndexV1 {
  contract_version: CatalogPortfolioContractVersion;
  catalog_organization_id: string;
  portfolio_cursor: string;
  indexed_product_count: number;
  products: CatalogPortfolioProductV1[];
  next_cursor: string | null;
  generated_at: string;
}

export interface CatalogEvidenceRefV1 {
  evidence_id: string;
  content_hash: string;
}

export interface CatalogApprovedClaimV1 {
  claim_id: string;
  key: string;
  text: string;
  evidence_ids: string[];
  approval_scope: "OUTBOUND";
}

export interface CatalogProductSnapshotV1 {
  contract_version: CatalogPortfolioContractVersion;
  catalog_organization_id: string;
  catalog_product_id: string;
  snapshot_id: string;
  snapshot_version: number;
  sequence: number;
  publication_status: CatalogPublicationStatus;
  product_name: string;
  model_number: string | null;
  category: string | null;
  facts: ProductFactValue[];
  approved_claims: CatalogApprovedClaimV1[];
  applications: ProductFactValue[];
  technical_constraints: ProductFactValue[];
  commercial_constraints: Record<string, unknown>;
  capacity_snapshot: Record<string, unknown> & {
    status: CatalogCapacityStatus;
  };
  certification_snapshot: Record<string, unknown>;
  asset_summary: CatalogAssetSummaryV1;
  cta_capabilities: string[];
  evidence_refs: CatalogEvidenceRefV1[];
  content_hash: string;
  created_at: string;
}

export interface CatalogEvidenceObjectV1 {
  evidence_id: string;
  evidence_type: string;
  source_asset_id: string | null;
  raw_text: string;
  content_hash: string;
}

export interface CatalogProductEvidenceV1 {
  contract_version: CatalogPortfolioContractVersion;
  catalog_organization_id: string;
  snapshot_id: string;
  product_id: string;
  evidence: CatalogEvidenceObjectV1[];
}

export interface CatalogProductEventV1 {
  contract_version: CatalogPortfolioContractVersion;
  event_id: string;
  event_cursor: number;
  event_type: CatalogProductEventType;
  organization_id: string;
  product_id: string;
  snapshot_id: string;
  snapshot_version: number;
  sequence: number;
  occurred_at: string;
  changed_fields: string[];
  payload: Record<string, unknown>;
}

export interface CatalogProductEventPageV1 {
  contract_version: CatalogPortfolioContractVersion;
  catalog_organization_id: string;
  after_cursor: number;
  last_event_cursor: number;
  events: CatalogProductEventV1[];
  next_cursor: number | null;
  generated_at: string;
}
