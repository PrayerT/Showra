#!/usr/bin/env python
"""Showra MCP server.

Speaks newline-delimited JSON-RPC on stdin/stdout. Logs go to stderr.
The organization is taken from SHOWRA_MCP_ORGANIZATION_SLUG and is not
overridable by tool arguments.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

API_ROOT = Path(__file__).resolve().parents[2] / "services" / "api"


def main() -> int:
    sys.path.insert(0, str(API_ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("SHOWRA_MODEL_PROVIDER", "mock")
    import django

    django.setup()
    from domains.accounts.models import Organization
    from domains.mcp_surface.protocol import encode_message, handle_message

    slug = os.environ.get("SHOWRA_MCP_ORGANIZATION_SLUG", "").strip()
    organization = Organization.objects.filter(slug=slug).first() if slug else None
    if organization is None:
        print(
            "showra-mcp: set SHOWRA_MCP_ORGANIZATION_SLUG to an existing organization "
            f"(received {slug or 'empty'!r})",
            file=sys.stderr,
        )
        return 2
    print(f"showra-mcp ready organization={organization.slug}", file=sys.stderr)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.buffer.write(
                encode_message(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "Parse error"},
                    }
                )
            )
            sys.stdout.buffer.flush()
            continue
        try:
            response = handle_message(message, organization=organization)
        except Exception:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {"code": -32603, "message": "Internal error"},
            }
        if response is None:
            continue
        sys.stdout.buffer.write(encode_message(response))
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
