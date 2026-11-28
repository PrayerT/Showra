---
name: showra-mcp-onboarding
description: Connect the Showra MCP server and these skills to an MCP-compatible agent such as Cursor, Claude Desktop, Claude Code, or a custom OpenAI-compatible agent. Use when installing, configuring, or explaining the Showra product-truth tools.
---

# Plug Showra into an agent

Showra exposes warehouse-verified product facts over MCP. The agent runtime stays outside Showra. Growth's own agent stack is unchanged.

## Server

From the repository root, after `seed_accelerator_demo`:

```bash
SHOWRA_MODEL_PROVIDER=mock \
SHOWRA_MCP_ORGANIZATION_SLUG=lumenfilm \
SHOWRA_PUBLIC_ORIGIN=http://localhost:3000 \
uv run --project services/api python services/mcp/server.py
```

The process speaks newline-delimited JSON-RPC on stdin and stdout. Logs go to stderr. `SHOWRA_MODEL_PROVIDER=mock` keeps the Catalog API off DashScope. This server does not call a model.

`SHOWRA_MCP_ORGANIZATION_SLUG` is the supplier tenant. Tool arguments cannot switch organization.

## Tools

| Tool | Use |
| --- | --- |
| `list_verified_products` | Search the catalog. Names appear only when they are quotable. |
| `get_product_fact` | Full fact record. Missing and withheld values are null. Private evidence text is omitted. |
| `get_inventory_snapshot` | Read-only WMS/ERP snapshot with source and timestamp. |
| `get_buyer_showroom_url` | English buyer page or tailored inquiry link. Does not edit the indexed catalog. |
| `request_warehouse_capture` | Log one missing spec for the warehouse. |
| `answer_buyer_spec` | Quote verified specs and refuse the rest in one call. |

Load `showra-buyer-spec-inquiry` and `showra-showroom-share` next to this file so the agent follows the refusal rules.

## Cursor

`.cursor/mcp.json` at the repo root:

```json
{
  "mcpServers": {
    "showra": {
      "command": "uv",
      "args": ["run", "--project", "services/api", "python", "services/mcp/server.py"],
      "env": {
        "SHOWRA_MODEL_PROVIDER": "mock",
        "SHOWRA_MCP_ORGANIZATION_SLUG": "lumenfilm",
        "SHOWRA_PUBLIC_ORIGIN": "http://localhost:3000"
      }
    }
  }
}
```

Put the skill directories on the agent's skill path, or paste their instructions into the agent prompt.

## Claude Desktop

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "showra": {
      "command": "uv",
      "args": [
        "run",
        "--directory",
        "/absolute/path/to/showra",
        "--project",
        "services/api",
        "python",
        "services/mcp/server.py"
      ],
      "env": {
        "SHOWRA_MODEL_PROVIDER": "mock",
        "SHOWRA_MCP_ORGANIZATION_SLUG": "lumenfilm",
        "SHOWRA_PUBLIC_ORIGIN": "http://localhost:3000"
      }
    }
  }
}
```

Use the absolute repository path. Claude Desktop does not inherit your shell `PATH` unless `uv` is on the system path.

## Claude Code and other stdio clients

Any client that launches a local MCP process can use the same command. Point the client's skill or project-instruction loader at `skills/showra-buyer-spec-inquiry/SKILL.md` and `skills/showra-showroom-share/SKILL.md`.

## Hosted agents (OpenAI, custom HTTP agents, Shopify-side agents)

Those hosts often cannot spawn this stdio process themselves. Run the command above beside an MCP stdio-to-HTTP bridge the host already trusts, and register the same six tool names. Do not reimplement the tools in the agent prompt. The refusal behavior lives in the server: unverified values are null before the model sees them.

Shopify admin agents do not gain a native Showra app from this repository. If the Shopify agent can attach an MCP server, attach this one. Otherwise call the same Catalog facts from your own middleware that speaks to `services/mcp/server.py`.

## Check

1. `tools/list` returns the six tools.
2. `answer_buyer_spec` for LumenFilm `LF-ARC-70` quotes visible light transmission and returns null for SHGC, with a capture request id.
3. A second call with the same idempotency key does not create another request.
4. `get_inventory_snapshot` names Foshan WMS and a `source_updated_at`.
5. `get_buyer_showroom_url` returns a URL ending in `?lang=en`.
