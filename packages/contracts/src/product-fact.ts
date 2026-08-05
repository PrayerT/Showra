export type ProductFactContractVersion = "1.0";

export type EpistemicType =
  | "VERIFIED_FACT"
  | "SUPPORTED_INFERENCE"
  | "HYPOTHESIS"
  | "UNKNOWN";

export interface ProductFactValue {
  key: string;
  value: unknown;
  unit?: string | null;
  epistemic_type: EpistemicType;
  evidence_ids: string[];
}

export interface ProductFactProduct {
  product_id: string;
  name: string;
  facts: ProductFactValue[];
}

export interface ProductFactSnapshotV1 {
  contract_version: ProductFactContractVersion;
  supplier_id: string;
  snapshot_id: string;
  generated_at: string;
  products: ProductFactProduct[];
}
