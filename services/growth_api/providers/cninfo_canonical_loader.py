"""Fail-closed composition root for the canonical CNInfo Search adapter."""

from __future__ import annotations

import hmac
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from growth_runtime.live_source_locator_keys import (
    LiveSourceLocatorKeyringV1,
    load_live_source_locator_keyring_v1,
)

from .cninfo_canonical_search import (
    CninfoCanonicalLocatorHandoffV1,
    CninfoCanonicalSearchProviderV1,
)
from .cninfo_issuer_profile import CninfoIssuerProfileProviderV1
from .official_disclosure_lookup import OfficialDisclosureLookup

_LOOKUP_KEY_ENV = "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY"
_LOCATOR_HMAC_KEY_ENV = "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY"
_SEARCH_RECEIPT_KEY_ENV = "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY"


class CninfoCanonicalLoaderError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class LoadedCninfoCanonicalSearchV1:
    provider: CninfoCanonicalSearchProviderV1
    issuer_profile_provider: CninfoIssuerProfileProviderV1
    locator_keyring: LiveSourceLocatorKeyringV1


def _required_key(environment: Mapping[str, str], name: str) -> bytes:
    value = environment.get(name, "")
    if not isinstance(value, str) or not value:
        raise CninfoCanonicalLoaderError("CNINFO_CANONICAL_SECRET_MISSING")
    encoded = value.encode()
    if len(encoded) < 32:
        raise CninfoCanonicalLoaderError("CNINFO_CANONICAL_SECRET_TOO_SHORT")
    return encoded


@contextmanager
def load_cninfo_canonical_search_v1(
    *,
    provider_id: str,
    provider_version: str,
    response_receipt_key_id: str,
    response_receipt_key_version: str,
    terms_content_hash: str,
    network_policy_hash: str,
    regions: tuple[str, ...] = ("CN",),
    locator_handoff_sink: Callable[[tuple[CninfoCanonicalLocatorHandoffV1, ...]], None],
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> Iterator[LoadedCninfoCanonicalSearchV1]:
    """Load only durable, mutually distinct secrets; never fall back to fixtures."""

    source = os.environ if environment is None else environment
    lookup_key = _required_key(source, _LOOKUP_KEY_ENV)
    locator_hmac_key = _required_key(source, _LOCATOR_HMAC_KEY_ENV)
    search_receipt_key = _required_key(source, _SEARCH_RECEIPT_KEY_ENV)
    keys = (lookup_key, locator_hmac_key, search_receipt_key)
    if any(
        hmac.compare_digest(keys[left], keys[right])
        for left in range(len(keys))
        for right in range(left + 1, len(keys))
    ):
        raise CninfoCanonicalLoaderError("CNINFO_CANONICAL_SECRET_REUSE_FORBIDDEN")
    locator_keyring = load_live_source_locator_keyring_v1(
        environment=source,
        forbidden_secret_material=keys,
    )
    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=lookup_key,
        receipt_key_id="cninfo-official-lookup-key",
        receipt_key_version="v1",
        transport=transport,
        now=now,
    )
    issuer_profile_provider = CninfoIssuerProfileProviderV1(
        receipt_hmac_key=lookup_key,
        receipt_key_id="cninfo-official-lookup-key",
        receipt_key_version="v1",
        transport=transport,
        now=now,
    )
    try:
        provider = CninfoCanonicalSearchProviderV1(
            lookup=lookup,
            source_locator_hmac_key=locator_hmac_key,
            response_receipt_hmac_key=search_receipt_key,
            response_receipt_key_id=response_receipt_key_id,
            response_receipt_key_version=response_receipt_key_version,
            terms_content_hash=terms_content_hash,
            network_policy_hash=network_policy_hash,
            locator_handoff_sink=locator_handoff_sink,
            provider_id=provider_id,
            provider_version=provider_version,
            regions=regions,
        )
        yield LoadedCninfoCanonicalSearchV1(
            provider=provider,
            issuer_profile_provider=issuer_profile_provider,
            locator_keyring=locator_keyring,
        )
    finally:
        issuer_profile_provider.close()
        lookup.close()


__all__ = [
    "CninfoCanonicalLoaderError",
    "LoadedCninfoCanonicalSearchV1",
    "load_cninfo_canonical_search_v1",
]
