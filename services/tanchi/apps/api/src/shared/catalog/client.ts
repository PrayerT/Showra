import { issueCatalogServiceToken, type CatalogServiceScopes } from "./auth.ts";

export type CatalogConfig = Readonly<{
  baseUrl: string;
  signingKey: string;
  organizationId: string;
  publicOrigin: string;
}>;

export type CatalogProduct = Readonly<{
  snapshot_id: string;
  product_id: string;
  name: string;
  model_number: string | null;
  status: string;
  category: string | null;
  snapshot_version: number;
}>;

export type CreateProductCatalogInput = Readonly<{
  recipientName: string;
  recipientLabel: string;
  productSnapshotIds: ReadonlyArray<string>;
  titleHint: string;
  language: "zh-CN" | "en";
  growthOrganizationId: string;
  journeyId: string;
  campaignId: string;
}>;

export type CreatedProductCatalog = Readonly<{
  page_version_id: string;
  status: string;
  controlled_preview_ref: string;
  content_hash: string;
  product_count: number;
}>;

function scopedToken(config: CatalogConfig, scopes: ReadonlyArray<CatalogServiceScopes>): string {
  return issueCatalogServiceToken({
    signingKey: config.signingKey,
    organizationId: config.organizationId,
    scopes,
  });
}

export class CatalogClient {
  constructor(private readonly config: CatalogConfig) {}

  private get available(): boolean {
    return this.config.signingKey !== "";
  }

  private async request(
    path: string,
    init: Readonly<{ method?: string; scopes: ReadonlyArray<CatalogServiceScopes>; body?: unknown }>
  ): Promise<Record<string, unknown>> {
    if (!this.available) {
      throw new Error("[catalog] SHOWRA_CATALOG_SERVICE_SIGNING_KEY is not configured");
    }
    const headers: Record<string, string> = {
      Authorization: `Bearer ${scopedToken(this.config, init.scopes)}`,
      "Content-Type": "application/json",
      "X-Forwarded-Proto": "https",
    };
    if (init.method === "POST") {
      headers["Idempotency-Key"] = Bun.randomUUIDv7();
    }
    const response = await fetch(`${this.config.baseUrl}${path}`, {
      method: init.method ?? "GET",
      headers,
      ...(init.body === undefined ? {} : { body: JSON.stringify(init.body) }),
    });
    const text = await response.text();
    if (!response.ok) {
      throw new Error(`[catalog] ${path} → ${response.status}: ${text.slice(0, 300)}`);
    }
    return JSON.parse(text) as Record<string, unknown>;
  }

  async listProducts(limit = 50): Promise<ReadonlyArray<CatalogProduct>> {
    const data = await this.request(`/catalog/product-snapshots?limit=${limit}`, {
      scopes: ["catalog.portfolio.read"],
    });
    const products = data.products;
    if (!Array.isArray(products)) return [];
    return products.map((raw) => {
      const item = raw as Record<string, unknown>;
      return {
        snapshot_id: String(item.snapshot_id ?? ""),
        product_id: String(item.product_id ?? ""),
        name: String(item.name ?? ""),
        model_number: item.model_number === null ? null : String(item.model_number ?? null),
        status: String(item.status ?? ""),
        category: item.category === null ? null : String(item.category),
        snapshot_version: Number(item.snapshot_version ?? 0),
      };
    });
  }

  async createProductCatalog(input: CreateProductCatalogInput): Promise<CreatedProductCatalog> {
    const data = await this.request("/catalog/growth-product-catalogs", {
      method: "POST",
      scopes: ["catalog.growth-pages.write"],
      body: {
        contract_version: "3.0",
        execution_mode: "LIVE",
        growth_organization_id: input.growthOrganizationId,
        journey_id: input.journeyId,
        campaign_id: input.campaignId,
        recipient_name: input.recipientName,
        recipient_label: input.recipientLabel,
        product_snapshot_ids: input.productSnapshotIds,
        title_hint: input.titleHint,
        language: input.language,
      },
    });
    return {
      page_version_id: String(data.page_version_id ?? ""),
      status: String(data.status ?? ""),
      controlled_preview_ref: String(data.controlled_preview_ref ?? ""),
      content_hash: String(data.content_hash ?? ""),
      product_count: Number(data.product_count ?? 0),
    };
  }

  absolutePreviewUrl(controlledPreviewRef: string): string {
    return `${this.config.publicOrigin}${controlledPreviewRef}`;
  }
}
