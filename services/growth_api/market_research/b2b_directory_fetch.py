"""Public-page fetch for B2B directories (injectable HTTP transport).

The HTTP client is injectable so tests use httpx.MockTransport; production wires
the pinned, allowlisted transport behind the Network gate.  Read-only: no
credentials, no writes, no customer side effects.
"""

from __future__ import annotations

import httpx


def fetch_public_page(client: httpx.Client, url: str) -> str:
    """GET a public page and return its decoded text (read-only)."""
    response = client.get(url)
    response.raise_for_status()
    return response.text


__all__ = ["fetch_public_page"]
