from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx

from providers.cninfo_canonical_search import (
    CNINFO_CANONICAL_SOURCE_ID,
    CninfoCanonicalLocatorHandoffV1,
    CninfoCanonicalSearchProviderV1,
)
from providers.cninfo_issuer_profile import (
    CNINFO_ISSUER_PROFILE_ENDPOINT,
    CninfoIssuerProfileProviderV1,
    CninfoIssuerProfileRequestV1,
    cninfo_issuer_profile_candidate_ref_v1,
    cninfo_issuer_profile_target_hash_v1,
    cninfo_issuer_profile_target_ref_v1,
)
from providers.contracts import canonical_sha256
from providers.live_search_contracts import (
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveSearchExecutionRequestV1,
)
from providers.official_disclosure_lookup import OfficialDisclosureLookup

NOW = datetime(2026, 8, 11, 8, 0, tzinfo=UTC)
LOOKUP_KEY = b"cninfo-canonical-search-lookup-key"
LOCATOR_KEY = b"cninfo-canonical-search-locator-key"
SEARCH_RECEIPT_KEY = b"cninfo-canonical-search-receipt-key"
TERMS_HASH = "sha256:" + "1" * 64
NETWORK_POLICY_HASH = "sha256:" + "2" * 64


def _response(*, issuer_name: str) -> bytes:
    announcement_id = "1225000001"
    return json.dumps(
        {
            "totalRecordNum": 1,
            "announcements": [
                {
                    "secCode": "300660",
                    "secName": issuer_name,
                    "orgId": "9900000001",
                    "announcementId": announcement_id,
                    "shortTitle": "2026年向特定对象发行证券募集说明书",
                    "announcementTime": int(NOW.timestamp() * 1000),
                    "adjunctUrl": f"finalpage/2026-08-11/{announcement_id}.PDF",
                    "adjunctType": "PDF",
                }
            ],
        },
        ensure_ascii=False,
    ).encode()


def _request(provider: CninfoCanonicalSearchProviderV1) -> LiveSearchExecutionRequestV1:
    query = LiveBuyerEvidenceSearchQueryV1(
        query_id="cninfo-query-test",
        source_ids=(CNINFO_CANONICAL_SOURCE_ID,),
        geographic_regions=("CN",),
        product_snapshot_ref="product-snapshot:cninfo-test",
        product_terms=("微型电机",),
        application_terms=("园林工具",),
        target_account_type_hypothesis="下游制造企业",
        published_after=NOW - timedelta(days=30),
        published_before=NOW,
        page_size=10,
        cursor=None,
    )
    return LiveSearchExecutionRequestV1(
        search_attempt_ref="search-attempt:cninfo-test",
        provider_binding_ref="provider-binding:cninfo-test",
        request_nonce="sha256:" + "3" * 64,
        provider_capabilities_hash=canonical_sha256(provider.capabilities()),
        query_hash=canonical_sha256(query),
        query=query,
    )


def _provider(
    *,
    issuer_name: str,
    handoffs: list[CninfoCanonicalLocatorHandoffV1],
    regions: tuple[str, ...] = ("CN",),
) -> tuple[OfficialDisclosureLookup, CninfoCanonicalSearchProviderV1]:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "www.cninfo.com.cn"
        assert request.url.params["searchkey"] == "微型电机 园林工具"
        assert request.url.params["sdate"] == "2026-07-12"
        assert request.url.params["edate"] == "2026-08-11"
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=_response(issuer_name=issuer_name),
        )

    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=LOOKUP_KEY,
        receipt_key_id="cninfo-lookup-receipt-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )
    provider = CninfoCanonicalSearchProviderV1(
        lookup=lookup,
        source_locator_hmac_key=LOCATOR_KEY,
        response_receipt_hmac_key=SEARCH_RECEIPT_KEY,
        response_receipt_key_id="cninfo-search-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        network_policy_hash=NETWORK_POLICY_HASH,
        locator_handoff_sink=handoffs.extend,
        regions=regions,
    )
    return lookup, provider


def test_complete_legal_name_maps_to_signed_page_and_process_local_locator() -> None:
    handoffs: list[CninfoCanonicalLocatorHandoffV1] = []
    lookup, provider = _provider(
        issuer_name="江苏雷利电机股份有限公司",
        handoffs=handoffs,
    )
    with lookup:
        page = provider.search(_request(provider))

    assert provider.verify_search_receipt(page) is True
    assert page.accepted_hit_count == 1
    assert page.rejected_hit_count == 0
    assert page.observations[0].legal_name_hint == "江苏雷利电机股份有限公司"
    assert page.observations[0].buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    assert page.observations[0].registration_identifier_hint is None
    assert page.observations[0].official_domain_hint is None
    assert page.observations[0].source_refs[0].source_uri == "https://static.cninfo.com.cn/"
    serialized = page.model_dump_json()
    assert "finalpage" not in serialized
    assert "1225000001.PDF" not in serialized

    assert len(handoffs) == 1
    handoff = handoffs[0]
    assert handoff.candidate_ref == page.observations[0].candidate_ref
    assert handoff.source_ref == page.observations[0].source_refs[0].source_ref
    assert handoff.exact_source_uri.endswith("/1225000001.PDF")
    assert handoff.provider_receipt_payload_hash == page.provider_receipt_payload_hash
    assert handoff.result_set_hash == page.result_set_hash
    assert provider.verify_locator_handoff(handoff) is True
    assert provider.verify_locator_handoff(replace(handoff, security_code="300661")) is False


