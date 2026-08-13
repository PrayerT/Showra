from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, date, datetime
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import httpx
import pytest
from pydantic import ValidationError

from growth_runtime.live_research_official_batch import (
    LiveResearchOfficialBatchClaimStateV2,
    LiveResearchOfficialBatchExecutionError,
    LiveResearchOfficialBatchExecutionRequestV2,
    LiveResearchOfficialBatchExecutionResultV2,
    LiveResearchOfficialIssuerFetchError,
    LiveResearchOfficialIssuerFetchRequestV2,
    build_live_research_official_batch_discovery_claim_v2,
    execute_live_research_official_batch_v2,
    reduce_live_research_official_batch_claim_v2,
)
from growth_runtime.pilot_official_evidence import PilotOfficialEvidenceBundleV1
from growth_runtime.source_verifier_contracts import (
    SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3,
    SourceVerifierEvidenceIndexV3,
    SourceVerifierEvidenceStatusV3,
    SourceVerifierPredicateEvidenceIndexV3,
    source_verifier_evidence_index_hash_v3,
)
from providers.contracts import canonical_sha256
from providers.official_disclosure_lookup import (
    OfficialDisclosureDiscoveryRequestV1,
    OfficialDisclosureLookup,
)

NOW = datetime(2026, 8, 10, 10, 0, tzinfo=UTC)
RECEIPT_KEY = b"official-disclosure-batch-test-key"
DISCOVERY_REQUEST = OfficialDisclosureDiscoveryRequestV1(
    query_terms=("园艺工具", "采购原材料"),
    date_from=date(2024, 1, 1),
    date_to=NOW.date(),
    max_results=10,
)


def _announcement(
    rank: int,
    *,
    issuer_number: int,
    title: str = "2025年年度报告",
) -> dict[str, object]:
    announcement_id = str(1225000000 + rank)
    return {
        "secCode": f"60{issuer_number:04d}",
        "secName": f"园艺制造{issuer_number}",
        "orgId": f"990000{issuer_number:04d}",
        "announcementId": announcement_id,
        "shortTitle": title,
        "announcementTime": int(NOW.timestamp() * 1000),
        "adjunctUrl": f"finalpage/2026-08-10/{announcement_id}.PDF",
        "adjunctType": "PDF",
    }


def _ten_documents() -> list[dict[str, object]]:
    # Issuers 1 and 2 each retain two document-level lineage entries. The
    # remaining six issuers each contribute one document: 10 docs / 8 keys.
    issuer_numbers = (1, 1, 2, 2, 3, 4, 5, 6, 7, 8)
    return [
        _announcement(
            rank,
            issuer_number=issuer_number,
            title="2025年年度报告" if rank % 2 else "2025年半年度报告",
        )
        for rank, issuer_number in enumerate(issuer_numbers, start=1)
    ]


def _json_response(announcements: list[dict[str, object]]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"content-type": "application/json;charset=UTF-8"},
        content=json.dumps(
            {
                "totalRecordNum": len(announcements),
                "announcements": announcements,
            },
            ensure_ascii=False,
        ).encode(),
    )


def _provider(
    announcements: list[dict[str, object]],
    seen_requests: list[httpx.Request],
) -> OfficialDisclosureLookup:
    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _json_response(announcements)

    return OfficialDisclosureLookup(
        receipt_hmac_key=RECEIPT_KEY,
        receipt_key_id="official-disclosure-batch-test-key",
        receipt_key_version="v1",
        transport=httpx.MockTransport(handler),
        now=lambda: NOW,
    )


def _issuer_key_ref(*, issuer_number: int) -> str:
    body = {
        "schema_version": "showra.growth.live-research-unverified-issuer-key.v2",
        "cninfo_organization_id": f"990000{issuer_number:04d}",
        "security_code": f"60{issuer_number:04d}",
        "deduplication_basis": "CNINFO_ORGANIZATION_ID_SECURITY_CODE",
        "identity_status": "UNVERIFIED",
    }
    digest = canonical_sha256(body)
    return f"cninfo-unverified-issuer:{digest[7:39]}"


