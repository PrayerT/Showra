import type { LlmToolInvocation, LlmToolSpec } from "../llm/types.ts";
import { CatalogClient } from "./client.ts";

export const CATALOG_TOOLS: ReadonlyArray<LlmToolSpec> = [
  {
    name: "list_products",
    description:
      "List the Showra Catalog published product snapshots (产品快照). Each entry has a snapshot_id you can pass to create_product_catalog. Use this to discover what products are available before building a product catalog (图册) for a prospect.",
    inputSchema: {
      type: "object",
      properties: {
        limit: { type: "number", description: "Max products to return (default 20)." },
      },
    },
  },
  {
    name: "create_product_catalog",
    description:
      "Create a customized multi-product catalog (产品图册) for a recipient company. This freezes several Catalog product snapshots into a targeted landing page and returns its controlled-preview URL (/s/<token>). Use it to attach a tailored product catalog to a prospect.",
    inputSchema: {
      type: "object",
      properties: {
        recipientName: { type: "string", description: "The recipient company name (required)." },
        recipientLabel: { type: "string", description: "A short label for the recipient team." },
        titleHint: { type: "string", description: "Optional catalog title." },
        language: { type: "string", description: "zh-CN or en (default zh-CN)." },
        productSnapshotIds: {
          type: "array",
          items: { type: "string" },
          description: "Catalog product snapshot ids to include. If omitted, uses the configured default selection.",
        },
      },
      required: ["recipientName"],
    },
  },
];

export type CatalogToolDeps = Readonly<{
  client: CatalogClient;
  defaultProductSnapshotIds: ReadonlyArray<string>;
  growthOrganizationId: string;
}>;

function formatProducts(products: ReadonlyArray<{ snapshot_id: string; name: string; status: string }>): string {
  if (products.length === 0) return "No published products found.";
  return products
    .map((product) => `${product.snapshot_id} | ${product.name} | ${product.status}`)
    .join("\n");
}

export function createCatalogToolExecutor(
  deps: CatalogToolDeps
): (call: LlmToolInvocation) => Promise<string> {
  return async (call) => {
    if (call.name === "list_products") {
      const limit = typeof call.input.limit === "number" ? call.input.limit : 20;
      const products = await deps.client.listProducts(limit);
      return formatProducts(products);
    }
    if (call.name === "create_product_catalog") {
      const recipientName = typeof call.input.recipientName === "string" ? call.input.recipientName : "";
      if (recipientName === "") return "Error: recipientName is required.";
      const snapshotIds = Array.isArray(call.input.productSnapshotIds)
        ? call.input.productSnapshotIds.filter((id): id is string => typeof id === "string")
        : deps.defaultProductSnapshotIds;
      if (snapshotIds.length === 0) return "Error: no product snapshot ids available.";
      const created = await deps.client.createProductCatalog({
        recipientName,
        recipientLabel: typeof call.input.recipientLabel === "string" ? call.input.recipientLabel : "",
        productSnapshotIds: snapshotIds,
        titleHint: typeof call.input.titleHint === "string" ? call.input.titleHint : "",
        language: call.input.language === "en" ? "en" : "zh-CN",
        growthOrganizationId: deps.growthOrganizationId,
        journeyId: "tanchi-copilot",
        campaignId: "tanchi-copilot",
      });
      return JSON.stringify({
        page_version_id: created.page_version_id,
        status: created.status,
        product_count: created.product_count,
        preview_url: deps.client.absolutePreviewUrl(created.controlled_preview_ref),
      });
    }
    return `Unknown tool: ${call.name}`;
  };
}
