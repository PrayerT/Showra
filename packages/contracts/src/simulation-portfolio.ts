import type { CatalogApprovedClaimV1, CatalogCapacityStatus } from "./catalog-portfolio";
import type { ProductFactValue } from "./product-fact";

export type SimulationPortfolioContractVersion = "1.0";

export interface SimulationPortfolioManifestItemV1 {
  ordinal: number;
  catalog_product_id: string;
  catalog_snapshot_id: string;
  catalog_snapshot_version: number;
  index_content_hash: string;
  simulation_override_ref: string | null;
}

export interface SimulationPortfolioManifestV1 {
  contract_version: SimulationPortfolioContractVersion;
  scenario_id: string;
  scenario_version: number;
  catalog_organization_id: string;
  catalog_portfolio_cursor: string;
  seed: number;
  product_count: number;
  products: SimulationPortfolioManifestItemV1[];
  override_bundle_hash: string | null;
  generated_at: string;
  content_hash: string;
}

export interface SimulationProductOverrideV1 {
  contract_version: SimulationPortfolioContractVersion;
  override_id: string;
  scenario_id: string;
  version: number;
  catalog_product_id: string;
  base_catalog_snapshot_id: string;
  base_catalog_snapshot_version: number;
  base_content_hash: string;
  approved_claims: CatalogApprovedClaimV1[] | null;
  applications: ProductFactValue[] | null;
  technical_constraints: ProductFactValue[] | null;
  commercial_constraints: Record<string, unknown> | null;
  capacity_snapshot: ({ status: CatalogCapacityStatus } & Record<string, unknown>) | null;
  certification_snapshot: Record<string, unknown> | null;
  cta_capabilities: string[] | null;
  evidence: Array<{
    evidence_id: string;
    evidence_type: "SIMULATED_USER_DECLARATION" | "SIMULATED_POLICY_ASSUMPTION";
    source_ref: string;
    statement: string;
    content_hash: string;
  }>;
  reason_codes: string[];
  source_refs: string[];
  content_hash: string;
}