def test_security_short_name_is_rejected_without_fabricating_legal_identity() -> None:
    handoffs: list[CninfoCanonicalLocatorHandoffV1] = []
    lookup, provider = _provider(issuer_name="江苏雷利", handoffs=handoffs)
    with lookup:
        page = provider.search(_request(provider))

    assert provider.verify_search_receipt(page) is True
    assert page.raw_hit_count == 1
    assert page.accepted_hit_count == 0
    assert page.rejected_hit_count == 1
    assert page.observations == ()
    assert page.rejection_reason_counts[0].reason_code == ("CNINFO_ISSUER_LEGAL_NAME_UNVERIFIED")
    assert handoffs == []


def test_preclaimed_profile_result_maps_short_name_without_granting_registry_facts() -> None:
    handoffs: list[CninfoCanonicalLocatorHandoffV1] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url.copy_with(query=None)) == CNINFO_ISSUER_PROFILE_ENDPOINT:
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "code": 200,
                    "data": {
                        "total": 1,
                        "count": 1,
                        "records": [
                            {
                                "basicInformation": {
                                    "ORGNAME": "江苏恒立液压股份有限公司",
                                    "ASECNAME": "恒立液压",
                                    "ASECCODE": "601100",
                                    "MARKET": "上交所",
                                    "F004V": "江苏省常州市公开注册地址",
                                    "F011V": "www.henglihydraulic.com",
                                    "F032V": "通用设备制造业",
                                    "F006V": "不得进入搜索投影的联系人",
                                }
                            }
                        ],
                    },
                },
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            content=_response(issuer_name="恒立液压")
            .replace(
                b"300660",
                b"601100",
            )
            .replace(b"9900000001", b"9900021530"),
        )

    transport = httpx.MockTransport(handler)
    lookup = OfficialDisclosureLookup(
        receipt_hmac_key=LOOKUP_KEY,
        receipt_key_id="cninfo-lookup-receipt-key",
        receipt_key_version="v1",
        transport=transport,
        now=lambda: NOW,
    )
    search_provider = CninfoCanonicalSearchProviderV1(
        lookup=lookup,
        source_locator_hmac_key=LOCATOR_KEY,
        response_receipt_hmac_key=SEARCH_RECEIPT_KEY,
        response_receipt_key_id="cninfo-search-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        network_policy_hash=NETWORK_POLICY_HASH,
        locator_handoff_sink=handoffs.extend,
    )
    profile_provider = CninfoIssuerProfileProviderV1(
        receipt_hmac_key=LOOKUP_KEY,
        receipt_key_id="cninfo-profile-receipt-key",
        receipt_key_version="v1",
        transport=transport,
        now=lambda: NOW,
    )

    def resolve(request, target):
        return profile_provider.fetch(
            CninfoIssuerProfileRequestV1(
                profile_attempt_ref="cninfo-profile-attempt:test",
                parent_search_attempt_ref=request.search_attempt_ref,
                provider_binding_ref=request.provider_binding_ref,
                target_ref=cninfo_issuer_profile_target_ref_v1(target),
                target_hash=cninfo_issuer_profile_target_hash_v1(target),
                canonical_candidate_ref=cninfo_issuer_profile_candidate_ref_v1(target),
                security_code=target.security_code,
                cninfo_organization_id=target.cninfo_organization_id,
                issuer_name_hint=target.issuer_name_hint,
                geographic_regions=request.query.geographic_regions,
                request_nonce="sha256:" + "4" * 64,
            )
        )

    with lookup, profile_provider:
        page = search_provider.search(
            _request(search_provider),
            issuer_profile_resolver=resolve,
            issuer_profile_receipt_verifier=profile_provider.verify_receipt,
        )

    assert search_provider.verify_search_receipt(page) is True
    assert page.accepted_hit_count == 1
    observation = page.observations[0]
    assert observation.legal_name_hint == "江苏恒立液压股份有限公司"
    assert observation.jurisdiction_hint == "CN-JS"
    assert observation.registration_identifier_hint is None
    assert observation.official_domain_hint is None
    assert observation.buyer_signal_type_hint is LiveBuyerSignalType.UNKNOWN
    assert handoffs[0].issuer_name_hint == observation.legal_name_hint
    assert search_provider.verify_locator_handoff(handoffs[0]) is True
    serialized = page.model_dump_json()
    assert "不得进入搜索投影的联系人" not in serialized
    assert "henglihydraulic.com" not in serialized
