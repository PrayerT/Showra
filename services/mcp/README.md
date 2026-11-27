# Showra MCP

Stdio MCP server for the Catalog product-truth layer. It answers from confirmed
evidence, read-only WMS/ERP snapshots, and English showroom links. It does not
start the Growth agent runtime and it does not call DashScope.

```bash
SHOWRA_MODEL_PROVIDER=mock \
SHOWRA_MCP_ORGANIZATION_SLUG=lumenfilm \
SHOWRA_PUBLIC_ORIGIN=http://localhost:3000 \
uv run --project services/api python services/mcp/server.py
```

Seed the English demo catalog first with `seed_accelerator_demo`. The walkthrough
is `docs/demo-quickstart-en.md`. Agent instructions live in `skills/`.
