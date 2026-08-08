import hashlib
import json
import re
from collections.abc import Mapping

from rest_framework.exceptions import ParseError

from .exceptions import GrowthPreconditionFailed

IDEMPOTENCY_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def require_idempotency_key(request) -> str:
    key = request.headers.get("Idempotency-Key", "").strip()
    if not key:
        raise ParseError("缺少 Idempotency-Key。", code="idempotency_key_required")
    if not IDEMPOTENCY_KEY_PATTERN.fullmatch(key):
        raise ParseError(
            "Idempotency-Key 格式无效。",
            code="idempotency_key_invalid",
        )
    return key


def canonical_request_hash(*, operation: str, payload: Mapping | list | None) -> str:
    encoded = json.dumps(
        {"operation": operation, "payload": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def require_if_match_version(request) -> int:
    raw_value = request.headers.get("If-Match", "").strip()
    if not raw_value:
        raise GrowthPreconditionFailed(
            "修改草稿必须提供 If-Match 版本。",
            code="if_match_required",
        )
    if raw_value.startswith("W/"):
        raw_value = raw_value[2:]
    raw_value = raw_value.strip('"')
    try:
        version = int(raw_value)
    except ValueError as exc:
        raise GrowthPreconditionFailed(
            "If-Match 必须是整数版本。",
            code="if_match_invalid",
        ) from exc
    if version < 1:
        raise GrowthPreconditionFailed(
            "If-Match 必须是正整数版本。",
            code="if_match_invalid",
        )
    return version
