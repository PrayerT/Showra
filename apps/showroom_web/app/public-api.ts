import type { ShowraGrowthPublicPageConfigurationV1 } from "@showra/contracts/showra-growth-page";

export const SERVER_API_BASE =
  process.env.SHOWRA_API_BASE_URL ||
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  "http://127.0.0.1:8000/api/v1";
export function resolveShowroomLanguage(
  explicit: string | undefined,
  pageLanguage: string | undefined,
): "en" | "zh-CN" {
  if (explicit === "en" || explicit === "zh-CN") return explicit;
  return pageLanguage === "en" ? "en" : "zh-CN";
}

export const CLIENT_API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL ||
  (typeof window === "undefined"
    ? "http://127.0.0.1:8000/api/v1"
    : "/api/v1");

export type Fact<T = unknown> = {
  value: T | null;
  confirmation_status: string;
  confidence?: number;
  source_type?: string;
  evidence_ids?: string[];
};
export type PublicProduct = {
  id: string;
  name: Fact<string>;
  model_number: Fact<string>;
  description: Fact<string>;
  commercial_terms: Record<string, unknown>;
  certifications: string[];
  selling_points: string[];
  published_at?: string;
  updated_at?: string;
  attributes: Array<{
    id: string;
    key: string;
    display_name: string;
    value: unknown;
    unit: string;
    confirmation_status: string;
  }>;
  variants: Array<{
    id: string;
    sku: string;
    option_values: Record<string, unknown>;
    moq?: number;
    price?: string;
    currency?: string;
    lead_time_days?: number;
    price_policy?: string;
  }>;
  assets: Array<{
    id: string;
    type: string;
    mime_type: string;
    generated: boolean;
    qa_status: string;
    public_visibility: string;
    width?: number;
    height?: number;
    storage_key?: string;
  }>;
  recipient_override?: Record<string, unknown>;
  localization_status?: {
    requested_language: string;
    resolved_status: "LOCALIZED" | "PARTIAL" | "FALLBACK_DEFAULT" | "FALLBACK_BASE";
    field_sources: Record<string, string>;
    available_languages: string[];
  };
  inventory?: {
    mode: "STATUS_ONLY" | "EXACT_AVAILABLE";
    status: "IN_STOCK" | "LOW_STOCK" | "OUT_OF_STOCK";
    available_quantity?: string;
    source: string;
    source_updated_at: string;
    stale: boolean;
    is_snapshot: boolean;
    allow_inquiry_when_unavailable: boolean;
  } | null;
};
export type PublicPage = {
  id: string;
  name: string;
  type: string;
  status: string;
  public_slug?: string;
  language: string;
  currency: string;
  tracking_level: string;
  seo_index: boolean;
  configuration: Record<string, unknown> & Partial<ShowraGrowthPublicPageConfigurationV1>;
  response_hours?: number;
  expires_at?: string;
  share_token?: string;
  recipient?: { name: string; label: string; expires_at?: string };
  organization: {
    id: string;
    name: string;
    brand_name: string;
    description: string;
    brand_settings: Record<string, unknown>;
    contact_settings: Record<string, unknown>;
  };
  products: PublicProduct[];
  access: { downloads_allowed: boolean; ai_labels_visible: boolean };
  seo?: { available_languages?: string[]; canonical_language?: string };
  page_localization?: {
    requested_language: string;
    source_language: string;
    status: "LOCALIZED" | "FALLBACK_DEFAULT";
  };
};

export async function fetchPublicPage(
  parts: string[],
  password?: string,
  accessToken?: string,
  language?: string,
): Promise<{ page?: PublicPage; state?: string }> {
  const catalogIndex = parts.indexOf("p");
  const shareIndex = parts.indexOf("s");
  const path =
    shareIndex >= 0 && parts[shareIndex + 1]
      ? `/public/share/${parts[shareIndex + 1]}`
      : `/public/catalogs/${catalogIndex >= 0 && parts[catalogIndex + 1] ? parts[catalogIndex + 1] : process.env.SHOWRA_DEFAULT_CATALOG_SLUG || "jiaguang"}`;
  try {
    const headers: Record<string, string> = {
      // Internal Catalog API forces HTTPS via SECURE_SSL_REDIRECT and trusts
      // SECURE_PROXY_SSL_HEADER; mark the trusted podman-network hop secure.
      "X-Forwarded-Proto": "https",
    };
    if (password) headers["X-Page-Password"] = password;
    if (accessToken) headers["X-Page-Access-Token"] = accessToken;
    const query = language ? `?lang=${encodeURIComponent(language)}` : "";
    const response = await fetch(`${SERVER_API_BASE}${path}${query}`, {
      cache: "no-store",
      headers,
    });
    if (response.ok) {
      const payload = (await response.json()) as PublicPage & {
        access_token?: string;
        access_token_expires_in?: number;
      };
      const page = { ...payload };
      delete page.access_token;
      delete page.access_token_expires_in;
      return { page };
    }
    const body = await response.json().catch(() => ({}));
    const upstreamState = String(body.state || "");
    return {
      state: String(
        (["password_required", "invalid_access", "access_expired"].includes(upstreamState)
          ? "password"
          : upstreamState) ||
          (response.status === 401
            ? "password"
            : response.status === 410
              ? "expired"
              : response.status === 423
                ? "paused"
                : "not-found"),
      ),
    };
  } catch {
    return { state: "unavailable" };
  }
}
