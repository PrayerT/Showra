"""Production composition root for canonical CNInfo SourceFetch V2."""

from __future__ import annotations

import hmac
import os
import stat
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from growth_runtime.live_source_locator_keys import LiveSourceLocatorKeyringV1
from providers.cninfo_canonical_loader import (
    LoadedCninfoCanonicalSearchV1,
    load_cninfo_canonical_search_v1,
)
from providers.contracts import DataAuthorizationBasis
from providers.live_source_fetch_contracts import (
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_public_document import OfficialPublicDocumentProvider
from providers.source_fetch_admission_issuer import (
    SourceFetchAdmissionIssuerV1,
    load_source_fetch_admission_issuer_v1,
)

_FETCH_RECEIPT_KEY_ENV = "GROWTH_LIVE_CNINFO_SOURCE_FETCH_RECEIPT_HMAC_KEY"
_TRANSFER_ROOT_ENV = "GROWTH_LIVE_SOURCE_FETCH_TRANSFER_ROOT"
_EXISTING_CNINFO_SECRET_ENVS = (
    "GROWTH_LIVE_CNINFO_LOOKUP_RECEIPT_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_LOCATOR_HMAC_KEY",
    "GROWTH_LIVE_CNINFO_SEARCH_RECEIPT_HMAC_KEY",
)


class CninfoSourceFetchLoaderError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class LoadedCninfoSourceFetchV2:
    search: LoadedCninfoCanonicalSearchV1
    fetch_provider: OfficialPublicDocumentProvider
    admission_issuer: SourceFetchAdmissionIssuerV1
    transfer_root: Path

    @property
    def locator_keyring(self) -> LiveSourceLocatorKeyringV1:
        return self.search.locator_keyring


def _required(environment: Mapping[str, str], name: str) -> str:
    value = environment.get(name, "")
    if not isinstance(value, str) or not value.strip():
        raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_CONFIGURATION_MISSING")
    return value.strip()


def _required_secret(environment: Mapping[str, str], name: str) -> bytes:
    value = _required(environment, name).encode()
    if len(value) < 32:
        raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_SECRET_TOO_SHORT")
    return value


def validate_source_fetch_transfer_root_v1(
    *,
    environment: Mapping[str, str] | None = None,
) -> Path:
    """Validate the durable root without creating a file or directory."""

    source = os.environ if environment is None else environment
    candidate = Path(_required(source, _TRANSFER_ROOT_ENV))
    if (
        not candidate.is_absolute()
        or candidate == Path(candidate.anchor)
        or len(candidate.parts) < 3
    ):
        raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_UNSAFE")
    if candidate.exists() and (
        candidate.is_symlink()
        or not candidate.is_dir()
        or stat.S_IMODE(candidate.stat().st_mode) & 0o077
    ):
        raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_TRANSFER_ROOT_UNSAFE")
    return candidate


@contextmanager
def load_cninfo_canonical_source_fetch_v2(
    *,
    provider_id: str,
    provider_version: str,
    origin_source_id: str,
    response_receipt_key_id: str,
    response_receipt_key_version: str,
    terms_uri: str,
    terms_content_hash: str,
    source_policy_version: str,
    source_policy_hash: str,
    network_policy_hash: str,
    redaction_policy_version: str,
    authorization_basis: DataAuthorizationBasis,
    regions: tuple[str, ...] = ("CN",),
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> Iterator[LoadedCninfoSourceFetchV2]:
    """Load mutually distinct durable keys and the two pinned Providers."""

    source = os.environ if environment is None else environment
    existing_secrets = tuple(
        _required_secret(source, name) for name in _EXISTING_CNINFO_SECRET_ENVS
    )
    fetch_receipt_key = _required_secret(source, _FETCH_RECEIPT_KEY_ENV)
    if any(hmac.compare_digest(fetch_receipt_key, secret) for secret in existing_secrets):
        raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_RECEIPT_KEY_REUSE_FORBIDDEN")
    transfer_root = validate_source_fetch_transfer_root_v1(environment=source)
    handoffs: list[object] = []
    with load_cninfo_canonical_search_v1(
        provider_id=provider_id,
        provider_version=provider_version,
        response_receipt_key_id=response_receipt_key_id,
        response_receipt_key_version=response_receipt_key_version,
        terms_content_hash=terms_content_hash,
        network_policy_hash=network_policy_hash,
        regions=regions,
        locator_handoff_sink=handoffs.extend,
        environment=source,
        transport=transport,
        now=now,
    ) as search:
        issuer = load_source_fetch_admission_issuer_v1(
            environment=source,
            forbidden_secret_material=(
                *existing_secrets,
                fetch_receipt_key,
                search.locator_keyring.encryption_key,
            ),
        )
        if hmac.compare_digest(
            search.locator_keyring.encryption_key,
            fetch_receipt_key,
        ):
            raise CninfoSourceFetchLoaderError("CNINFO_SOURCE_FETCH_RECEIPT_KEY_REUSE_FORBIDDEN")
        with OfficialPublicDocumentProvider(
            provider_id=provider_id,
            provider_version=provider_version,
            origin_source_id=origin_source_id,
            terms_uri=terms_uri,
            terms_content_hash=terms_content_hash,
            source_policy_version=source_policy_version,
            source_policy_hash=source_policy_hash,
            network_policy_version="cninfo-canonical-source-fetch-network-v1",
            network_policy_hash=network_policy_hash,
            policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
            routes=(
                SourceFetchRoutePolicyV2(
                    host="static.cninfo.com.cn",
                    allowed_path_prefixes=("/finalpage/",),
                    allowed_query_keys=(),
                ),
            ),
            receipt_hmac_key=fetch_receipt_key,
            receipt_key_id=response_receipt_key_id,
            receipt_key_version=response_receipt_key_version,
            authorization_basis=authorization_basis,
            redaction_policy_version=redaction_policy_version,
            max_response_bytes=5_000_000,
            max_pdf_pages=200,
            max_projection_pages=60,
            max_sanitized_text_bytes=200_000,
            timeout_seconds=30,
            retention_days=30,
            transport=transport,
            now=now,
        ) as fetch_provider:
            if handoffs:
                raise CninfoSourceFetchLoaderError(
                    "CNINFO_SOURCE_FETCH_LOADER_UNEXPECTED_SEARCH_HANDOFF"
                )
            yield LoadedCninfoSourceFetchV2(
                search=search,
                fetch_provider=fetch_provider,
                admission_issuer=issuer,
                transfer_root=transfer_root,
            )


__all__ = [
    "CninfoSourceFetchLoaderError",
    "LoadedCninfoSourceFetchV2",
    "load_cninfo_canonical_source_fetch_v2",
    "validate_source_fetch_transfer_root_v1",
]
