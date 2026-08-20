export type CaptureProfile = "FAST" | "QUALITY";
export type ProductStatus =
  "DRAFT" | "PROCESSING" | "NEEDS_INPUT" | "NEEDS_REVIEW" | "ACTIVE" | "PAUSED" | "ARCHIVED";

export type SourceType = "observed" | "declared" | "inferred" | "confirmed" | "imported";
export type ConfirmationStatus = "unconfirmed" | "confirmed" | "unknown";

export interface FactField<T> {
  value: T | null;
  source_type: SourceType;
  evidence_ids: string[];
  confidence: number;
  confirmation_status: ConfirmationStatus;
}

export type CaptureSessionStatus =
  | "DRAFT"
  | "CAPTURING"
  | "UPLOADING"
  | "PROCESSING"
  | "NEEDS_INPUT"
  | "REVIEW_READY"
  | "COMPLETED"
  | "FAILED"
  | "CANCELED";
export type JobStatus =
  "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED_RETRYABLE" | "FAILED_FINAL" | "CANCELED";
export type InquiryStatus =
  "SUBMITTED" | "ACKNOWLEDGED" | "QUOTING" | "NEGOTIATING" | "WON" | "LOST" | "SPAM";
export type PageStatus = "DRAFT" | "PUBLISHED" | "PAUSED" | "ARCHIVED";

export interface Organization {
  id: string;
  name: string;
  slug: string;
  brand_name: string;
  default_language: string;
  default_currency: string;
  description: string;
  brand_settings: Record<string, unknown>;
  contact_settings: Record<string, unknown>;
  business_defaults: Record<string, unknown>;
  notification_preferences: Record<string, unknown>;
  privacy_settings: Record<string, unknown>;
  role?: string;
}
export interface ProductAttribute {
  id: string;
  key: string;
  display_name: string;
  value: unknown;
  unit: string;
  source_type: SourceType;
  confidence: number;
  confirmation_status: ConfirmationStatus;
  visibility: "PUBLIC" | "PRIVATE";
}
export interface PendingProductAttribute {
  key: string;
  display_name: string;
  value: unknown;
  unit: string;
  source_type: "observed";
  evidence_ids: string[];
  confidence: number;
  confirmation_status: "unconfirmed" | "unknown";
  reason_codes: string[];
}
export interface Product {
  id: string;
  capture_profile: CaptureProfile;
  status: ProductStatus;
  name: FactField<string>;
  model_number: FactField<string>;
  description: FactField<string>;
  selling_points: string[];
  completeness: Record<string, number>;
  commercial_terms: Record<string, unknown>;
  certifications: string[];
  attributes: ProductAttribute[];
  pending_attributes: PendingProductAttribute[];
  variants: Array<Record<string, unknown> & { id: string; sku: string }>;
  assets: Array<
    Record<string, unknown> & {
      id: string;
      type: string;
      qa_status: string;
      generated: boolean;
    }
  >;
  created_at: string;
  updated_at: string;
}
export interface SharePage {
  id: string;
  name: string;
  type: "PUBLIC_CATALOG" | "TARGETED";
  status: PageStatus;
  public_slug?: string;
  language: string;
  currency: string;
  tracking_level: "OFF" | "BASIC" | "DETAILED";
  seo_index: boolean;
  configuration: Record<string, unknown>;
  product_count: number;
  page_products: Array<{
    id: string;
    product: Product;
    position: number;
    is_visible: boolean;
  }>;
  share_links: Array<{
    id: string;
    token: string;
    label: string;
    recipient_name: string;
    access_url: string;
  }>;
  updated_at: string;
}
export interface Inquiry {
  id: string;
  number: string;
  status: InquiryStatus;
  intent_score: number;
  signal_summary: Record<string, unknown>;
  contact: {
    id: string;
    name: string;
    company: string;
    country: string;
    email: string;
    phone: string;
  };
  items: Array<{
    id: string;
    product: Product;
    quantity: number;
    variant_selection: Record<string, unknown>;
    sample_requested: boolean;
  }>;
  notes: Array<{
    id: string;
    body: string;
    author_email: string;
    created_at: string;
  }>;
  destination: string;
  requirements: string;
  trade_terms: string;
  target_delivery?: string;
  created_at: string;
  updated_at: string;
}
export interface GenerationJob {
  id: string;
  logical_task: string;
  status: JobStatus;
  attempt: number;
  max_attempts: number;
  input_payload: Record<string, unknown>;
  output_payload: Record<string, unknown>;
  last_error_code: string;
  created_at: string;
  updated_at: string;
}

export * from "./product-fact";
export * from "./catalog-portfolio";
export * from "./simulation-portfolio";
export * from "./showra-growth-page";
