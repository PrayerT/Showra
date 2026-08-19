from __future__ import annotations

import httpx
import pytest

from market_research.models import SearchAttemptStatus, SourceFetchAttempt
from market_research.public_web_source_fetch import (
    PUBLIC_WEB_FETCH_PROVIDER_ID,
    build_public_web_source_fetch_authority,
    execute_public_web_source_fetch,
    routes_from_source_urls,
)
from providers.contracts import DataAuthorizationBasis, canonical_sha256
from providers.errors import LiveProviderError
from providers.live_account_discovery_contracts import (
    LiveAccountDiscoverySourceRefV1,
    LiveSourceAccessMethod,
)
from providers.source_fetch_admission_issuer import SourceFetchAdmissionIssuerV1
from tests.test_market_research_ledger import _organization
from tests.test_source_fetch_ledger import SOURCE_REF, _fetch_graph

pytestmark = pytest.mark.django_db


def _issuer() -> SourceFetchAdmissionIssuerV1:
    return SourceFetchAdmissionIssuerV1(
        issuer_ref="public-web-source-authority",
        issuer_key_id="public-web-source-authority-key",
        issuer_key_version="v1",
        revocation_epoch=1,
        _signing_key=b"public-web-admission-key-at-least-32-bytes",
    )


def _promote_fixture_to_account_discovery_source(*, run, candidate) -> str:
    source_ref = LiveAccountDiscoverySourceRefV1(
        source_ref=SOURCE_REF,
        source_id="official-procurement",
        document_id="company-profile-1",
        source_uri="https://example.com/company/profile",
        source_locator_receipt="hmac-sha256:" + "1" * 64,
        authorization_basis=DataAuthorizationBasis.PUBLIC_CORPORATE,
        access_method=LiveSourceAccessMethod.PUBLIC_WEB,
        terms_content_hash="sha256:" + "a" * 64,
        published_at=None,
        expires_at=None,
        captured_at=run.started_at,
        search_metadata_hash="sha256:" + "b" * 64,
    )
    run.attempts.update(operation_kind="ACCOUNT_DISCOVERY")
    source_ref_documents = [source_ref.model_dump(mode="json")]
    type(candidate).objects.filter(id=candidate.id).update(
        source_ref_documents=source_ref_documents,
        source_ref_set_hash=canonical_sha256({"source_refs": source_ref_documents}),
    )
    candidate.refresh_from_db()
    return source_ref.source_uri


def test_routes_are_frozen_from_safe_public_urls() -> None:
    routes = routes_from_source_urls(
        (
            "https://company.example.com/about/company",
            "https://company.example.com/products/list?page=1",
        )
    )

    assert len(routes) == 1
    assert routes[0].host == "company.example.com"
    assert routes[0].allowed_path_prefixes == ("/about/company", "/products/list")
    assert routes[0].allowed_query_keys == ("page",)


def test_authority_freezes_fetch_registry_binding_and_bounded_database_admission() -> None:
    organization = _organization("public-web-fetch-authority")
    authority = build_public_web_source_fetch_authority(
        organization=organization,
        source_id="whole-web-company-pages",
        source_urls=("https://company.example.com/about/company",),
        receipt_hmac_key=b"public-web-receipt-key-at-least-32-bytes",
        admission_issuer=_issuer(),
        max_source_fetches=3,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="unused",
            )
        ),
    )
    try:
        assert authority.binding.provider_id == PUBLIC_WEB_FETCH_PROVIDER_ID
        assert authority.binding.provider_contract_version == "live-source-fetch-contract-v2"
        assert authority.binding.source_id == "whole-web-company-pages"
        assert authority.binding.supports_fetch is True
        assert authority.binding.customer_side_effects is False
        assert authority.database_admission.operation_scope == "PUBLIC_READ"
        assert authority.database_admission.max_source_fetches == 3
        assert authority.provider_registry.snapshot().source_policy_set_hash is None
        assert authority.provider_registry.snapshot().source_fetch_policy_set_hash is not None
    finally:
        authority.provider.close()


def test_direct_public_html_fetch_persists_redacted_canonical_evidence() -> None:
    organization, _binding, _study, run, candidate, _admission = _fetch_graph(
        "public-web-fetch-success",
        with_admission=False,
    )
    source_uri = _promote_fixture_to_account_discovery_source(run=run, candidate=candidate)
    authority = build_public_web_source_fetch_authority(
        organization=organization,
        source_id="official-procurement",
        source_urls=(source_uri,),
        receipt_hmac_key=b"public-web-receipt-key-at-least-32-bytes",
        admission_issuer=_issuer(),
        max_source_fetches=3,
        terms_content_hash="sha256:" + "a" * 64,
        network_policy_hash=run.study.network_policy_hash,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    "<html><body><h1>示例液压设备有限公司</h1>"
                    "<p>主营液压系统和工业泵，联系电话 13800138000。</p></body></html>"
                ),
            )
        ),
    )
    try:
        evidence = execute_public_web_source_fetch(
            organization=organization,
            candidate=candidate,
            source_ref=SOURCE_REF,
            authority=authority,
        )
    finally:
        authority.provider.close()

    assert evidence.source_uri == "https://example.com/company/profile"
    assert evidence.media_type == "text/html"
    assert evidence.fetch_receipt_verified is True
    assert evidence.personal_data_present is False
    assert evidence.removed_contact_count == 1
    assert "13800138000" not in evidence.sanitized_content
    assert "液压系统" in evidence.sanitized_content
    assert evidence.source_fetch_attempt.customer_side_effects is False


def test_failed_public_html_fetch_is_settled_without_customer_side_effect() -> None:
    organization, _binding, _study, run, candidate, _admission = _fetch_graph(
        "public-web-fetch-failure",
        with_admission=False,
    )
    source_uri = _promote_fixture_to_account_discovery_source(run=run, candidate=candidate)
    authority = build_public_web_source_fetch_authority(
        organization=organization,
        source_id="official-procurement",
        source_urls=(source_uri,),
        receipt_hmac_key=b"public-web-receipt-key-at-least-32-bytes",
        admission_issuer=_issuer(),
        max_source_fetches=1,
        terms_content_hash="sha256:" + "a" * 64,
        network_policy_hash=run.study.network_policy_hash,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                403,
                headers={"content-type": "text/html"},
                text="access denied",
            )
        ),
    )
    try:
        with pytest.raises(LiveProviderError) as exc_info:
            execute_public_web_source_fetch(
                organization=organization,
                candidate=candidate,
                source_ref=SOURCE_REF,
                authority=authority,
            )
        assert exc_info.value.code == "SOURCE_FETCH_LOGIN_OR_AUTH_REQUIRED"
    finally:
        authority.provider.close()

    attempt = SourceFetchAttempt.objects.get(candidate_observation=candidate)
    assert attempt.status == SearchAttemptStatus.FAILED_TERMINAL
    assert attempt.error_code == "PUBLIC_WEB_SOURCE_FETCH_FAILED"
    assert attempt.customer_side_effects is False