def _batch_request(
    *,
    excluded_issuer_key_refs: tuple[str, ...] = (),
) -> LiveResearchOfficialBatchExecutionRequestV2:
    return LiveResearchOfficialBatchExecutionRequestV2(
        organization_id="organization:official-batch-test",
        team_run_id="team-run:official-batch-test",
        query_plan_ref="account-query-plan:official-batch-test",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref="agent-artifact:official-batch-test",
        query_plan_artifact_hash="2" * 64,
        variant_id="query-variant:official-batch-test",
        allowed_regions=("CN",),
        discovery_request=DISCOVERY_REQUEST,
        discovery_document_limit=10,
        max_issuer_verifications=5,
        max_source_fetches=5,
        source_fetch_authority_ref="official-source-fetch-authority:batch-test",
        source_fetch_authority_hash=f"sha256:{'3' * 64}",
        excluded_issuer_key_refs=excluded_issuer_key_refs,
    )


def _empty_evidence_index(
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
) -> SourceVerifierEvidenceIndexV3:
    candidate_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:batch-test:candidate:{fetch_request.selected_target.candidate_ref}",
    )
    search_uuid = uuid5(
        NAMESPACE_URL,
        f"showra:batch-test:search:{fetch_request.selected_target.candidate_ref}",
    )
    candidate_ref = f"search-candidate-observation:{candidate_uuid}"
    search_run_ref = f"search-run:{search_uuid}"
    suffix = canonical_sha256(fetch_request.selected_target.candidate_ref)[7:23]
    evidence_index_ref = f"source-verifier-evidence-index:official-batch:{suffix}"
    source_policy_set_ref = "source-policy-set:official-batch-test"
    source_policy_set_hash = "4" * 64
    predicate_evidence = tuple(
        SourceVerifierPredicateEvidenceIndexV3(
            predicate=predicate,
            evidence_status=SourceVerifierEvidenceStatusV3.UNKNOWN,
            evidence=(),
            reason_codes=("FETCH_VERIFIED_EVIDENCE_UNKNOWN",),
        )
        for predicate in SOURCE_VERIFIER_QUALIFICATION_PREDICATE_ORDER_V3
    )
    reason_codes = ("EVIDENCE_INDEX_READY",)
    evidence_index_hash = source_verifier_evidence_index_hash_v3(
        organization_id=fetch_request.organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )
    return SourceVerifierEvidenceIndexV3(
        organization_id=fetch_request.organization_id,
        candidate_observation_ref=candidate_ref,
        search_run_ref=search_run_ref,
        evidence_index_ref=evidence_index_ref,
        evidence_index_hash=evidence_index_hash,
        source_policy_set_ref=source_policy_set_ref,
        source_policy_set_hash=source_policy_set_hash,
        predicate_evidence=predicate_evidence,
        reason_codes=reason_codes,
    )


def _evidence_bundle(
    fetch_request: LiveResearchOfficialIssuerFetchRequestV2,
) -> PilotOfficialEvidenceBundleV1:
    target = fetch_request.selected_target
    suffix = canonical_sha256(target.candidate_ref)[7:]
    return PilotOfficialEvidenceBundleV1(
        discovery_candidate_ref=target.candidate_ref,
        candidate_name_hint=target.issuer_name_hint,
        candidate_name_hint_kind="ISSUER_NAME_HINT",
        exact_source_uri=target.official_pdf_url,
        provider_id="official-public-document-v2",
        provider_version="v2",
        provider_config_hash=f"sha256:{suffix}",
        authorization_policy_fingerprint=f"sha256:{'5' * 64}",
        provider_receipt_payload_hash=f"sha256:{'6' * 64}",
        provider_receipt_hmac=f"hmac-sha256:{'7' * 64}",
        receipt_scope="ADAPTER_FETCH_AND_PROVENANCE_ONLY",
        receipt_key_id="official-batch-test-key",
        receipt_key_version="v1",
        receipt_key_scope="CONFIGURED_DURABLE",
        receipt_durable=True,
        source_snapshot_hash=f"sha256:{'8' * 64}",
        source_content_hash=f"sha256:{'9' * 64}",
        captured_at=NOW.isoformat(),
        receipt_verified_at=NOW.isoformat(),
        response_bytes=128,
        page_count=1,
        projected_page_count=1,
        projection_parser_version="official-batch-test-parser-v1",
        projection_truncated=False,
        evidence_index=_empty_evidence_index(fetch_request),
        citations=(),
    )


