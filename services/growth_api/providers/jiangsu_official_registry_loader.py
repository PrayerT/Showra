"""Fail-closed secret loader for the Jiangsu official-registry Provider."""

from __future__ import annotations

import base64
import binascii
import hmac
import os
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .jiangsu_official_registry import JiangsuOfficialRegistryProviderV1

JIANGSU_REGISTRY_RECEIPT_KEY_ENV = "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY"
JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV = "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID"
JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV = "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION"
_DISTINCT_RAW_SECRET_ENVS = (
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
)
_LOCATOR_ENCRYPTION_KEY_ENV = "GROWTH_LIVE_SOURCE_LOCATOR_ENCRYPTION_KEY_B64"
_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9._:-]{0,127}$")


class JiangsuOfficialRegistryLoaderError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class LoadedJiangsuOfficialRegistryV1:
    provider: JiangsuOfficialRegistryProviderV1
    receipt_key_id: str
    receipt_key_version: str


def _required_identifier(source: Mapping[str, str], name: str) -> str:
    value = source.get(name, "")
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise JiangsuOfficialRegistryLoaderError("JIANGSU_REGISTRY_RECEIPT_KEY_METADATA_INVALID")
    return value


def _load_key(source: Mapping[str, str]) -> bytes:
    value = source.get(JIANGSU_REGISTRY_RECEIPT_KEY_ENV, "")
    if not isinstance(value, str) or not value:
        raise JiangsuOfficialRegistryLoaderError("JIANGSU_REGISTRY_RECEIPT_KEY_MISSING")
    key = value.encode("utf-8")
    if len(key) < 32:
        raise JiangsuOfficialRegistryLoaderError("JIANGSU_REGISTRY_RECEIPT_KEY_TOO_SHORT")
    forbidden: list[bytes] = []
    for name in _DISTINCT_RAW_SECRET_ENVS:
        candidate = source.get(name, "")
        if isinstance(candidate, str) and candidate:
            forbidden.append(candidate.encode("utf-8"))
    locator = source.get(_LOCATOR_ENCRYPTION_KEY_ENV, "")
    if isinstance(locator, str) and locator:
        try:
            decoded = base64.b64decode(locator, validate=True)
        except (binascii.Error, ValueError):
            decoded = b""
        if decoded:
            forbidden.append(decoded)
    if any(hmac.compare_digest(key, candidate) for candidate in forbidden):
        raise JiangsuOfficialRegistryLoaderError("JIANGSU_REGISTRY_RECEIPT_KEY_REUSE_FORBIDDEN")
    return key


@contextmanager
def load_jiangsu_official_registry_v1(
    *,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> Iterator[LoadedJiangsuOfficialRegistryV1]:
    source = os.environ if environment is None else environment
    key = _load_key(source)
    key_id = _required_identifier(source, JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV)
    key_version = _required_identifier(
        source,
        JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV,
    )
    provider = JiangsuOfficialRegistryProviderV1(
        receipt_hmac_key=key,
        receipt_key_id=key_id,
        receipt_key_version=key_version,
        transport=transport,
        now=now,
    )
    try:
        yield LoadedJiangsuOfficialRegistryV1(
            provider=provider,
            receipt_key_id=key_id,
            receipt_key_version=key_version,
        )
    finally:
        provider.close()


__all__ = [
    "JIANGSU_REGISTRY_RECEIPT_KEY_ENV",
    "JIANGSU_REGISTRY_RECEIPT_KEY_ID_ENV",
    "JIANGSU_REGISTRY_RECEIPT_KEY_VERSION_ENV",
    "JiangsuOfficialRegistryLoaderError",
    "LoadedJiangsuOfficialRegistryV1",
    "load_jiangsu_official_registry_v1",
]
