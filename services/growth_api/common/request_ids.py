from __future__ import annotations

import hashlib
import re

REQUEST_ID_MAX_LENGTH = 64
_INVALID_REQUEST_ID_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]+")


def bounded_request_id(value: str) -> str:
    """Return one stable, middleware-compatible request ID of at most 64 chars."""

    raw = value.strip()
    if not raw:
        return ""
    normalized = _INVALID_REQUEST_ID_CHARACTERS.sub("-", raw).strip("-._")
    if normalized and len(normalized) <= REQUEST_ID_MAX_LENGTH:
        return normalized
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    prefix = normalized[: REQUEST_ID_MAX_LENGTH - len(digest) - 1].rstrip("-._")
    return f"{prefix}-{digest}" if prefix else digest