def _assert_zero_effects(value: Any) -> None:
    assert value.qualification_grant_count == 0
    assert value.journey_write_count == 0
    assert value.provider_send_count == 0
    assert value.customer_side_effect_count == 0
    assert value.external_side_effect_count == 0


def test_construct_bypassed_limits_fail_before_discovery_or_fetch() -> None:
    request = _batch_request()
    bypassed = LiveResearchOfficialBatchExecutionRequestV2.model_construct(
        **{
            **{
                field_name: getattr(request, field_name)
                for field_name in type(request).model_fields
            },
            "max_issuer_verifications": 6,
            "max_source_fetches": 6,
        }
    )
    lookup_calls = 0
    fetch_calls = 0

    def lookup(_request: OfficialDisclosureDiscoveryRequestV1):
        nonlocal lookup_calls
        lookup_calls += 1
        raise AssertionError("lookup must not run")

    def fetch(_request: LiveResearchOfficialIssuerFetchRequestV2):
        nonlocal fetch_calls
        fetch_calls += 1
        raise AssertionError("fetch must not run")

    with pytest.raises(ValidationError):
        execute_live_research_official_batch_v2(
            bypassed,
            lookup=lookup,
            verify_discovery_receipt=lambda _receipt: True,
            fetch=fetch,
        )

    assert lookup_calls == 0
    assert fetch_calls == 0


