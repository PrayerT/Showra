# Showra English demo (90 seconds)

Showra is the verified physical-product truth layer, plus MCP and skills, for AI commerce and supply-chain agents. This local demo shows warehouse-backed specs, a read-only WMS snapshot, an English buyer showroom, and a refusal when a buyer asks for a measurement that has no evidence.

LumenFilm Industrial Supply is a **fictional** Foshan window-film exporter used only as seed data. Do not describe it as a live customer. Verified numbers in the demo exist because the seed wrote evidence rows. Missing numbers were left empty on purpose, including a stored inference (`B1` fire rating, `10` year warranty) that the MCP server must not quote.

No DashScope key is required. The commands below force `SHOWRA_MODEL_PROVIDER=mock`.

## One-time setup

From the repository root, with Python 3.12 and [uv](https://docs.astral.sh/uv/) installed:

```bash
uv sync --project services/api --all-groups
npm install
export SHOWRA_MODEL_PROVIDER=mock
export SHOWRA_CELERY_EAGER=1
export SHOWRA_PUBLIC_ORIGIN=http://localhost:3000
export SHOWRA_MCP_ORGANIZATION_SLUG=lumenfilm
uv run --project services/api python services/api/manage.py migrate
uv run --project services/api python services/api/manage.py seed_accelerator_demo
```

Login if you open the supplier admin later: `founder@lumenfilm.example` / `showra-demo`.

SQLite is used when `SHOWRA_DATABASE_URL` is unset, so Docker is not required for this demo. `SHOWRA_CELERY_EAGER=1` keeps catalog snapshot work in-process, so Redis is not required either. The seed command sets the same eager mode itself.

## Start

Terminal A, Catalog API:

```bash
export SHOWRA_MODEL_PROVIDER=mock
export SHOWRA_CELERY_EAGER=1
cd services/api && uv run uvicorn config.asgi:application --host 127.0.0.1 --port 8000
```

Terminal B, English showroom:

```bash
export SHOWRA_PUBLIC_ORIGIN=http://localhost:3000
npm run dev:showroom
```

Open:

```text
http://localhost:3000/p/lumenfilm?lang=en
```

`?lang=en` sets the document language. The catalog itself is English, so the product names and verified specs are English on that page either way. The human walkthrough uses this indexed catalog. The MCP showroom tool returns a separate non-indexed, token-gated buyer page for the requested product, also with `?lang=en`, and does not add products to `/p/lumenfilm`.

Terminal C, the inquiry the agent would make:

```bash
export SHOWRA_MODEL_PROVIDER=mock
uv run --project services/api python services/api/manage.py mcp_demo_inquiry
```

Optional MCP process (stdio; it waits for a client):

```bash
export SHOWRA_MODEL_PROVIDER=mock
export SHOWRA_MCP_ORGANIZATION_SLUG=lumenfilm
export SHOWRA_PUBLIC_ORIGIN=http://localhost:3000
uv run --project services/api python services/mcp/server.py
```

Cursor, Claude Desktop, and other MCP clients: `skills/showra-mcp-onboarding/SKILL.md`.

## 90-second recording script

0:00–0:15 Open `http://localhost:3000/p/lumenfilm?lang=en`. Say: "Showra is the verified product layer other sales and sourcing agents plug into. This is a fictional cross-border window-film catalog."

0:15–0:35 Open **Architectural Solar-Control Window Film**. Point at visible light transmission **70%**, UV rejection **99%**, and thickness **2.0 mil**. Say these are instrument readings tied to warehouse photos. Point at the photo. MOQ and lead time are supplier-declared, not measured.

0:35–0:50 Say solar heat gain coefficient, fire rating, and unit price are not on the page. "The database even contains an unconfirmed B1 guess. Showra does not publish it."

0:50–1:15 Cut to the `mcp_demo_inquiry` terminal. Read the lines: VLT is quoted with source and evidence; SHGC and fire rating are omitted and a warehouse capture request is logged; price is refused; stock is a Foshan WMS snapshot with a timestamp; the buyer gets an English inquiry URL.

1:15–1:30 Say: "Any MCP agent — Cursor, Claude, a custom OpenAI agent — calls the same tools. Showra does not guess, and it does not replace the WMS."

Re-running `mcp_demo_inquiry` reuses the open capture request instead of creating a second one.

## What the three SKUs are for

| Model | Quote these | Do not invent |
| --- | --- | --- |
| `LF-ARC-70` | VLT 70%, UV rejection 99%, thickness 2.0 mil, 420 available at Foshan WMS | SHGC, fire rating, unit price |
| `LF-AUTO-IR15` | VLT 15%, IR rejection 95%, thickness 1.5 mil, low-stock snapshot | ECE R43 / windshield compliance, warranty years |
| `LF-SAFE-8MIL` | Thickness 8 mil, break strength 180 lb/in, acrylic PSA | GSA blast rating, EN 12600 |

Original photos stay private. The buyer page shows a separate catalog image that points back at the original and does not overwrite it.

## Tests

```bash
cd services/api && uv run pytest tests/test_mcp_surface.py tests/test_accelerator_demo_seed.py
```
