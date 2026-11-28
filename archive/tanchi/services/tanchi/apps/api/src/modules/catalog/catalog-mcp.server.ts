import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import {
  CallToolRequestSchema,
  ListToolsRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";
import { env } from "../../env.ts";
import { CatalogClient } from "../../shared/catalog/client.ts";
import { CATALOG_TOOLS, createCatalogToolExecutor } from "../../shared/catalog/tools.ts";

const defaultProductSnapshotIds = (env.SHOWRA_CATALOG_PRODUCT_SNAPSHOT_IDS ?? "")
  .split(",")
  .map((id) => id.trim())
  .filter((id) => id !== "");

const client = new CatalogClient({
  baseUrl: env.SHOWRA_CATALOG_API_BASE_URL,
  signingKey: env.SHOWRA_CATALOG_SERVICE_SIGNING_KEY ?? "",
  organizationId: env.SHOWRA_CATALOG_ORGANIZATION_ID ?? "",
  publicOrigin: env.SHOWRA_PUBLIC_ORIGIN,
});

const execute = createCatalogToolExecutor({
  client,
  defaultProductSnapshotIds,
  growthOrganizationId: "tanchi",
});

const server = new Server(
  { name: "showra-catalog", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

server.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: CATALOG_TOOLS.map((tool) => ({
    name: tool.name,
    description: tool.description,
    inputSchema: tool.inputSchema as Readonly<{
      type: "object";
      properties?: Record<string, unknown>;
    }>,
  })),
}));

server.setRequestHandler(CallToolRequestSchema, async (request) => {
  const output = await execute({
    name: request.params.name,
    input: (request.params.arguments ?? {}) as Record<string, unknown>,
  });
  return { content: [{ type: "text" as const, text: output }] };
});

await server.connect(new StdioServerTransport());
