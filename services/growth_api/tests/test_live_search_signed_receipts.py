from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest

from providers.contracts import ExecutionMode
from providers.live_search_contracts import (
    LiveSearchCapabilitiesV1,
    LiveSearchExecutionRequestV1,
    LiveSearchProviderV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceDocumentV1,
)
from providers.registry import ProviderRegistry, ProviderRegistryError, RegistryPurpose
from tests.test_dashscope_web_search_provider import (
    _execution_request,
    _provider,
    _response,
    _result,
)


@pytest.fixture
def signed_search_page() -> Iterator[
    tuple[LiveSearchProviderV1, LiveSearchExecutionRequestV1, LiveSearchResultPageV1]
]:
    with _provider(lambda _request: _response([_result()])) as provider:
        request = _execution_request(provider)
        yield provider, request, provider.search(request)


def test_real_signed_search_page_verifies(
    signed_search_page: tuple[
        LiveSearchProviderV1, LiveSearchExecutionRequestV1, LiveSearchResultPageV1
    ],
) -> None:
    provider, _request, page = signed_search_page

    assert provider.verify_search_receipt(page) is True


def test_each_signed_search_receipt_field_tamper_fails_verification(
    signed_search_page: tuple[
        LiveSearchProviderV1, LiveSearchExecutionRequestV1, LiveSearchResultPageV1
    ],
) -> None:
    provider, _request, page = signed_search_page
    observation = page.observations[0]
    tampered_observation = observation.model_copy(
        update={"legal_name_hint": "江苏另一工具制造有限公司"}
    )
    tampered_pages = {
        "captured_at": page.model_copy(
            update={"captured_at": page.captured_at + timedelta(seconds=1)}
        ),
        "query_hash": page.model_copy(update={"query_hash": f"sha256:{'1' * 64}"}),
        "request_nonce": page.model_copy(update={"request_nonce": f"sha256:{'2' * 64}"}),
        "search_attempt_ref": page.model_copy(
            update={"search_attempt_ref": "search-attempt:other"}
        ),
        "provider_binding_ref": page.model_copy(
            update={"provider_binding_ref": "search-provider-binding-other"}
        ),
        "observation": page.model_copy(update={"observations": (tampered_observation,)}),
        "provider_receipt_hmac": page.model_copy(
            update={"provider_receipt_hmac": f"hmac-sha256:{'0' * 64}"}
        ),
    }

    for field_name, tampered_page in tampered_pages.items():
        assert provider.verify_search_receipt(tampered_page) is False, field_name


class _WrongHmacSearchProvider:
    def __init__(self, delegate: LiveSearchProviderV1, page: LiveSearchResultPageV1) -> None:
        self._delegate = delegate
        self._page = page.model_copy(update={"provider_receipt_hmac": f"hmac-sha256:{'0' * 64}"})

    def capabilities(self) -> LiveSearchCapabilitiesV1:
        return self._delegate.capabilities()

    def search(self, _request: LiveSearchExecutionRequestV1) -> LiveSearchResultPageV1:
        return self._page

    def verify_search_receipt(self, page: LiveSearchResultPageV1) -> bool:
        return self._delegate.verify_search_receipt(page)

    def fetch(self, source: LiveSearchSourceRefV1) -> LiveSourceDocumentV1:
        return self._delegate.fetch(source)


def test_pinned_registry_rejects_self_consistent_page_with_wrong_hmac(
    signed_search_page: tuple[
        LiveSearchProviderV1, LiveSearchExecutionRequestV1, LiveSearchResultPageV1
    ],
) -> None:
    provider, request, page = signed_search_page
    forged = _WrongHmacSearchProvider(provider, page)
    registry = ProviderRegistry(
        execution_mode=ExecutionMode.LIVE,
        purpose=RegistryPurpose.LIVE_SHADOW_READ_ONLY,
        network_policy_hash=f"sha256:{'b' * 64}",
    )
    registry.register_live_search(forged)
    registry.seal()
    pinned = registry.live_search(forged.capabilities().descriptor.provider_id)

    with pytest.raises(ProviderRegistryError) as caught:
        pinned.search(request)

    assert caught.value.code == "LIVE_SEARCH_RECEIPT_INVALID"