def test_batch_groups_ten_documents_excludes_before_cap_and_closes_each_issuer() -> None:
    seen_discovery_requests: list[httpx.Request] = []
    fetch_requests: list[LiveResearchOfficialIssuerFetchRequestV2] = []
    excluded_ref = _issuer_key_ref(issuer_number=2)
    request = _batch_request(excluded_issuer_key_refs=(excluded_ref,))

    def fetch(fetch_request: LiveResearchOfficialIssuerFetchRequestV2):
        fetch_requests.append(fetch_request)
        issuer_number = int(fetch_request.issuer_key.security_code[-1])
        if issuer_number == 3:
            raise LiveResearchOfficialIssuerFetchError(
                "OFFICIAL_ISSUER_FETCH_FAILED",
                "stable provider failure",
            )
        if issuer_number == 4:
            raise LiveResearchOfficialIssuerFetchError(
                "OFFICIAL_ISSUER_FETCH_AMBIGUOUS",
                "ambiguous provider outcome",
                ambiguous=True,
            )
        return _evidence_bundle(fetch_request)

    with _provider(_ten_documents(), seen_discovery_requests) as provider:
        result = execute_live_research_official_batch_v2(
            request,
            lookup=provider.discover,
            verify_discovery_receipt=provider.verify_discovery_receipt,
            fetch=fetch,
        )

    assert len(seen_discovery_requests) == 1
    assert result.raw_document_count == 10
    assert result.issuer_group_count == 8
    assert result.additional_document_count_after_issuer_grouping == 2
    assert result.excluded_issuer_count == 1
    assert result.selected_issuer_count == 5
    assert result.source_fetch_provider_call_count == 5
    assert result.research_provider_call_count == 6
    assert result.successful_issuer_count == 3
    assert result.failed_issuer_count == 1
    assert result.unknown_issuer_count == 1
    assert result.verified_document_count == 3
    assert result.terminal_discovery_claim.state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
    assert result.terminal_discovery_claim.settled_provider_call_count == 1

    first_group, second_group = result.issuer_groups[:2]
    assert first_group.issuer_key.identity_status == "UNVERIFIED"
    assert first_group.region_scope_status == "UNKNOWN"
    assert first_group.document_ranks == (1, 2)
    assert tuple(item.announcement_id for item in first_group.documents) == (
        "1225000001",
        "1225000002",
    )
    assert second_group.document_ranks == (3, 4)
    assert tuple(item.announcement_id for item in second_group.documents) == (
        "1225000003",
        "1225000004",
    )

    fetched_key_refs = tuple(item.issuer_key.issuer_key_ref for item in fetch_requests)
    assert excluded_ref not in fetched_key_refs
    assert fetched_key_refs == tuple(
        _issuer_key_ref(issuer_number=issuer_number) for issuer_number in (1, 3, 4, 5, 6)
    )
    assert len(set(item.idempotency_key for item in fetch_requests)) == 5
    assert all(item.identity_status == "UNVERIFIED" for item in fetch_requests)
    assert all(item.region_scope_status == "UNKNOWN" for item in fetch_requests)
    assert all(item.selected_document_rank in (1, 5, 6, 7, 8) for item in fetch_requests)
    assert tuple(item.terminal_fetch_claim.state for item in result.issuer_terminal_results) == (
        LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
        LiveResearchOfficialBatchClaimStateV2.FAILED,
        LiveResearchOfficialBatchClaimStateV2.UNKNOWN,
        LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
        LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
    )
    assert tuple(item.failure_code for item in result.issuer_terminal_results) == (
        None,
        "OFFICIAL_ISSUER_FETCH_FAILED",
        "OFFICIAL_ISSUER_FETCH_AMBIGUOUS",
        None,
        None,
    )
    successful_results = tuple(
        item
        for item in result.issuer_terminal_results
        if item.terminal_fetch_claim.state is LiveResearchOfficialBatchClaimStateV2.SUCCEEDED
    )
    failed_results = tuple(
        item
        for item in result.issuer_terminal_results
        if item.terminal_fetch_claim.state
        in {
            LiveResearchOfficialBatchClaimStateV2.FAILED,
            LiveResearchOfficialBatchClaimStateV2.UNKNOWN,
        }
    )
    assert all(item.official_evidence is None for item in failed_results)
    assert all(
        item.official_evidence is not None
        and item.official_evidence.discovery_candidate_ref == item.selected_target.candidate_ref
        and item.official_evidence.exact_source_uri == item.selected_target.official_pdf_url
        and item.official_evidence.model_call_count == 0
        and item.official_evidence.qualification_grant_count == 0
        and item.official_evidence.journey_write_count == 0
        and item.official_evidence.external_send_count == 0
        for item in successful_results
    )
    assert (
        len(
            {
                item.official_evidence.evidence_index.evidence_index_ref
                for item in successful_results
                if item.official_evidence is not None
            }
        )
        == 3
    )
    assert all(item.identity_status == "UNVERIFIED" for item in result.issuer_terminal_results)
    assert all(item.region_scope_status == "UNKNOWN" for item in result.issuer_terminal_results)
    assert all(
        item.source_fetch_provider_call_count == 1 for item in result.issuer_terminal_results
    )
    assert all(
        item.terminal_fetch_claim.settled_provider_call_count == 1
        for item in result.issuer_terminal_results
    )
    assert result.candidate_identity_status == "UNVERIFIED"
    assert result.candidate_region_scope_status == "UNKNOWN"
    assert result.monetary_cost_micros == 0
    _assert_zero_effects(result)
    for fetch_request in fetch_requests:
        _assert_zero_effects(fetch_request)
    for terminal_result in result.issuer_terminal_results:
        _assert_zero_effects(terminal_result)

    succeeded = result.issuer_terminal_results[0].terminal_fetch_claim
    assert (
        reduce_live_research_official_batch_claim_v2(
            succeeded,
            next_state=LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
            result_hash=succeeded.result_hash,
        )
        is succeeded
    )
    with pytest.raises(LiveResearchOfficialBatchExecutionError) as conflict:
        reduce_live_research_official_batch_claim_v2(
            succeeded,
            next_state=LiveResearchOfficialBatchClaimStateV2.SUCCEEDED,
            result_hash=f"sha256:{'f' * 64}",
        )
    assert conflict.value.reason_code == "OFFICIAL_BATCH_CLAIM_REPLAY_CONFLICT"


