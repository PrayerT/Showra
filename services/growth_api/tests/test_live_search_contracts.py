from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from providers.contracts import (
    DataAuthorizationBasis,
    ExecutionMode,
    ProviderDescriptor,
    ProviderKind,
    canonical_sha256,
)
from providers.live_search_contracts import (
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    LiveBuyerEvidenceSearchQueryV1,
    LiveBuyerSignalType,
    LiveEvidenceLevel,
    LiveSearchCandidateObservationV1,
    LiveSearchCapabilitiesV1,
    LiveSearchRejectionReasonCountV1,
    LiveSearchResultPageV1,
    LiveSearchSourceRefV1,
    LiveSourceAccessMethod,
    LiveSourceDocumentV1,
    LiveSourcePolicyV1,
)

HASH_A = f"sha256:{'a' * 64}"
HASH_B = f"sha256:{'b' * 64}"
NOW = datetime(2026, 8, 6, 9, 0, tzinfo=UTC)
VALID_CN_USCC = "91310000677833266F"
PHONE_LIKE_UUID_QUERY_ID = "live-search-query:643c1779-7107-435b-8100-b82e2bccb1a3:round:1"


def _policy() -> LiveSourcePolicyV1:
    return LiveSourcePolicyV1(
        source_id="approved-source-1",
        policy_version="source-policy-v1",
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        official_or_authorized_interface=True,
        terms_uri="https://example.test/terms",
        terms_content_hash=HASH_A,
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("personal-contact-enrichment",),
        regions=("CN-JS",),
        languages=("zh-CN",),
        retention_days=30,
        max_requests_per_minute=10,
        max_page_size=20,
        max_response_bytes=100_000,
        requires_login=False,
        requires_captcha=False,
        upstream_may_return_personal_data=True,
        persisted_personal_data=False,
        redaction_policy_version="test-redaction-v1",
        allowed_evidence_levels=(
            LiveEvidenceLevel.SEARCH_METADATA_HINT,
            LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        ),
    )


