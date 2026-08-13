from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from providers.live_source_fetch_contracts import (
    LiveSourceFetchProviderV2,
    SourceFetchRequestV2,
    SourceFetchRoutePolicyV2,
    SourcePolicyState,
)
from providers.official_public_document import OfficialPublicDocumentProvider
from providers.registry import ProviderRegistryError
from tests.test_live_shadow_provider_registry import (
    HASH_A,
    HASH_B,
    ReadOnlyLiveSearch,
    _registry,
    _source_fetch_admission,
)
from tests.test_official_public_document_provider import _pdf


def _provider(handler) -> OfficialPublicDocumentProvider:
    return OfficialPublicDocumentProvider(
        provider_id="approved-live-search-v1",
        provider_version="v1",
        origin_source_id="official-procurement",
        terms_uri="https://docs.example.com/terms/",
        terms_content_hash=HASH_A,
        source_policy_version="official-procurement-v1",
        source_policy_hash=HASH_A,
        network_policy_version="live-shadow-network-v1",
        network_policy_hash=HASH_B,
        policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
        routes=(
            SourceFetchRoutePolicyV2(
                host="docs.example.com",
                allowed_path_prefixes=("/public/",),
                allowed_query_keys=(),
            ),
        ),
        receipt_hmac_key=b"source-fetch-v2-registry-receipt-key",
        receipt_key_id="approved-live-search-receipt-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: datetime(2026, 8, 7, 1, tzinfo=UTC),
    )


def test_v2_source_fetch_requires_admission_and_seal_then_uses_pinned_gate() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=_pdf(),
        )

    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with _provider(handler) as provider:
        assert isinstance(provider, LiveSourceFetchProviderV2)
        registry.register_live_source_fetch_v2(
            provider,
            admission=_source_fetch_admission(provider),
        )
        with pytest.raises(ProviderRegistryError) as unsealed:
            registry.live_source_fetch_v2(provider.capabilities().provider_id)
        assert unsealed.value.code == "PROVIDER_REGISTRY_NOT_SEALED"

        snapshot = registry.seal()
        resolved = registry.live_source_fetch_v2(provider.capabilities().provider_id)
        request = SourceFetchRequestV2(
            request_id="source-fetch-v2-request",
            fetch_attempt_ref="source-fetch-v2-attempt",
            provider_binding_ref="source-fetch-v2-binding",
            discovery_source_id="approved-discovery-provider",
            origin_source_id="official-procurement",
            source_ref="opaque-source-ref",
            source_ref_document_hash="sha256:" + "d" * 64,
            source_uri="https://docs.example.com/public/report.pdf",
        )
        receipt = resolved.fetch(request)

    assert resolved is not provider
    assert resolved.verify_receipt(receipt) is True
    assert snapshot.source_fetch_policy_set_hash is not None
    assert snapshot.source_fetch_admission_set_hash is not None
    assert snapshot.registrations[-1].capabilities_hash == provider.capabilities().config_hash


def test_v1_resolver_cannot_silently_reinterpret_a_v2_registration() -> None:
    registry = _registry()
    registry.register_live_search(ReadOnlyLiveSearch())
    with _provider(
        lambda _request: httpx.Response(
            200,
            headers={"content-type": "application/pdf"},
            content=_pdf(),
        )
    ) as provider:
        registry.register_live_source_fetch_v2(
            provider,
            admission=_source_fetch_admission(provider),
        )
        registry.seal()
        with pytest.raises(ProviderRegistryError) as caught:
            registry.live_source_fetch(provider.capabilities().provider_id)

    assert caught.value.code == "LIVE_SOURCE_FETCH_CAPABILITIES_INVALID"