def test_invalid_discovery_receipt_stops_before_fetch() -> None:
    seen_discovery_requests: list[httpx.Request] = []
    fetch_calls = 0

    def forbidden_fetch(_request: LiveResearchOfficialIssuerFetchRequestV2):
        nonlocal fetch_calls
        fetch_calls += 1
        raise AssertionError("an invalid discovery receipt must stop before fetch")

    with (
        _provider(_ten_documents(), seen_discovery_requests) as provider,
        pytest.raises(LiveResearchOfficialBatchExecutionError) as raised,
    ):
        execute_live_research_official_batch_v2(
            _batch_request(),
            lookup=provider.discover,
            verify_discovery_receipt=lambda _receipt: False,
            fetch=forbidden_fetch,
        )

    assert raised.value.reason_code == "OFFICIAL_BATCH_DISCOVERY_RECEIPT_INVALID"
    assert len(seen_discovery_requests) == 1
    assert fetch_calls == 0


def test_claim_reducer_has_stable_replay_and_rejects_conflict_or_invalid_transition() -> None:
    planned = build_live_research_official_batch_discovery_claim_v2(_batch_request())
    duplicate = build_live_research_official_batch_discovery_claim_v2(_batch_request())

    assert planned == duplicate
    assert planned.state is LiveResearchOfficialBatchClaimStateV2.PLANNED
    assert planned.settled_provider_call_count == 0
    begun = reduce_live_research_official_batch_claim_v2(
        planned,
        next_state=LiveResearchOfficialBatchClaimStateV2.BEGUN,
    )
    assert (
        reduce_live_research_official_batch_claim_v2(
            begun,
            next_state=LiveResearchOfficialBatchClaimStateV2.BEGUN,
        )
        is begun
    )

    failed = reduce_live_research_official_batch_claim_v2(
        begun,
        next_state=LiveResearchOfficialBatchClaimStateV2.FAILED,
        failure_code="OFFICIAL_BATCH_DISCOVERY_FAILED",
    )
    assert failed.settled_provider_call_count == 1
    assert (
        reduce_live_research_official_batch_claim_v2(
            failed,
            next_state=LiveResearchOfficialBatchClaimStateV2.FAILED,
            failure_code="OFFICIAL_BATCH_DISCOVERY_FAILED",
        )
        is failed
    )
    with pytest.raises(LiveResearchOfficialBatchExecutionError) as conflict:
        reduce_live_research_official_batch_claim_v2(
            failed,
            next_state=LiveResearchOfficialBatchClaimStateV2.FAILED,
            failure_code="OFFICIAL_BATCH_DISCOVERY_DIFFERENT",
        )
    assert conflict.value.reason_code == "OFFICIAL_BATCH_CLAIM_REPLAY_CONFLICT"

    with pytest.raises(LiveResearchOfficialBatchExecutionError) as invalid:
        reduce_live_research_official_batch_claim_v2(
            failed,
            next_state=LiveResearchOfficialBatchClaimStateV2.BEGUN,
        )
    assert invalid.value.reason_code == "OFFICIAL_BATCH_CLAIM_TRANSITION_INVALID"


def test_batch_result_rejects_result_and_nested_claim_tampering() -> None:
    seen_discovery_requests: list[httpx.Request] = []
    with _provider([_announcement(1, issuer_number=1)], seen_discovery_requests) as provider:
        result = execute_live_research_official_batch_v2(
            _batch_request(),
            lookup=provider.discover,
            verify_discovery_receipt=provider.verify_discovery_receipt,
            fetch=_evidence_bundle,
        )

    assert len(seen_discovery_requests) == 1
    payload = result.model_dump(mode="python")
    payload["result_hash"] = f"sha256:{'0' * 64}"
    with pytest.raises(ValidationError, match="batch result hash"):
        LiveResearchOfficialBatchExecutionResultV2.model_validate(payload)

    nested_tamper = deepcopy(result.model_dump(mode="python"))
    nested_tamper["issuer_terminal_results"][0]["terminal_fetch_claim"]["claim_hash"] = (
        f"sha256:{'0' * 64}"
    )
    with pytest.raises(ValidationError, match="fetch claim hash"):
        LiveResearchOfficialBatchExecutionResultV2.model_validate(nested_tamper)