def _capabilities() -> LiveSearchCapabilitiesV1:
    return LiveSearchCapabilitiesV1(
        descriptor=ProviderDescriptor(
            provider_id="approved-live-search-v1",
            provider_version="adapter-v1",
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(_policy(),),
        supports_fetch=True,
        customer_write_operations=False,
        response_receipt_key_id="test-search-receipt-key",
        response_receipt_key_version="v1",
    )


def _source_ref() -> LiveSearchSourceRefV1:
    return LiveSearchSourceRefV1(
        source_ref="source-ref-1",
        source_id="approved-source-1",
        document_id="notice-1",
        source_uri="https://example.test/",
        source_locator_receipt=f"hmac-sha256:{'c' * 64}",
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        terms_content_hash=HASH_A,
        published_at=NOW,
        expires_at=NOW + timedelta(days=30),
        captured_at=NOW + timedelta(minutes=1),
        search_metadata_hash=HASH_B,
    )


def _candidate() -> LiveSearchCandidateObservationV1:
    return LiveSearchCandidateObservationV1(
        candidate_ref="candidate-1",
        source_id="approved-source-1",
        legal_name_hint="示例工具制造有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint=None,
        official_domain_hint=None,
        notice_identifier="notice-1",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint=LiveBuyerSignalType.PUBLIC_RFQ,
        published_at=NOW,
        expires_at=NOW + timedelta(days=30),
        sanitized_snippet=None,
        source_refs=(_source_ref(),),
        simulation=False,
    )


def test_live_search_contracts_are_closed_frozen_and_observation_only() -> None:
    capabilities = _capabilities()
    schema = LiveBuyerEvidenceSearchQueryV1.model_json_schema()

    assert schema["additionalProperties"] is False
    assert capabilities.descriptor.customer_side_effects is False
    assert capabilities.source_policies[0].persisted_personal_data is False
    discovery_only = LiveSearchCapabilitiesV1.model_validate(
        {**capabilities.model_dump(), "supports_fetch": False}
    )
    assert discovery_only.supports_fetch is False

    with pytest.raises(ValidationError, match="extra_forbidden"):
        LiveBuyerEvidenceSearchQueryV1.model_validate(
            {
                "query_id": "query-1",
                "source_ids": ("approved-source-1",),
                "geographic_regions": ("CN-JS",),
                "product_snapshot_ref": "product-snapshot-1",
                "product_terms": ("粉末冶金齿轮",),
                "application_terms": ("电动工具传动",),
                "target_account_type_hypothesis": "电动工具 OEM",
                "published_after": NOW,
                "published_before": NOW + timedelta(days=1),
                "page_size": 10,
                "unknown": True,
            }
        )


def test_source_policy_requires_explicit_authorization_and_privacy_shape() -> None:
    policy = _policy().model_dump(mode="python")
    policy.pop("authorization_basis")
    policy.pop("upstream_may_return_personal_data")
    policy["returns_personal_data"] = False

    with pytest.raises(ValidationError):
        LiveSourcePolicyV1.model_validate(policy)


def test_search_hint_hash_cannot_be_submitted_as_source_content_hash() -> None:
    source_ref = _source_ref()

    assert source_ref.model_dump(mode="json")["search_metadata_hash"] == HASH_B
    values = source_ref.model_dump(mode="python")
    values["source_content_hash"] = values.pop("search_metadata_hash")
    with pytest.raises(ValidationError):
        LiveSearchSourceRefV1.model_validate(values)


def test_identifiers_and_urls_cannot_hide_personal_data() -> None:
    with pytest.raises(ValidationError, match="personal data"):
        LiveSourcePolicyV1.model_validate(
            {**_policy().model_dump(), "source_id": "phone:010-12345678"}
        )
    with pytest.raises(ValidationError, match="personal data"):
        LiveSourcePolicyV1.model_validate(
            {
                **_policy().model_dump(),
                "terms_uri": "https://example.test/terms?account=buyer%40example.cn",
            }
        )
    with pytest.raises(ValidationError, match="personal data"):
        LiveSearchSourceRefV1.model_validate(
            {**_source_ref().model_dump(), "source_ref": "qq:123456"}
        )
    with pytest.raises(ValidationError, match="personal data"):
        LiveSearchSourceRefV1.model_validate(
            {**_source_ref().model_dump(), "document_id": "010-12345678"}
        )
    with pytest.raises(ValidationError, match="personal data"):
        LiveSearchSourceRefV1.model_validate(
            {
                **_source_ref().model_dump(),
                "document_id": "opaque-aaaaaaaaaaaaaaaaaaaa13800138000bbbbbbbbbbbb",
            }
        )
    with pytest.raises(ValidationError, match="personal data"):
        LiveSearchCandidateObservationV1.model_validate(
            {**_candidate().model_dump(), "candidate_ref": "wechat:wx_test123"}
        )


def test_live_result_page_accounts_for_every_raw_hit_and_hashes_receipt_fields() -> None:
    observation = _candidate()
    rejection_counts = (
        LiveSearchRejectionReasonCountV1(
            reason_code="PUBLISHED_AT_MISSING_OR_INVALID",
            count=1,
        ),
    )
    provider_response_hash = f"sha256:{'c' * 64}"
    hash_document = {
        "contract_version": "live-search-contract-v1",
        "query_id": "query-1",
        "provider_id": "approved-live-search-v1",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "observations": [observation.model_dump(mode="json")],
        "next_cursor": None,
        "raw_hit_count": 2,
        "accepted_hit_count": 1,
        "rejected_hit_count": 1,
        "rejection_reason_counts": [item.model_dump(mode="json") for item in rejection_counts],
        "provider_response_hash": provider_response_hash,
    }
    values = {
        "contract_version": "live-search-contract-v1",
        "query_id": "query-1",
        "provider_id": "approved-live-search-v1",
        "search_attempt_ref": "search-attempt-1",
        "provider_binding_ref": "provider-binding-1",
        "request_nonce": f"sha256:{'d' * 64}",
        "provider_capabilities_hash": f"sha256:{'e' * 64}",
        "query_hash": f"sha256:{'1' * 64}",
        "captured_at": NOW + timedelta(minutes=1),
        "response_receipt_key_id": "test-search-receipt-key",
        "response_receipt_key_version": "v1",
        "execution_mode": ExecutionMode.LIVE,
        "scenario_id": None,
        "observations": (observation,),
        "next_cursor": None,
        "raw_hit_count": 2,
        "accepted_hit_count": 1,
        "rejected_hit_count": 1,
        "rejection_reason_counts": rejection_counts,
        "provider_response_hash": provider_response_hash,
        "result_set_hash": canonical_sha256(hash_document),
    }
    values["provider_receipt_payload_hash"] = canonical_sha256(values)
    values["provider_receipt_hmac"] = f"hmac-sha256:{'f' * 64}"

    page = LiveSearchResultPageV1(**values)
    assert page.raw_hit_count == 2
    with pytest.raises(ValidationError, match="raw_hit_count"):
        LiveSearchResultPageV1.model_validate({**values, "raw_hit_count": 3})
    with pytest.raises(ValidationError, match="reason counts"):
        LiveSearchResultPageV1.model_validate(
            {**values, "rejection_reason_counts": (), "rejected_hit_count": 1}
        )


def test_live_query_cannot_carry_scenario_or_non_live_mode() -> None:
    values = {
        "query_id": "query-1",
        "source_ids": ("approved-source-1",),
        "geographic_regions": ("CN-JS",),
        "product_snapshot_ref": "product-snapshot-1",
        "product_terms": ("粉末冶金齿轮",),
        "application_terms": ("电动工具传动",),
        "target_account_type_hypothesis": "电动工具 OEM",
        "published_after": NOW,
        "published_before": NOW + timedelta(days=1),
        "page_size": 10,
    }

    assert LiveBuyerEvidenceSearchQueryV1.model_validate(values).scenario_id is None
    with pytest.raises(ValidationError):
        LiveBuyerEvidenceSearchQueryV1.model_validate(
            {**values, "execution_mode": "DRY_RUN", "scenario_id": "fixture-1"}
        )


def test_query_dto_exempts_only_canonical_server_owned_uuid_query_ids() -> None:
    values = {
        "query_id": PHONE_LIKE_UUID_QUERY_ID,
        "source_ids": ("approved-source-1",),
        "geographic_regions": ("CN-JS",),
        "product_snapshot_ref": "product-snapshot-1",
        "product_terms": ("粉末冶金齿轮",),
        "application_terms": ("电动工具传动",),
        "target_account_type_hypothesis": "电动工具 OEM",
        "published_after": NOW,
        "published_before": NOW + timedelta(days=1),
        "page_size": 10,
    }

    assert LiveBuyerEvidenceSearchQueryV1.model_validate(values).query_id == (
        PHONE_LIKE_UUID_QUERY_ID
    )
    for invalid in (
        "live-search-query:643C1779-7107-435B-8100-B82E2BCCB1A3:round:1",
        "live-search-query:643c1779-7107-435b-8100-b82e2bccb1a3:round:01",
        "live-search-query:13800138000:round:1",
    ):
        with pytest.raises(ValidationError, match="query_id is not canonical"):
            LiveBuyerEvidenceSearchQueryV1.model_validate({**values, "query_id": invalid})


def test_result_page_uses_the_same_canonical_query_id_validator() -> None:
    observation = _candidate()
    provider_response_hash = f"sha256:{'c' * 64}"
    hash_document = {
        "contract_version": "live-search-contract-v1",
        "query_id": PHONE_LIKE_UUID_QUERY_ID,
        "provider_id": "approved-live-search-v1",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "observations": [observation.model_dump(mode="json")],
        "next_cursor": None,
        "raw_hit_count": 1,
        "accepted_hit_count": 1,
        "rejected_hit_count": 0,
        "rejection_reason_counts": [],
        "provider_response_hash": provider_response_hash,
    }
    values = {
        **hash_document,
        "search_attempt_ref": "search-attempt-1",
        "provider_binding_ref": "provider-binding-1",
        "request_nonce": f"sha256:{'d' * 64}",
        "provider_capabilities_hash": f"sha256:{'e' * 64}",
        "query_hash": f"sha256:{'1' * 64}",
        "captured_at": NOW + timedelta(minutes=1),
        "response_receipt_key_id": "test-search-receipt-key",
        "response_receipt_key_version": "v1",
        "observations": (observation,),
        "rejection_reason_counts": (),
        "result_set_hash": canonical_sha256(hash_document),
    }
    values["provider_receipt_payload_hash"] = canonical_sha256(values)
    values["provider_receipt_hmac"] = f"hmac-sha256:{'f' * 64}"

    assert LiveSearchResultPageV1.model_validate(values).query_id == PHONE_LIKE_UUID_QUERY_ID
    malformed = {
        **values,
        "query_id": "live-search-query:13800138000:round:1",
    }
    malformed_hash_document = {
        **hash_document,
        "query_id": malformed["query_id"],
    }
    malformed["result_set_hash"] = canonical_sha256(malformed_hash_document)
    malformed["provider_receipt_payload_hash"] = canonical_sha256(
        {
            key: value
            for key, value in malformed.items()
            if key not in {"provider_receipt_payload_hash", "provider_receipt_hmac"}
        }
    )
    with pytest.raises(ValidationError, match="query_id is not canonical"):
        LiveSearchResultPageV1.model_validate(malformed)


@pytest.mark.parametrize(
    "field,value",
    (
        ("notice_title", "采购联系人 buyer@example.test"),
        ("sanitized_snippet", "联系电话 13800138000"),
        ("sanitized_snippet", "联系人：张三"),
        ("sanitized_snippet", "项目负责人：李四；监督人：王五"),
        ("sanitized_snippet", "项目负责人李四；监督人王五"),
        ("sanitized_snippet", "负责人：李四；责任人：王五"),
        ("sanitized_snippet", "项目负责人-赵六"),
        ("sanitized_snippet", "采购人代表：钱七；招标人代表 孙八"),
        ("notice_title", "法定代表人：赵六"),
        ("notice_title", "项目电话 010-12345678"),
    ),
)
def test_candidate_observation_rejects_all_source_free_text(field: str, value: str) -> None:
    values = {
        "candidate_ref": "candidate-1",
        "source_id": "approved-source-1",
        "legal_name_hint": "示例工具制造有限公司",
        "jurisdiction_hint": "CN-JS",
        "registration_identifier_hint": None,
        "official_domain_hint": None,
        "notice_identifier": "notice-1",
        "notice_title": LIVE_SEARCH_METADATA_NOTICE_TITLE,
        "buyer_signal_type_hint": LiveBuyerSignalType.PUBLIC_RFQ,
        "published_at": NOW,
        "expires_at": NOW + timedelta(days=30),
        "sanitized_snippet": None,
        "source_refs": (_source_ref(),),
        "simulation": False,
    }

    with pytest.raises(ValidationError):
        LiveSearchCandidateObservationV1.model_validate({**values, field: value})


def test_candidate_is_not_admitted_without_a_legal_entity_identity_hint() -> None:
    with pytest.raises(ValidationError, match="corporate legal name or valid CN USCC"):
        LiveSearchCandidateObservationV1(
            candidate_ref="candidate-1",
            source_id="approved-source-1",
            legal_name_hint=None,
            jurisdiction_hint="CN-JS",
            registration_identifier_hint=None,
            official_domain_hint=None,
            notice_identifier="notice-1",
            notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
            buyer_signal_type_hint=LiveBuyerSignalType.UNKNOWN,
            published_at=NOW,
            expires_at=None,
            sanitized_snippet=None,
            source_refs=(_source_ref(),),
            simulation=False,
        )


@pytest.mark.parametrize(
    "legal_name",
    (
        "苏州示例粉末冶金有限公司",
        "无锡示例精密零件厂",
        "昆山示例专业合作社",
        "江苏示例材料研究院",
        "Acme Powder Metals Inc.",
        "Example Sintered Parts GmbH",
        "Example Components Co., Ltd.",
    ),
)
def test_candidate_accepts_deterministic_corporate_legal_entity_names(
    legal_name: str,
) -> None:
    values = _candidate().model_dump(mode="python")
    values["legal_name_hint"] = legal_name

    assert LiveSearchCandidateObservationV1.model_validate(values).legal_name_hint == legal_name


@pytest.mark.parametrize(
    "legal_name",
    (
        "张三",
        "John Smith",
        "王五项目负责人",
        "Jane Doe purchasing manager",
    ),
)
def test_candidate_rejects_bare_person_or_role_as_legal_name(legal_name: str) -> None:
    values = _candidate().model_dump(mode="python")
    values["legal_name_hint"] = legal_name

    with pytest.raises(ValidationError, match="corporate legal-entity designator"):
        LiveSearchCandidateObservationV1.model_validate(values)


def test_candidate_v1_never_accepts_an_official_domain_hint() -> None:
    values = _candidate().model_dump(mode="python")
    values["official_domain_hint"] = "example-parts.cn"

    with pytest.raises(ValidationError):
        LiveSearchCandidateObservationV1.model_validate(values)


def test_candidate_registration_hint_accepts_only_canonical_valid_cn_uscc() -> None:
    values = _candidate().model_dump(mode="python")
    values["legal_name_hint"] = None
    values["registration_identifier_hint"] = VALID_CN_USCC
    accepted = LiveSearchCandidateObservationV1.model_validate(values)
    assert accepted.registration_identifier_hint == VALID_CN_USCC

    for invalid in ("91320500EXAMPLE01", VALID_CN_USCC.lower(), "张三"):
        with pytest.raises(ValidationError):
            LiveSearchCandidateObservationV1.model_validate(
                {**values, "registration_identifier_hint": invalid}
            )


def test_source_document_requires_sanitized_content_hash_and_zero_contacts() -> None:
    content = "采购粉末冶金齿轮，公告编号 notice-1"
    sanitized_hash = f"sha256:{hashlib.sha256(content.encode()).hexdigest()}"
    document = LiveSourceDocumentV1(
        source_ref="source-ref-1",
        source_id="approved-source-1",
        document_id="notice-1",
        source_uri="https://example.test/notices/1",
        evidence_level=LiveEvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        media_type="text/plain",
        sanitized_content=content,
        source_content_hash=HASH_B,
        sanitized_content_hash=sanitized_hash,
        published_at=NOW,
        expires_at=None,
        captured_at=NOW,
        authorization_basis=DataAuthorizationBasis.AUTHORIZED_COMMERCIAL,
        access_method=LiveSourceAccessMethod.AUTHORIZED_COMMERCIAL_API,
        terms_content_hash=HASH_A,
        persisted_personal_data=False,
        redaction_policy_version="test-redaction-v1",
        removed_contact_count=0,
        simulation=False,
    )

    assert document.sanitized_content_hash == sanitized_hash
    with pytest.raises(ValidationError, match="does not match"):
        LiveSourceDocumentV1.model_validate(
            {**document.model_dump(), "sanitized_content_hash": HASH_A}
        )


def test_source_policy_and_source_urls_fail_closed() -> None:
    with pytest.raises(ValidationError, match="HTTPS"):
        LiveSourcePolicyV1.model_validate(
            {**_policy().model_dump(), "terms_uri": "http://example.test/terms"}
        )
    with pytest.raises(ValidationError):
        LiveSearchCapabilitiesV1.model_validate(
            {
                **_capabilities().model_dump(),
                "descriptor": {
                    **_capabilities().descriptor.model_dump(),
                    "customer_side_effects": True,
                },
            }
        )


def test_public_web_requires_public_corporate_basis() -> None:
    public_web = {
        **_policy().model_dump(),
        "access_method": LiveSourceAccessMethod.PUBLIC_WEB,
        "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
    }
    policy = LiveSourcePolicyV1.model_validate(public_web)
    assert policy.access_method is LiveSourceAccessMethod.PUBLIC_WEB
    assert policy.authorization_basis is DataAuthorizationBasis.PUBLIC_CORPORATE

    with pytest.raises(ValidationError, match="authorization_basis must match access_method"):
        LiveSourcePolicyV1.model_validate(
            {**public_web, "authorization_basis": DataAuthorizationBasis.AUTHORIZED_COMMERCIAL}
        )
