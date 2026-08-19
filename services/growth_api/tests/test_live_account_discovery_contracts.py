from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from providers.contracts import DataAuthorizationBasis, ExecutionMode, canonical_sha256
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
    LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
    LiveAccountDiscoveryCandidateObservationV1,
    LiveAccountDiscoveryExecutionRequestV1,
    LiveAccountDiscoveryResultPageV1,
    LiveAccountDiscoverySourceRefV1,
)
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveSearchCandidateObservationV1,
    LiveSourceAccessMethod,
)

NOW = datetime(2026, 8, 8, 8, 0, tzinfo=UTC)
HASH_A = f"sha256:{'a' * 64}"
HASH_B = f"sha256:{'b' * 64}"
HASH_C = f"sha256:{'c' * 64}"


def _query() -> LiveBuyerEvidenceSearchQueryV1:
    return LiveBuyerEvidenceSearchQueryV1(
        query_id="query-1",
        source_ids=("dashscope-authorized-web-search",),
        geographic_regions=("CN-JS",),
        product_snapshot_ref="product-snapshot-1",
        product_terms=("粉末冶金齿轮",),
        application_terms=("电动工具传动",),
        target_account_type_hypothesis="电动工具 OEM",
        published_after=NOW - timedelta(days=30),
        published_before=NOW + timedelta(days=1),
        page_size=10,
    )


def _source_ref() -> LiveAccountDiscoverySourceRefV1:
    return LiveAccountDiscoverySourceRefV1(
        source_ref="dss1:account-source",
        source_id="dashscope-authorized-web-search",
        document_id="dashaccountdoc:one",
        source_uri="https://www.example.com/",
        source_locator_receipt=f"hmac-sha256:{'d' * 64}",
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        terms_content_hash=HASH_A,
        published_at=None,
        expires_at=None,
        captured_at=NOW,
        search_metadata_hash=HASH_B,
    )


def _observation() -> LiveAccountDiscoveryCandidateObservationV1:
    return LiveAccountDiscoveryCandidateObservationV1(
        candidate_ref="dashaccount:one",
        source_id="dashscope-authorized-web-search",
        legal_name_hint="江苏示例精密制造有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint=None,
        official_domain_hint=None,
        notice_identifier="dashaccountnotice:one",
        notice_title=LIVE_ACCOUNT_DISCOVERY_NOTICE_TITLE,
        buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
        published_at=None,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(_source_ref(),),
        simulation=False,
    )


def _result_page() -> LiveAccountDiscoveryResultPageV1:
    observation = _observation()
    hash_document = {
        "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION,
        "query_id": "query-1",
        "provider_id": "dashscope-web-search-v1",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "observations": [observation.model_dump(mode="json")],
        "next_cursor": None,
        "raw_hit_count": 1,
        "accepted_hit_count": 1,
        "rejected_hit_count": 0,
        "rejection_reason_counts": [],
        "provider_response_hash": HASH_C,
    }
    values = {
        **hash_document,
        "search_attempt_ref": "search-attempt-1",
        "provider_binding_ref": "provider-binding-1",
        "request_nonce": f"sha256:{'e' * 64}",
        "provider_capabilities_hash": f"sha256:{'f' * 64}",
        "query_hash": canonical_sha256(_query()),
        "captured_at": NOW,
        "response_receipt_key_id": "receipt-key",
        "response_receipt_key_version": "v1",
        "execution_mode": ExecutionMode.LIVE,
        "observations": (observation,),
        "rejection_reason_counts": (),
        "result_set_hash": canonical_sha256(hash_document),
    }
    values["provider_receipt_payload_hash"] = canonical_sha256(values)
    values["provider_receipt_hmac"] = f"hmac-sha256:{'1' * 64}"
    return LiveAccountDiscoveryResultPageV1(**values)


def test_evergreen_page_is_only_an_unknown_search_metadata_candidate() -> None:
    observation = _observation()

    assert observation.published_at is None
    assert observation.buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    assert observation.source_refs[0].captured_at == NOW
    assert observation.source_refs[0].evidence_level.value == "SEARCH_METADATA_HINT"
    assert observation.official_domain_hint is None
    assert observation.sanitized_snippet is None

    values = observation.model_dump(mode="python")
    with pytest.raises(ValidationError):
        LiveAccountDiscoveryCandidateObservationV1.model_validate(
            {**values, "buyer_signal_type_hint": LiveBuyerSignalType.PUBLIC_RFQ}
        )
    with pytest.raises(ValidationError, match="extra_forbidden"):
        LiveAccountDiscoveryCandidateObservationV1.model_validate(
            {**values, "delivery_eligible": True}
        )


def test_account_discovery_requires_full_corporate_name_not_only_registration_hint() -> None:
    values = _observation().model_dump(mode="python")

    with pytest.raises(ValidationError):
        LiveAccountDiscoveryCandidateObservationV1.model_validate(
            {**values, "legal_name_hint": None}
        )
    with pytest.raises(ValidationError, match="legal-entity designator"):
        LiveAccountDiscoveryCandidateObservationV1.model_validate(
            {**values, "legal_name_hint": "江苏示例精密制造"}
        )


@pytest.mark.parametrize(
    "source_uri",
    (
        "http://www.example.com/",
        "https://127.0.0.1/",
        "https://metadata.aliyun.com/",
        "https://www.example.com/?email=buyer%40example.com",
    ),
)
def test_account_discovery_source_is_a_safe_public_origin(source_uri: str) -> None:
    values = _source_ref().model_dump(mode="python")

    with pytest.raises(ValidationError):
        LiveAccountDiscoverySourceRefV1.model_validate({**values, "source_uri": source_uri})


def test_account_discovery_source_retains_auditable_public_path() -> None:
    values = _source_ref().model_dump(mode="python")

    source = LiveAccountDiscoverySourceRefV1.model_validate(
        {**values, "source_uri": "https://www.example.com/company/profile"}
    )

    assert source.source_uri == "https://www.example.com/company/profile"


def test_undated_account_discovery_cannot_invent_expiry_or_contact_data() -> None:
    source_values = _source_ref().model_dump(mode="python")
    with pytest.raises(ValidationError, match="cannot carry expires_at"):
        LiveAccountDiscoverySourceRefV1.model_validate(
            {**source_values, "expires_at": NOW + timedelta(days=1)}
        )

    observation_values = _observation().model_dump(mode="python")
    with pytest.raises(ValidationError):
        LiveAccountDiscoveryCandidateObservationV1.model_validate(
            {**observation_values, "legal_name_hint": "联系人 张三 13800138000"}
        )


def test_result_page_and_execution_request_bind_exact_versions_and_hashes() -> None:
    query = _query()
    request = LiveAccountDiscoveryExecutionRequestV1(
        search_attempt_ref="search-attempt-1",
        provider_binding_ref="provider-binding-1",
        request_nonce=f"sha256:{'e' * 64}",
        provider_capabilities_hash=f"sha256:{'f' * 64}",
        query_hash=canonical_sha256(query),
        query=query,
    )
    page = _result_page()

    assert request.contract_version == "live-account-discovery-execution-v1"
    assert page.contract_version == LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION
    with pytest.raises(ValidationError, match="query hash"):
        LiveAccountDiscoveryExecutionRequestV1.model_validate(
            {**request.model_dump(mode="python"), "query_hash": HASH_A}
        )


def test_old_buyer_evidence_v1_still_rejects_missing_publication_time() -> None:
    values = {
        **_observation().model_dump(mode="python"),
        "notice_title": "Public corporate procurement metadata",
    }

    with pytest.raises(ValidationError):
        LiveSearchCandidateObservationV1.model_validate(values)
