"""Account-discovery V2 PostgreSQL ledger compatibility.

The tests use only local DTOs and a deterministic receipt verifier.  They do
not execute a Provider transport, create a Journey, or perform any customer
write operation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from copy import deepcopy
from datetime import timedelta

import pytest
from django.utils import timezone

from journeys.models import DeliveryAttempt, ProspectJourney
from market_research.models import SearchAttempt, SearchOperationKind
from market_research.services import (
    MarketResearchConflict,
    begin_search_attempt_network,
    commit_account_discovery_receipt,
    load_frozen_account_discovery_execution_request,
    load_frozen_search_execution_request,
    reserve_account_discovery_attempt_v2,
    start_account_discovery_search_run_v2,
)
from providers.contracts import ExecutionMode as ProviderExecutionMode
from providers.contracts import (
    ProviderDescriptor,
    ProviderKind,
)
from providers.contracts import (
    canonical_sha256 as provider_canonical_sha256,
)
from providers.live_account_discovery_contracts import (
    LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
    LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2,
    LiveAccountDiscoveryCapabilitiesV2,
    LiveAccountDiscoveryCursorStrategyV2,
    LiveAccountDiscoveryExecutionRequestV2,
    LiveAccountDiscoveryQueryV2,
    LiveAccountDiscoveryResultPageV2,
    LiveAccountDiscoverySourceTypeV2,
)
from providers.live_search_contracts import (
    LiveSearchExecutionRequestV1,
    LiveSourcePolicyV1,
)
from teams.models import ExecutionMode
from tests.test_account_discovery_integration import (
    _discovery_binding,
    _discovery_candidate,
    _signed_discovery_page_document,
)
from tests.test_market_research_ledger import (
    HASH_A,
    HASH_B,
    RECEIPT_HMAC_KEY,
    RECEIPT_KEY_ID,
    RECEIPT_KEY_VERSION,
    _binding,
    _organization,
    _reserve_attempt,
    _start_search,
    _study,
)

pytestmark = pytest.mark.django_db(transaction=True)

_V2_RECEIPT_HMAC_DOMAIN = b"showra-live-account-discovery-result-v2\0"


def _wait_for_quota_window_headroom(*, minimum_seconds: float = 20.0) -> None:
    """Avoid crossing the real minute boundary while constructing the V2 graph."""

    now = timezone.now()
    remaining_seconds = 60.0 - now.second - (now.microsecond / 1_000_000)
    if remaining_seconds < minimum_seconds:
        threading.Event().wait(remaining_seconds + 0.1)


class _V2ReceiptVerifier:
    def __init__(self, capabilities: LiveAccountDiscoveryCapabilitiesV2) -> None:
        self._capabilities = capabilities

    def account_discovery_capabilities_v2(self) -> LiveAccountDiscoveryCapabilitiesV2:
        return self._capabilities

    def discover_accounts_v2(
        self,
        request: LiveAccountDiscoveryExecutionRequestV2,
    ) -> LiveAccountDiscoveryResultPageV2:  # pragma: no cover - no network in ledger tests
        raise NotImplementedError

    def verify_account_discovery_receipt_v2(
        self,
        page: LiveAccountDiscoveryResultPageV2,
    ) -> bool:
        expected = (
            "hmac-sha256:"
            + hmac.new(
                RECEIPT_HMAC_KEY,
                _V2_RECEIPT_HMAC_DOMAIN + page.provider_receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest()
        )
        return hmac.compare_digest(expected, page.provider_receipt_hmac)


def _v2_capabilities(binding) -> LiveAccountDiscoveryCapabilitiesV2:
    v1_policy = LiveSourcePolicyV1.model_validate_json(
        json.dumps(binding.source_policy_document, ensure_ascii=False)
    )
    v2_policy = v1_policy.model_copy(
        update={
            "policy_version": "account-discovery-policy-v2",
            "allowed_purposes": ("account-discovery-research",),
        }
    )
    return LiveAccountDiscoveryCapabilitiesV2(
        descriptor=ProviderDescriptor(
            provider_id=binding.provider_id,
            provider_version=binding.provider_version,
            provider_kind=ProviderKind.SEARCH,
            supported_modes=(ProviderExecutionMode.LIVE,),
            simulation=False,
            network_access=True,
            customer_side_effects=False,
        ),
        source_policies=(v2_policy,),
        supported_source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        supported_languages=("zh-CN",),
        supports_provider_cursor=False,
        max_page_size=20,
        max_pages_per_execution=1,
        max_calls_per_execution=1,
        max_cost_micros_per_execution=100,
        customer_write_operations=False,
        response_receipt_key_id=RECEIPT_KEY_ID,
        response_receipt_key_version=RECEIPT_KEY_VERSION,
    )


def _v2_query(study, binding) -> LiveAccountDiscoveryQueryV2:
    return LiveAccountDiscoveryQueryV2(
        query_id=f"account-discovery-query:{study.id}:variant-a",
        query_plan_ref=f"account-query-plan:{study.id}",
        query_plan_hash="1" * 64,
        query_plan_artifact_ref=f"agent-artifact:{study.id}:account-plan",
        query_plan_artifact_hash="2" * 64,
        variant_id=f"query-variant:{study.id}:direct-oem-a",
        intent_code="DIRECT_ACCOUNT_DISCOVERY",
        product_snapshot_ref=str(study.product_snapshot_id),
        product_snapshot_hash=study.product_snapshot_hash.removeprefix("sha256:"),
        source_ids=(binding.source_id,),
        product_terms=("粉末冶金齿轮",),
        application_terms=("无刷电钻传动",),
        direct_account_role_terms=("电动工具OEM",),
        negative_terms=("贸易中间商",),
        regions=("CN-JS",),
        language="zh-CN",
        source_types=(LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
        page_size=10,
        max_pages=1,
        max_calls=1,
        max_cost_micros=100,
        cursor_strategy=LiveAccountDiscoveryCursorStrategyV2.FIRST_PAGE_ONLY,
        cursor=None,
        evidence_goal_codes=("CORPORATE_IDENTITY", "DIRECT_ACCOUNT_ROLE"),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )


def _v2_graph(slug: str):
    _wait_for_quota_window_headroom()
    organization = _organization(slug)
    binding = _discovery_binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    query = _v2_query(study, binding)
    run = start_account_discovery_search_run_v2(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{slug}-account-discovery-v2-round-1",
        round_number=1,
        scheduled_for=scheduled_for,
        query_strategy_hash=HASH_A,
        query=query,
        initial_cursor=None,
        started_at=now,
    )
    return organization, binding, study, run, query, _v2_capabilities(binding), now


def _reserve_v2(run, capabilities, now):
    window_start = now.replace(second=0, microsecond=0)
    return reserve_account_discovery_attempt_v2(
        organization_id=run.organization_id,
        search_run_id=run.id,
        reservation_key=f"reservation:{run.id}:v2",
        page_ordinal=1,
        attempt_ordinal=1,
        request_cursor=None,
        reserved_cost_micros=100,
        quota_window_start=window_start,
        quota_window_end=window_start + timedelta(minutes=1),
        quota_request_limit=10,
        quota_cost_limit_micros=1_000_000,
        reserved_at=now,
        provider_capabilities=capabilities,
    )


def _signed_v2_page(*, attempt, observation, captured_at) -> LiveAccountDiscoveryResultPageV2:
    run = attempt.search_run
    query = run.query_document
    request = LiveAccountDiscoveryExecutionRequestV2.model_validate_json(
        json.dumps(attempt.execution_request_document, ensure_ascii=False)
    )
    result_set_projection = {
        "contract_version": LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2,
        "query_id": query["query_id"],
        "query_plan_ref": query["query_plan_ref"],
        "query_plan_hash": query["query_plan_hash"],
        "query_plan_artifact_ref": query["query_plan_artifact_ref"],
        "query_plan_artifact_hash": query["query_plan_artifact_hash"],
        "variant_id": query["variant_id"],
        "provider_id": run.provider_id,
        "execution_mode": "LIVE",
        "scenario_id": None,
        "buyer_signal_type": "UNKNOWN",
        "qualification_status": "UNVERIFIED",
        "observations": [observation.model_dump(mode="json")],
        "next_cursor": None,
        "raw_hit_count": 1,
        "accepted_hit_count": 1,
        "rejected_hit_count": 0,
        "rejection_reason_counts": [],
        "provider_response_hash": HASH_B,
    }
    page_payload = {
        **result_set_projection,
        "search_attempt_ref": str(attempt.id),
        "provider_binding_ref": str(run.provider_binding_id),
        "request_nonce": attempt.request_nonce,
        "provider_capabilities_hash": request.provider_capabilities_hash,
        "query_hash": run.query_hash,
        "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
        "response_receipt_key_id": run.provider_binding.response_receipt_key_id,
        "response_receipt_key_version": run.provider_binding.response_receipt_key_version,
        "result_set_hash": provider_canonical_sha256(result_set_projection),
    }
    receipt_payload_hash = provider_canonical_sha256(page_payload)
    return LiveAccountDiscoveryResultPageV2.model_validate(
        {
            **page_payload,
            # Strict provider DTOs validate Python-mode boundaries.  Keep the
            # signed projection above JSON-canonical, then pass the equivalent
            # typed values into the constructor.
            "captured_at": captured_at,
            "observations": (observation,),
            "rejection_reason_counts": (),
            "provider_receipt_payload_hash": receipt_payload_hash,
            "provider_receipt_hmac": "hmac-sha256:"
            + hmac.new(
                RECEIPT_HMAC_KEY,
                _V2_RECEIPT_HMAC_DOMAIN + receipt_payload_hash.encode("ascii"),
                hashlib.sha256,
            ).hexdigest(),
        }
    )


def _begin_v2_attempt(attempt):
    network_started_at = timezone.now()
    return begin_search_attempt_network(
        organization_id=attempt.organization_id,
        search_attempt_id=attempt.id,
        network_started_at=network_started_at,
    )


def test_signed_v2_reserve_load_commit_preserves_agent_lineage_and_zero_side_effects() -> None:
    organization, _binding_row, _study_row, run, query, capabilities, now = _v2_graph(
        "account-discovery-v2-commit"
    )
    attempt = _reserve_v2(run, capabilities, now)
    assert attempt.operation_kind == SearchOperationKind.ACCOUNT_DISCOVERY
    assert run.query_contract_version == LIVE_ACCOUNT_DISCOVERY_QUERY_VERSION_V2
    running = _begin_v2_attempt(attempt)

    request = load_frozen_account_discovery_execution_request(
        organization_id=organization.id,
        search_attempt_id=running.id,
    )
    assert isinstance(request, LiveAccountDiscoveryExecutionRequestV2)
    assert request.query.query_plan_ref == query.query_plan_ref
    assert request.query.query_plan_artifact_ref == query.query_plan_artifact_ref
    assert request.query.variant_id == query.variant_id

    captured_at = timezone.now()
    observation = _discovery_candidate(
        source_id=run.source_id,
        candidate_ref="candidate-v2-signed-001",
        now=captured_at,
    )
    page = _signed_v2_page(
        attempt=running,
        observation=observation,
        captured_at=captured_at,
    )
    receipt = commit_account_discovery_receipt(
        organization_id=organization.id,
        search_attempt_id=running.id,
        result_page=page,
        receipt_verifier=_V2ReceiptVerifier(capabilities),
        actual_cost_micros=80,
    )

    assert receipt.receipt_document["contract_version"] == (
        LIVE_ACCOUNT_DISCOVERY_CONTRACT_VERSION_V2
    )
    assert receipt.result_page_document["query_plan_ref"] == query.query_plan_ref
    assert receipt.result_page_document["variant_id"] == query.variant_id
    assert receipt.execution_mode == "LIVE"
    assert receipt.simulation is False
    assert SearchAttempt.objects.get(id=attempt.id).customer_side_effects is False
    assert ProspectJourney.objects.filter(organization_id=organization.id).count() == 0
    assert DeliveryAttempt.objects.filter(organization_id=organization.id).count() == 0


def test_v2_loader_rejects_rehashed_query_plan_tamper() -> None:
    organization, _binding_row, _study_row, run, _query_row, capabilities, now = _v2_graph(
        "account-discovery-v2-tamper"
    )
    attempt = _begin_v2_attempt(_reserve_v2(run, capabilities, now))
    tampered = deepcopy(attempt.execution_request_document)
    tampered["query"]["query_plan_ref"] = "account-query-plan:tampered"
    tampered["query_hash"] = provider_canonical_sha256(tampered["query"])
    validated = LiveAccountDiscoveryExecutionRequestV2.model_validate_json(
        json.dumps(tampered, ensure_ascii=False)
    )
    tampered_document = validated.model_dump(mode="json")
    SearchAttempt.objects.filter(id=attempt.id).update(
        execution_request_document=tampered_document,
        execution_request_hash=provider_canonical_sha256(tampered_document),
        query_hash=validated.query_hash,
    )

    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_ACCOUNT_DISCOVERY_EXECUTION_REQUEST_LINEAGE_MISMATCH",
    ):
        load_frozen_account_discovery_execution_request(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
        )


def test_v2_commit_rejects_signed_v1_result_and_search_loader_rejects_v2_attempt() -> None:
    organization, _binding_row, _study_row, run, _query_row, capabilities, now = _v2_graph(
        "account-discovery-v2-cross-version"
    )
    attempt = _begin_v2_attempt(_reserve_v2(run, capabilities, now))
    captured_at = timezone.now()
    observation = _discovery_candidate(
        source_id=run.source_id,
        candidate_ref="candidate-v2-cross-version-001",
        now=captured_at,
    )
    signed_v1_page = _signed_discovery_page_document(
        attempt=attempt,
        observations=[observation],
        captured_at=captured_at,
        next_cursor=None,
    )

    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_ACCOUNT_DISCOVERY_RESULT_PAGE_INVALID",
    ):
        commit_account_discovery_receipt(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
            result_page=signed_v1_page,
            receipt_verifier=_V2ReceiptVerifier(capabilities),
        )
    with pytest.raises(
        MarketResearchConflict,
        match="SEARCH_LOADER_OPERATION_KIND_MISMATCH",
    ):
        load_frozen_search_execution_request(
            organization_id=organization.id,
            search_attempt_id=attempt.id,
        )


def test_v1_reservation_and_execution_contract_remain_unchanged() -> None:
    organization = _organization("account-discovery-v2-v1-regression")
    binding = _binding(organization)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    attempt = _reserve_attempt(
        run=run,
        now=now,
        reservation_key="account-discovery-v2-v1-regression-reservation",
    )

    assert run.query_contract_version == "live-search-contract-v1"
    assert attempt.operation_kind == SearchOperationKind.BUYER_EVIDENCE_SEARCH
    assert isinstance(
        LiveSearchExecutionRequestV1.model_validate_json(
            json.dumps(attempt.execution_request_document, ensure_ascii=False)
        ),
        LiveSearchExecutionRequestV1,
    )
    assert attempt.execution_request_document["contract_version"] == ("live-search-execution-v1")
    assert attempt.execution_mode == ExecutionMode.LIVE
    assert attempt.customer_side_effects is False
