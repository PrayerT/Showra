"""LIVE Shadow source-fetch ledger: reservation, network begin, failure and
verified-receipt commit under the production exact-operation chain.

Every service under test follows the same shape as the search ledger tests:
``test_market_research_ledger`` provides the deterministic LIVE fixtures and
``test_live_shadow_production_ledger`` provides the production admission
helper.  The fetch chain itself is exercised end to end: reserve a fetch
attempt against an admitted ``supports_fetch`` binding, begin the network
window, then either fail it (budget settlement) or stage a signed
``SourceFetchSnapshotV1`` blob and commit a fetch-verified evidence snapshot.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from growth_runtime.live_shadow_encrypted_transfer import (
    ImmutableEncryptedTransferStoreV1,
)
from market_research.models import (
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    LiveShadowStrategyAction,
    SearchAttemptStatus,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    canonical_sha256,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    _reserve_production_source_fetch_attempt,
    _validated_canonical_source_fetch_operation_key,
    begin_source_fetch_attempt_network,
    canonical_source_fetch_operation_key,
    commit_source_fetch_receipt,
    complete_search_run,
    fail_production_source_fetch_attempt,
    load_frozen_source_fetch_execution_request,
    record_candidate_observation,
    record_live_shadow_strategy_decision,
    start_search_run,
)
from providers.contracts import (
    DataAuthorizationBasis,
)
from providers.contracts import (
    canonical_sha256 as provider_canonical_sha256,
)
from providers.live_source_fetch_contracts import (
    LIVE_SOURCE_FETCH_CONTRACT_VERSION,
    ManufacturingProcessStatus,
    SourceExpiryStatus,
    SourceFetchProviderConfigV1,
    SourceFetchRequestV1,
    SourceFetchSnapshotV1,
    SourcePolicyState,
    SourcePublicationTimeStatus,
)
from teams.models import ExecutionMode
from tests.test_live_shadow_production_ledger import _admission
from tests.test_market_research_ledger import (
    HASH_A,
    HASH_B,
    LIVE_SEARCH_METADATA_NOTICE_TITLE,
    _binding,
    _candidate_dto,
    _commit_page,
    _organization,
    _query,
    _source_ref,
    _start_search,
    _study,
)

pytestmark = pytest.mark.django_db

SOURCE_REF = "source-ref-1"


def _frozen_ref_document(candidate, source_ref: str) -> dict:
    for item in candidate.source_ref_documents:
        if isinstance(item, dict) and item.get("source_ref") == source_ref:
            return item
    raise AssertionError(f"frozen source ref not found: {source_ref}")


def _fetch_graph(slug: str, *, with_admission: bool = True):
    organization = _organization(slug)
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
    notice_ref = _source_ref(suffix="1", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-1",
        source_refs=(notice_ref,),
        published_at=notice_ref.published_at,
    )
    page = _commit_page(run=run, now=now, observations=(observation,))
    candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-1",
        source_id="official-procurement",
        legal_name_hint="苏州示例电动工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint=None,
        notice_identifier="notice-1",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint="PUBLIC_RFQ",
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref,),
    )
    admission = _admission(organization, binding, max_source_fetches=5) if with_admission else None
    return organization, binding, study, run, candidate, admission


def _fetch_intent(*, run, candidate, source_ref: str = SOURCE_REF):
    digest = hashlib.sha256(source_ref.encode()).hexdigest()[:16]
    return {
        "source_fetch_intent_ref": f"source-fetch-intent:{run.id}:{candidate.id}:{digest}",
        "source_locator_capability_ref": (
            f"source-locator-capability:{run.id}:{candidate.id}:{digest}"
        ),
    }


def _reserve_fetch(*, organization, run, candidate, binding, attempt_ordinal: int = 1):
    frozen = _frozen_ref_document(candidate, SOURCE_REF)
    intent = _fetch_intent(run=run, candidate=candidate)
    return _reserve_production_source_fetch_attempt(
        organization_id=organization.id,
        search_run_id=run.id,
        candidate_observation_id=candidate.id,
        fetch_provider_binding_id=binding.id,
        source_fetch_intent_ref=intent["source_fetch_intent_ref"],
        attempt_ordinal=attempt_ordinal,
        source_ref=SOURCE_REF,
        source_locator_capability_ref=intent["source_locator_capability_ref"],
        source_locator_capability_hash=canonical_sha256(frozen),
    )


def _begin_fetch(*, organization, attempt, started_at=None):
    return begin_source_fetch_attempt_network(
        organization_id=organization.id,
        source_fetch_attempt_id=attempt.id,
        network_started_at=started_at or timezone.now(),
    )


class _FetchVerifier:
    """Deterministic fetch-adapter double: admits one frozen policy config."""

    def __init__(self, *, binding, study, verify_receipt: bool = True) -> None:
        self.binding = binding
        self.study = study
        self.verify_receipt_result = verify_receipt

    def capabilities(self) -> SourceFetchProviderConfigV1:
        policy = self.binding.source_policy_document
        return SourceFetchProviderConfigV1(
            contract_version=LIVE_SOURCE_FETCH_CONTRACT_VERSION,
            provider_id=self.binding.provider_id,
            provider_version=self.binding.provider_version,
            origin_source_id=self.binding.source_id,
            terms_uri=policy["terms_uri"],
            terms_content_hash=policy["terms_content_hash"],
            source_policy_version=self.binding.source_policy_version,
            source_policy_hash=self.binding.source_policy_hash,
            network_policy_version="network-policy-v1",
            network_policy_hash=self.study.network_policy_hash,
            policy_state=SourcePolicyState.SOURCE_POLICY_FROZEN,
            allowed_host="example.test",
            allowed_path="/public",
            allowed_file_types=("2", "3"),
            redaction_policy_version=self.binding.redaction_policy_version,
            receipt_key_id=self.binding.response_receipt_key_id,
            receipt_key_version=self.binding.response_receipt_key_version,
            max_response_bytes=1_024,
            max_pdf_pages=1,
            max_extracted_text_bytes=1_024,
            timeout_seconds=10,
            retention_days=30,
        )

    def fetch(self, request):  # pragma: no cover - ledger-only test double
        raise NotImplementedError

    def verify_receipt(self, snapshot) -> bool:
        return self.verify_receipt_result


def _fetch_snapshot_payload(
    *,
    attempt,
    run,
    binding,
    study,
    verifier,
    captured_at=None,
    overrides=None,
) -> dict:
    frozen_document = _frozen_ref_document(attempt.candidate_observation, attempt.source_ref)
    if captured_at is None:
        # 捕获必须 ≥ 网络开始时间且 < 验证时间;测试链路可能不足 2 秒,
        # 用 max 保证两个边界同时满足(等于 network_started_at 也合法)。
        captured_at = max(
            attempt.network_started_at,
            timezone.now() - timedelta(seconds=1),
        )
    text = "采购粉末冶金齿轮。公告编号 notice-1。"
    payload = {
        "contract_version": LIVE_SOURCE_FETCH_CONTRACT_VERSION,
        "provider_id": binding.provider_id,
        "provider_version": binding.provider_version,
        "provider_config_hash": verifier.capabilities().config_hash,
        "request_id": f"source-fetch-request:{attempt.id}",
        "fetch_attempt_ref": str(attempt.id),
        "provider_binding_ref": str(binding.id),
        "discovery_source_id": run.source_id,
        "origin_source_id": binding.source_id,
        "source_ref": attempt.source_ref,
        "source_ref_document_hash": canonical_sha256(frozen_document),
        "document_id": frozen_document["document_id"],
        "source_uri": frozen_document["source_uri"],
        "execution_mode": "LIVE",
        "scenario_id": None,
        "evidence_level": "ORIGIN_FETCH_RECEIPT",
        "media_type": "application/pdf",
        "authorization_basis": DataAuthorizationBasis.PUBLIC_CORPORATE,
        "terms_content_hash": binding.source_policy_document["terms_content_hash"],
        "source_policy_hash": binding.source_policy_hash,
        "network_policy_hash": study.network_policy_hash,
        "policy_state": SourcePolicyState.SOURCE_POLICY_FROZEN,
        # Z 形式与 pydantic 2.13 的 UTC datetime dump 一致
        "captured_at": captured_at.isoformat().replace("+00:00", "Z"),
        "page_count": 1,
        "raw_content_receipt": "hmac-sha256:" + "0" * 64,
        "raw_pdf_persisted": False,
        "sanitized_text": text,
        "sanitized_text_hash": f"sha256:{hashlib.sha256(text.encode()).hexdigest()}",
        "persisted_personal_data": False,
        "removed_personal_data_count": 0,
        "redaction_policy_version": binding.redaction_policy_version,
        "receipt_key_id": binding.response_receipt_key_id,
        "receipt_key_version": binding.response_receipt_key_version,
        "semantic_extraction_verified": False,
        "fields": {
            "notice_title": None,
            "buyer_organization": None,
            "procurement_subject": None,
            "published_at": None,
            "publication_time_status": SourcePublicationTimeStatus.UNKNOWN,
            "expires_at": None,
            "expiry_status": SourceExpiryStatus.UNKNOWN,
            "manufacturing_process_status": ManufacturingProcessStatus.UNKNOWN,
        },
        "reason_codes": [
            "POWDER_METALLURGY_PROCESS_UNKNOWN",
            "PUBLISHED_AT_NOT_EXPLICIT_IN_BODY",
            "SEMANTIC_EXTRACTION_UNVERIFIED",
        ],
    }
    if overrides:
        payload.update(overrides)
    if isinstance(payload["captured_at"], datetime):
        payload["captured_at"] = payload["captured_at"].isoformat().replace("+00:00", "Z")
    receipt_projection = {
        key: value
        for key, value in payload.items()
        if key not in {"provider_receipt_payload_hash", "provider_receipt_hmac", "snapshot_hash"}
    }
    payload["provider_receipt_payload_hash"] = provider_canonical_sha256(receipt_projection)
    payload["provider_receipt_hmac"] = "hmac-sha256:" + "1" * 64
    snapshot_projection = {key: value for key, value in payload.items() if key != "snapshot_hash"}
    payload["snapshot_hash"] = provider_canonical_sha256(snapshot_projection)
    return payload


def _stage_snapshot(*, store, snapshot: SourceFetchSnapshotV1) -> dict:
    staged_ref = f"staged-source-fetch-{uuid4()}"
    blob = snapshot.model_dump_json().encode()
    store.stage_once(
        object_ref=f"transfer-object:{hashlib.sha256(staged_ref.encode()).hexdigest()}",
        blob=blob,
    )
    return {
        "staged_result_ref": staged_ref,
        "staged_result_hash": f"sha256:{hashlib.sha256(blob).hexdigest()}",
        "provider_receipt_payload_hash": snapshot.provider_receipt_payload_hash,
        "byte_size": len(blob),
    }


def _commit_fetch(
    *,
    organization,
    attempt,
    store,
    verifier,
    staged_result,
    actual_cost_micros=None,
):
    return commit_source_fetch_receipt(
        organization_id=organization.id,
        source_fetch_attempt_id=attempt.id,
        staged_result=staged_result,
        transfer_store=store,
        receipt_verifier=verifier,
        actual_cost_micros=actual_cost_micros,
    )


def test_canonical_source_fetch_operation_key_roundtrip_and_rejects_invalid() -> None:
    run_id = uuid4()
    intent_ref = "source-fetch-intent:run:candidate:digest"
    key = canonical_source_fetch_operation_key(
        search_run_id=run_id,
        source_fetch_intent_ref=intent_ref,
        attempt_ordinal=2,
    )
    assert key == (
        f"live-source-fetch:{run_id}:intent:"
        + hashlib.sha256(intent_ref.encode()).hexdigest()[:24]
        + ":attempt:2"
    )
    assert _validated_canonical_source_fetch_operation_key(key) == key
    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_OPERATION_KEY_INVALID"):
        _validated_canonical_source_fetch_operation_key(key.upper())


def test_reserve_source_fetch_attempt_freezes_lineage_and_reserves_budget() -> None:
    organization, binding, study, run, candidate, admission = _fetch_graph("source-fetch-reserve")
    study.refresh_from_db()
    budget_before = study.reserved_cost_micros

    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )

    assert attempt.status == SearchAttemptStatus.RESERVED
    assert attempt.operation_key is not None
    assert attempt.operation_key.startswith("live-source-fetch:")
    assert attempt.provider_admission_id == admission.id
    assert attempt.reservation_expires_at > attempt.reserved_at
    assert attempt.ledger_completed_at is None
    assert attempt.staged_result_ref == ""
    assert attempt.customer_side_effects is False

    frozen = _frozen_ref_document(candidate, SOURCE_REF)
    assert attempt.source_document_hash == canonical_sha256(
        {
            "document_id": frozen["document_id"],
            "source_id": binding.source_id,
            "source_policy_hash": binding.source_policy_hash,
            "source_ref": SOURCE_REF,
            "source_uri": frozen["source_uri"],
        }
    )
    assert attempt.reservation_hash == canonical_sha256(attempt.reservation_document)
    request = SourceFetchRequestV1.model_validate_json(
        json.dumps(
            attempt.execution_request_document,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    assert request.request_id == f"source-fetch-request:{attempt.id}"
    assert request.fetch_attempt_ref == str(attempt.id)
    assert request.provider_binding_ref == str(binding.id)
    assert request.discovery_source_id == run.source_id
    assert request.origin_source_id == binding.source_id
    assert request.source_ref == SOURCE_REF
    assert request.source_uri == frozen["source_uri"]
    assert attempt.execution_request_hash == canonical_sha256(attempt.execution_request_document)

    study.refresh_from_db()
    assert study.reserved_cost_micros == budget_before + admission.max_cost_micros_per_request


def test_reserve_source_fetch_requires_active_admission() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph(
        "source-fetch-no-admission",
        with_admission=False,
    )
    with pytest.raises(MarketResearchConflict, match="SEARCH_PROVIDER_ADMISSION_MISSING_ACTIVE"):
        _reserve_fetch(organization=organization, run=run, candidate=candidate, binding=binding)


def test_reserve_source_fetch_rejects_non_fetch_binding() -> None:
    organization = _organization("source-fetch-no-fetch")
    binding = _binding(organization, supports_fetch=False)
    now = timezone.now()
    study, scheduled_for = _study(organization, now=now)
    run = _start_search(
        organization=organization,
        binding=binding,
        study=study,
        scheduled_for=scheduled_for,
        now=now,
    )
    notice_ref = _source_ref(suffix="1", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-1",
        source_refs=(notice_ref,),
        published_at=notice_ref.published_at,
    )
    page = _commit_page(run=run, now=now, observations=(observation,))
    candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-1",
        source_id="official-procurement",
        legal_name_hint="苏州示例电动工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint=None,
        notice_identifier="notice-1",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint="PUBLIC_RFQ",
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref,),
    )
    with pytest.raises(MarketResearchConflict, match="SOURCE_PROVIDER_FETCH_NOT_SUPPORTED"):
        _reserve_fetch(organization=organization, run=run, candidate=candidate, binding=binding)


def test_reserve_source_fetch_rejects_unfrozen_source_ref() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-ref-not-frozen")
    intent = _fetch_intent(run=run, candidate=candidate, source_ref="source-ref-unknown")
    with pytest.raises(MarketResearchScopeError, match="SOURCE_FETCH_REF_NOT_FROZEN_ON_CANDIDATE"):
        _reserve_production_source_fetch_attempt(
            organization_id=organization.id,
            search_run_id=run.id,
            candidate_observation_id=candidate.id,
            fetch_provider_binding_id=binding.id,
            source_fetch_intent_ref=intent["source_fetch_intent_ref"],
            attempt_ordinal=1,
            source_ref="source-ref-unknown",
            source_locator_capability_ref=intent["source_locator_capability_ref"],
            source_locator_capability_hash=canonical_sha256(
                _frozen_ref_document(candidate, SOURCE_REF)
            ),
        )


def test_search_run_cannot_complete_while_source_fetch_is_active() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph(
        "source-fetch-blocks-run-completion"
    )
    _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )

    with pytest.raises(MarketResearchConflict, match="SEARCH_RUN_HAS_ACTIVE_SOURCE_FETCH"):
        complete_search_run(
            organization_id=organization.id,
            search_run_id=run.id,
            completed_at=timezone.now(),
        )


def test_reserve_source_fetch_rejects_candidate_outside_run() -> None:
    organization, binding, study, run, _, _ = _fetch_graph("source-fetch-outside-run")
    now = timezone.now()
    complete_search_run(
        organization_id=organization.id,
        search_run_id=run.id,
        completed_at=now,
    )
    round_two_scheduled_at = datetime.fromisoformat(
        study.schedule_document["rounds"][1]["scheduled_for"]
    )
    record_live_shadow_strategy_decision(
        organization_id=organization.id,
        search_run_id=run.id,
        action=LiveShadowStrategyAction.ITERATE,
        reason_codes=("ROUND_BUDGET_COMPLETE",),
        decision_input_document={
            "active_buyer_signal_count": 0,
            "duplicate_candidate_count": 0,
            "evidence_gap_count": 0,
            "new_candidate_count": 0,
            "provider_has_more": False,
            "query_strategy_hash": HASH_A,
            "verified_direct_account_count": 0,
        },
        evaluated_at=now,
        next_query_strategy_hash=HASH_A,
        next_scheduled_for=round_two_scheduled_at,
    )
    second_run = start_search_run(
        organization_id=organization.id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=f"{organization.slug}-round-2",
        round_number=2,
        scheduled_for=round_two_scheduled_at,
        query_strategy_hash=HASH_A,
        query_document=_query(study, source_id=binding.source_id, now=round_two_scheduled_at),
        query_contract_version="live-search-contract-v1",
        initial_cursor=None,
        started_at=round_two_scheduled_at,
    )
    notice_ref = _source_ref(suffix="1", now=now)
    observation = _candidate_dto(
        candidate_ref="candidate-1",
        source_refs=(notice_ref,),
        published_at=notice_ref.published_at,
    )
    page = _commit_page(run=second_run, now=now, observations=(observation,))
    candidate = record_candidate_observation(
        organization_id=organization.id,
        search_run_id=second_run.id,
        page_receipt_id=page.id,
        provider_candidate_ref="candidate-1",
        source_id="official-procurement",
        legal_name_hint="苏州示例电动工具有限公司",
        jurisdiction_hint="CN-JS",
        registration_identifier_hint="91310000677833266F",
        official_domain_hint=None,
        notice_identifier="notice-1",
        notice_title=LIVE_SEARCH_METADATA_NOTICE_TITLE,
        buyer_signal_type_hint="PUBLIC_RFQ",
        published_at=notice_ref.published_at,
        expires_at=None,
        sanitized_snippet=None,
        source_refs=(notice_ref,),
    )
    intent = _fetch_intent(run=run, candidate=candidate)
    with pytest.raises(MarketResearchScopeError, match="SOURCE_FETCH_CANDIDATE_OUTSIDE_SEARCH_RUN"):
        _reserve_production_source_fetch_attempt(
            organization_id=organization.id,
            search_run_id=run.id,
            candidate_observation_id=candidate.id,
            fetch_provider_binding_id=binding.id,
            source_fetch_intent_ref=intent["source_fetch_intent_ref"],
            attempt_ordinal=1,
            source_ref=SOURCE_REF,
            source_locator_capability_ref=intent["source_locator_capability_ref"],
            source_locator_capability_hash=canonical_sha256(
                _frozen_ref_document(candidate, SOURCE_REF)
            ),
        )


def test_reserve_source_fetch_is_idempotent() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph(
        "source-fetch-reserve-idempotent"
    )
    first = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    replay = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    assert replay.id == first.id
    assert (
        SourceFetchAttempt.objects.filter(
            organization=organization,
            search_run=run,
            source_fetch_intent_ref=first.source_fetch_intent_ref,
        ).count()
        == 1
    )


def test_begin_source_fetch_network_is_idempotent_and_requires_reserved() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-begin")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    started_at = timezone.now()
    running = _begin_fetch(organization=organization, attempt=attempt, started_at=started_at)
    assert running.status == SearchAttemptStatus.RUNNING
    assert running.network_started_at == started_at
    replay = _begin_fetch(organization=organization, attempt=running, started_at=started_at)
    assert replay.id == running.id

    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_NETWORK_START_REPLAY_CONFLICT"):
        _begin_fetch(
            organization=organization,
            attempt=running,
            started_at=started_at + timedelta(seconds=1),
        )


def test_begin_source_fetch_network_rejects_expired_reservation() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-begin-expired")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_RESERVATION_EXPIRED"):
        _begin_fetch(
            organization=organization,
            attempt=attempt,
            started_at=attempt.reservation_expires_at + timedelta(seconds=1),
        )


def test_load_frozen_source_fetch_execution_request() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-frozen-request")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_ATTEMPT_NOT_RUNNING"):
        load_frozen_source_fetch_execution_request(
            organization_id=organization.id,
            source_fetch_attempt_id=attempt.id,
        )
    _begin_fetch(organization=organization, attempt=attempt)
    request = load_frozen_source_fetch_execution_request(
        organization_id=organization.id,
        source_fetch_attempt_id=attempt.id,
    )
    assert request.fetch_attempt_ref == str(attempt.id)
    assert request.provider_binding_ref == str(binding.id)
    assert request.discovery_source_id == run.source_id
    assert request.origin_source_id == binding.source_id
    assert request.source_ref == SOURCE_REF
    assert request.source_uri == _frozen_ref_document(candidate, SOURCE_REF)["source_uri"]


def test_fail_production_source_fetch_attempt_settles_ledger() -> None:
    organization, binding, study, run, candidate, admission = _fetch_graph(
        "source-fetch-fail-terminal"
    )
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    _begin_fetch(organization=organization, attempt=attempt)

    study.refresh_from_db()
    charged_before = study.charged_cost_micros
    settled = fail_production_source_fetch_attempt(
        organization_id=organization.id,
        operation_key=attempt.operation_key,
        status=SearchAttemptStatus.FAILED_TERMINAL,
        error_code="NO_SOCKET_CONFORMANCE_PROVIDER",
    )
    assert settled.status == SearchAttemptStatus.FAILED_TERMINAL
    assert settled.error_code == "NO_SOCKET_CONFORMANCE_PROVIDER"
    assert settled.charged_cost_micros == attempt.reserved_cost_micros
    assert settled.ledger_completed_at is not None

    study.refresh_from_db()
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros == charged_before + attempt.reserved_cost_micros

    replay = fail_production_source_fetch_attempt(
        organization_id=organization.id,
        operation_key=attempt.operation_key,
        status=SearchAttemptStatus.FAILED_TERMINAL,
        error_code="NO_SOCKET_CONFORMANCE_PROVIDER",
    )
    assert replay.id == settled.id
    assert replay.ledger_completed_at == settled.ledger_completed_at


def test_fail_production_source_fetch_requires_running_attempt() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-fail-not-running")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_ATTEMPT_NOT_RUNNING"):
        fail_production_source_fetch_attempt(
            organization_id=organization.id,
            operation_key=attempt.operation_key,
            status=SearchAttemptStatus.FAILED_TERMINAL,
            error_code="NO_SOCKET_CONFORMANCE_PROVIDER",
        )


def test_commit_source_fetch_receipt_sinks_verified_evidence(tmp_path) -> None:
    organization, binding, study, run, candidate, admission = _fetch_graph(
        "source-fetch-commit-verified"
    )
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)

    evidence = _commit_fetch(
        organization=organization,
        attempt=attempt,
        store=store,
        verifier=verifier,
        staged_result=staged_result,
    )

    attempt.refresh_from_db()
    assert attempt.status == SearchAttemptStatus.SUCCEEDED
    assert attempt.ledger_completed_at is not None
    assert attempt.staged_result_ref == staged_result["staged_result_ref"]
    assert attempt.provider_receipt_payload_hash == snapshot.provider_receipt_payload_hash

    assert evidence.fetch_receipt_verified is True
    assert evidence.evidence_level == EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
    assert evidence.source_fetch_attempt_id == attempt.id
    assert evidence.source_document == {
        "document_id": snapshot.document_id,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_ref": attempt.source_ref,
        "source_uri": snapshot.source_uri,
        "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        "source_content_hash": snapshot.snapshot_hash,
        "sanitized_content_hash": snapshot.sanitized_text_hash,
        "persisted_personal_data": False,
        "redaction_policy_version": binding.redaction_policy_version,
    }
    assert evidence.source_document_hash == canonical_sha256(evidence.source_document)
    assert evidence.source_content_hash == snapshot.snapshot_hash
    assert evidence.sanitized_content_hash == snapshot.sanitized_text_hash
    assert evidence.personal_data_present is False
    assert evidence.simulation is False
    assert evidence.execution_mode == ExecutionMode.LIVE

    study.refresh_from_db()
    assert study.reserved_cost_micros == 0
    assert study.charged_cost_micros >= attempt.reserved_cost_micros


def test_commit_source_fetch_receipt_is_idempotent(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-commit-idempotent")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)
    first = _commit_fetch(
        organization=organization,
        attempt=attempt,
        store=store,
        verifier=verifier,
        staged_result=staged_result,
    )
    study.refresh_from_db()
    charged_before = study.charged_cost_micros
    # 重放同一 staged_result:attempt 已终态,fail-safe 拒绝,不产生重复 evidence、不重复收费。
    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_ATTEMPT_NOT_RUNNING"):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
        )
    assert (
        SourceEvidenceSnapshot.objects.filter(
            organization=organization,
            source_fetch_attempt=attempt,
        ).count()
        == 1
    )
    study.refresh_from_db()
    assert study.charged_cost_micros == charged_before
    assert first.id is not None


def test_commit_source_fetch_rejects_tampered_staged_blob(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-commit-tampered")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)
    staged_result["staged_result_hash"] = "sha256:" + "a" * 64

    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_STAGED_BLOB_READ_FAILED"):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
        )


def test_commit_source_fetch_rejects_unverified_provider_receipt(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-commit-unverified")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study, verify_receipt=False)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)

    with pytest.raises(
        MarketResearchConflict,
        match="LIVE_SOURCE_FETCH_RECEIPT_VERIFICATION_FAILED",
    ):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
        )


def test_commit_source_fetch_rejects_snapshot_binding_mismatch(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph(
        "source-fetch-commit-binding-mismatch"
    )
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
                overrides={"source_policy_hash": HASH_A},
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)

    with pytest.raises(MarketResearchScopeError, match="SOURCE_FETCH_SNAPSHOT_BINDING_MISMATCH"):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
        )


def test_commit_source_fetch_rejects_receipt_predating_network_start(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-commit-predates")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    payload = _fetch_snapshot_payload(
        attempt=attempt,
        run=run,
        binding=binding,
        study=study,
        verifier=verifier,
        captured_at=attempt.network_started_at - timedelta(seconds=1),
    )
    snapshot = SourceFetchSnapshotV1.model_validate_json(json.dumps(payload))
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)

    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_RECEIPT_PREDATES_NETWORK"):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
        )


def test_commit_source_fetch_rejects_actual_cost_above_reservation(tmp_path) -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-commit-cost")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt = _begin_fetch(organization=organization, attempt=attempt)
    verifier = _FetchVerifier(binding=binding, study=study)
    snapshot = SourceFetchSnapshotV1.model_validate_json(
        json.dumps(
            _fetch_snapshot_payload(
                attempt=attempt,
                run=run,
                binding=binding,
                study=study,
                verifier=verifier,
            )
        )
    )
    store = ImmutableEncryptedTransferStoreV1(root=tmp_path / "transfer-store")
    staged_result = _stage_snapshot(store=store, snapshot=snapshot)

    with pytest.raises(MarketResearchConflict, match="SOURCE_FETCH_ACTUAL_COST_INVALID"):
        _commit_fetch(
            organization=organization,
            attempt=attempt,
            store=store,
            verifier=verifier,
            staged_result=staged_result,
            actual_cost_micros=attempt.reserved_cost_micros + 1,
        )


def test_successful_source_fetch_attempt_requires_verified_evidence() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-model-lineage")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.completed_at = timezone.now()
    attempt.ledger_completed_at = timezone.now()
    attempt.staged_result_ref = "staged-result-1"
    attempt.staged_result_hash = "sha256:" + "b" * 64
    attempt.provider_receipt_payload_hash = "sha256:" + "c" * 64
    with pytest.raises(ValidationError) as error:
        attempt.full_clean()
    assert "source_evidence_snapshot" in error.value.message_dict


def test_fetch_verified_evidence_lineage_requires_exact_source_document() -> None:
    organization, binding, study, run, candidate, _ = _fetch_graph("source-fetch-evidence-lineage")
    attempt = _reserve_fetch(
        organization=organization,
        run=run,
        candidate=candidate,
        binding=binding,
    )
    frozen = _frozen_ref_document(candidate, SOURCE_REF)
    evidence = SourceEvidenceSnapshot(
        organization_id=organization.id,
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        correlation_id=attempt.correlation_id,
        candidate_observation=attempt.candidate_observation,
        source_fetch_attempt=attempt,
        receipt_lineage_kind=EvidenceReceiptLineageKind.SOURCE_FETCH,
        source_ref=SOURCE_REF,
        source_ref_document_hash=canonical_sha256(frozen),
        source_id=binding.source_id,
        document_id=frozen["document_id"],
        source_uri=frozen["source_uri"],
        source_policy_version=binding.source_policy_version,
        source_policy_hash=binding.source_policy_hash,
        authorization_basis=binding.authorization_basis,
        access_method=binding.access_method,
        captured_at=timezone.now(),
        media_type="application/pdf",
        evidence_level=EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        source_content_hash=HASH_B,
        sanitized_content="采购粉末冶金齿轮。",
        sanitized_content_hash="sha256:"
        + hashlib.sha256("采购粉末冶金齿轮。".encode()).hexdigest(),
        personal_data_present=False,
        fetch_receipt_verified=True,
        removed_contact_count=0,
        source_document={
            "document_id": frozen["document_id"],
            "source_id": binding.source_id,
            "source_policy_hash": binding.source_policy_hash,
            "source_ref": SOURCE_REF,
            "source_uri": frozen["source_uri"],
        },
        source_document_hash=attempt.source_document_hash,
    )
    snapshot_document = {
        "access_method": binding.access_method,
        "authorization_basis": binding.authorization_basis,
        "captured_at": evidence.captured_at.isoformat(),
        "document_id": frozen["document_id"],
        "expires_at": None,
        "fetch_receipt_verified": True,
        "media_type": "application/pdf",
        "personal_data_present": False,
        "published_at": None,
        "removed_contact_count": 0,
        "sanitized_content_hash": evidence.sanitized_content_hash,
        "source_content_hash": HASH_B,
        "source_id": binding.source_id,
        "source_policy_hash": binding.source_policy_hash,
        "source_policy_version": binding.source_policy_version,
        "source_ref": SOURCE_REF,
        "source_ref_document_hash": evidence.source_ref_document_hash,
        "source_uri": frozen["source_uri"],
        "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        "source_document_hash": attempt.source_document_hash,
    }
    evidence.snapshot_document = snapshot_document
    evidence.snapshot_hash = canonical_sha256(snapshot_document)
    with pytest.raises(ValidationError) as error:
        evidence.full_clean()
    # The reserved attempt is not a SUCCEEDED fetch attempt, so the verified
    # evidence is rejected on the attempt lineage before any hash checks.
    assert "source_fetch_attempt" in error.value.message_dict
    assert "source_document_hash" not in error.value.message_dict
