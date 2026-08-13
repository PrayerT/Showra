"""Durable preclaim and receipt for a related entity's target Search lineage.

The operation never accepts a company name, security code, USCC, URL, or
evidence text from its caller.  Its target term is derived from a committed
``RelatedEntityObservationAttempt``.  A second canonical Search run and its
signed CNInfo issuer-profile result may be attached only after the preclaim is
durable and only when both runs remain inside the same frozen Study.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import NoReturn
from uuid import UUID, uuid4

from django.db import transaction
from django.utils.dateparse import parse_datetime

from market_research.models import (
    CninfoIssuerProfileAttempt,
    LiveShadowStrategyAction,
    LiveShadowStrategyDecision,
    RelatedEntityNameKind,
    RelatedEntityObservationAttempt,
    RelatedEntityShortNameValidationAttempt,
    RelatedEntityShortNameValidationStatus,
    RelatedTargetDiscoveryAttempt,
    RelatedTargetLookupMode,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    canonical_sha256,
)
from market_research.related_entity_observation_exact_operation import (
    load_committed_related_entity_observation_v1,
)
from market_research.related_target_discovery_contracts import (
    RelatedTargetDiscoveryResultV1,
)
from market_research.services import (
    MarketResearchConflict,
    _assert_live_shadow_preflight,
    _database_now,
    _set_live_shadow_organization_context,
    complete_search_run,
    record_live_shadow_strategy_decision,
    start_search_run,
)
from providers.live_search_contracts import (
    LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    LiveRelatedTargetSearchQueryV1,
)


class RelatedTargetDiscoveryExactOperationConflict(MarketResearchConflict):
    """Stable fail-closed conflict for the target-discovery exact operation."""


@dataclass(frozen=True, slots=True)
class ReservedRelatedTargetDiscoveryV1:
    organization_id: UUID
    related_target_discovery_attempt_id: UUID
    receipt_ref: str
    authority_hash: str
    target_query_strategy_hash: str
    target_iteration_input_hash: str
    target_iteration_input_document: dict[str, object]
    target_query_hash: str
    target_query_document: dict[str, object]
    target_run_key: str
    target_round_number: int
    status: str
    provider_call_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CommittedRelatedTargetDiscoveryV1:
    organization_id: UUID
    related_target_discovery_attempt_id: UUID
    receipt_ref: str
    receipt_lineage_kind: str
    authority_hash: str
    lineage_hash: str
    result_hash: str
    related_entity_observation_id: UUID
    related_entity_observation_result_hash: str
    source_study_id: UUID
    source_search_run_id: UUID
    source_search_run_query_hash: str
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_text_span_set_hash: str
    study_multiround_authority_hash: str
    target_query_strategy_hash: str
    target_iteration_input_hash: str
    target_strategy_decision_id: UUID
    target_strategy_decision_hash: str
    source_span_ref: str
    source_span_text_hash: str
    target_search_run_id: UUID
    target_search_run_query_hash: str
    target_candidate_observation_id: UUID
    target_candidate_observation_hash: str
    target_profile_attempt_id: UUID
    target_profile_result_hash: str
    target_profile_allowlist_hash: str
    legal_name: str
    geographic_region: str
    official_domain_hint: str
    result: RelatedTargetDiscoveryResultV1
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class PreparedRelatedTargetSearchV1:
    organization_id: UUID
    related_target_discovery_attempt_id: UUID
    source_study_id: UUID
    source_search_run_id: UUID
    target_search_run_id: UUID
    target_round_number: int
    target_strategy_decision_id: UUID
    target_strategy_decision_hash: str
    target_query_strategy_hash: str
    target_iteration_input_hash: str
    authority_hash: str
    status: str
    provider_call_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


def _fail(code: str) -> NoReturn:
    raise RelatedTargetDiscoveryExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _span_projection(attempt: RelatedTargetDiscoveryAttempt) -> dict[str, object]:
    span_ref = attempt.related_entity_observation.result_document.get("span_ref")
    matches = [
        item
        for item in attempt.source_evidence_snapshot.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == span_ref
    ]
    if len(matches) != 1 or not isinstance(matches[0].get("text_hash"), str):
        _fail("RELATED_TARGET_SOURCE_SPAN_LINEAGE_INVALID")
    return matches[0]


def _stored_result(
    attempt: RelatedTargetDiscoveryAttempt,
) -> RelatedTargetDiscoveryResultV1:
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not attempt.result_document
        or not attempt.result_hash
        or canonical_sha256(attempt.result_document) != attempt.result_hash
    ):
        _fail("RELATED_TARGET_DISCOVERY_RESULT_NOT_COMMITTED")
    try:
        return RelatedTargetDiscoveryResultV1.model_validate_json(
            json.dumps(
                {**attempt.result_document, "result_hash": attempt.result_hash},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("RELATED_TARGET_DISCOVERY_RESULT_CORRUPT")


def _reserved_dto(
    attempt: RelatedTargetDiscoveryAttempt,
) -> ReservedRelatedTargetDiscoveryV1:
    return ReservedRelatedTargetDiscoveryV1(
        organization_id=attempt.organization_id,
        related_target_discovery_attempt_id=attempt.id,
        receipt_ref=attempt.receipt_ref,
        authority_hash=attempt.authority_hash,
        target_query_strategy_hash=attempt.target_query_strategy_hash,
        target_iteration_input_hash=attempt.target_iteration_input_hash,
        target_iteration_input_document=dict(attempt.target_iteration_input_document),
        target_query_hash=attempt.target_query_hash,
        target_query_document=dict(attempt.target_query_document),
        target_run_key=attempt.target_run_key,
        target_round_number=attempt.target_round_number,
        status=attempt.status,
    )


@transaction.atomic
def load_committed_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
) -> CommittedRelatedTargetDiscoveryV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        related_target_discovery_attempt_id,
        code="RELATED_TARGET_DISCOVERY_ATTEMPT_INVALID",
    )
    candidate_uuid = _uuid(
        target_candidate_observation_id,
        code="RELATED_TARGET_CANDIDATE_INVALID",
    )
    try:
        attempt = RelatedTargetDiscoveryAttempt.objects.select_related(
            "related_entity_observation",
            "study",
            "source_search_run__strategy_decision",
            "source_candidate_observation",
            "source_evidence_snapshot",
            "target_search_run",
            "target_candidate_observation__page_receipt__search_attempt",
            "target_profile_attempt__parent_search_attempt",
        ).get(id=attempt_uuid, organization_id=organization_uuid)
    except RelatedTargetDiscoveryAttempt.DoesNotExist:
        _fail("RELATED_TARGET_DISCOVERY_COMMITTED_RESULT_NOT_FOUND")
    if attempt.target_candidate_observation_id != candidate_uuid:
        _fail("RELATED_TARGET_DISCOVERY_CANDIDATE_LINEAGE_MISMATCH")
    try:
        attempt.full_clean()
    except Exception:
        _fail("RELATED_TARGET_DISCOVERY_COMMITTED_LINEAGE_INVALID")
    result = _stored_result(attempt)
    span = _span_projection(attempt)
    if (
        result.model_dump(mode="json", exclude={"result_hash"}) != attempt.result_document
        or result.authority_hash != attempt.authority_hash
        or result.lineage_hash != attempt.lineage_hash
    ):
        _fail("RELATED_TARGET_DISCOVERY_COMMITTED_LINEAGE_MISMATCH")
    return CommittedRelatedTargetDiscoveryV1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        receipt_ref=attempt.receipt_ref,
        receipt_lineage_kind="RELATED_TARGET_DISCOVERY",
        authority_hash=attempt.authority_hash,
        lineage_hash=attempt.lineage_hash,
        result_hash=attempt.result_hash,
        related_entity_observation_id=attempt.related_entity_observation_id,
        related_entity_observation_result_hash=(attempt.related_entity_observation_result_hash),
        source_study_id=attempt.study_id,
        source_search_run_id=attempt.source_search_run_id,
        source_search_run_query_hash=attempt.source_search_run_query_hash,
        source_candidate_observation_id=attempt.source_candidate_observation_id,
        source_candidate_observation_hash=attempt.source_candidate_observation_hash,
        source_evidence_snapshot_id=attempt.source_evidence_snapshot_id,
        source_evidence_snapshot_hash=attempt.source_evidence_snapshot_hash,
        source_text_span_set_hash=attempt.source_text_span_set_hash,
        study_multiround_authority_hash=attempt.study.multiround_authority_hash,
        target_query_strategy_hash=attempt.target_query_strategy_hash,
        target_iteration_input_hash=attempt.target_iteration_input_hash,
        target_strategy_decision_id=attempt.source_search_run.strategy_decision.id,
        target_strategy_decision_hash=(attempt.source_search_run.strategy_decision.decision_hash),
        source_span_ref=str(span["span_ref"]),
        source_span_text_hash=str(span["text_hash"]),
        target_search_run_id=attempt.target_search_run_id,
        target_search_run_query_hash=attempt.target_search_run.query_hash,
        target_candidate_observation_id=attempt.target_candidate_observation_id,
        target_candidate_observation_hash=(attempt.target_candidate_observation_hash),
        target_profile_attempt_id=attempt.target_profile_attempt_id,
        target_profile_result_hash=attempt.target_profile_result_hash,
        target_profile_allowlist_hash=attempt.target_profile_allowlist_hash,
        legal_name=attempt.legal_name,
        geographic_region=attempt.geographic_region,
        official_domain_hint=attempt.official_domain_hint,
        result=result,
    )


@transaction.atomic
def reserve_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_entity_observation_id: UUID | str,
) -> ReservedRelatedTargetDiscoveryV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    observation_uuid = _uuid(
        related_entity_observation_id,
        code="RELATED_TARGET_OBSERVATION_INVALID",
    )
    committed = load_committed_related_entity_observation_v1(
        organization_id=organization_uuid,
        observation_attempt_id=observation_uuid,
    )
    try:
        observation = RelatedEntityObservationAttempt.objects.select_related(
            "source_candidate_observation__search_run__study",
            "source_evidence_snapshot",
        ).get(id=observation_uuid, organization_id=organization_uuid)
    except RelatedEntityObservationAttempt.DoesNotExist:
        _fail("RELATED_TARGET_OBSERVATION_NOT_FOUND")
    source_candidate = observation.source_candidate_observation
    source_evidence = observation.source_evidence_snapshot
    source_run = source_candidate.search_run
    study = source_run.study
    checked_at = _database_now()
    _assert_live_shadow_preflight(study, checked_at=checked_at)
    if (
        source_run.status != SearchRunStatus.COMPLETED
        or committed.observation_result_hash != observation.result_hash
        or study.planned_round_count != 2
        or source_run.round_number != 1
    ):
        _fail("RELATED_TARGET_SOURCE_ROUND_NOT_ITERABLE")
    existing = (
        RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
        .filter(
            organization_id=organization_uuid,
            related_entity_observation=observation,
        )
        .first()
    )
    if existing is not None:
        try:
            existing.full_clean()
        except Exception:
            _fail("RELATED_TARGET_DISCOVERY_REPLAY_CONFLICT")
        return _reserved_dto(existing)

    attempt_id = uuid4()
    lookup_mode = (
        RelatedTargetLookupMode.CNINFO_EXACT_LEGAL_NAME
        if observation.target_name_kind == RelatedEntityNameKind.FULL_LEGAL_NAME
        else RelatedTargetLookupMode.CNINFO_DISCLOSED_NAME_SEARCH
    )
    attempt = RelatedTargetDiscoveryAttempt(
        id=attempt_id,
        organization_id=organization_uuid,
        correlation_id=source_run.correlation_id,
        related_entity_observation=observation,
        study=study,
        source_search_run=source_run,
        source_candidate_observation=source_candidate,
        source_evidence_snapshot=source_evidence,
        operation_key=f"related-target-discovery:{attempt_id}",
        receipt_ref=f"related-target-discovery-attempt:{attempt_id}",
        lookup_mode=lookup_mode,
        target_round_number=source_run.round_number + 1,
        target_run_key=f"live-search-run:{study.id}:round:{source_run.round_number + 1}",
        target_query_document={},
        target_query_hash="sha256:" + "0" * 64,
        target_query_strategy_hash="sha256:" + "0" * 64,
        target_iteration_input_document={},
        target_iteration_input_hash="sha256:" + "0" * 64,
        related_entity_observation_result_hash=observation.result_hash,
        source_search_run_query_hash=source_run.query_hash,
        source_candidate_observation_hash=source_candidate.observation_hash,
        source_evidence_snapshot_hash=source_evidence.snapshot_hash,
        source_text_span_set_hash=source_evidence.text_span_set_hash,
        authority_document={},
        authority_hash="sha256:" + "0" * 64,
        reserved_at=checked_at,
        status=SearchAttemptStatus.RESERVED,
        customer_side_effects=False,
        customer_write_operations=False,
    )
    target_query = attempt._expected_target_query()
    if target_query is None:
        _fail("RELATED_TARGET_QUERY_DERIVATION_FAILED")
    attempt.target_query_document = target_query
    attempt.target_query_hash = canonical_sha256(target_query)
    attempt.target_query_strategy_hash = canonical_sha256(attempt._expected_strategy_document())
    attempt.target_iteration_input_document = attempt._expected_iteration_input_document()
    attempt.target_iteration_input_hash = canonical_sha256(attempt.target_iteration_input_document)
    attempt.authority_document = attempt._expected_authority_document()
    attempt.authority_hash = canonical_sha256(attempt.authority_document)
    try:
        prior = source_run.strategy_decision
    except LiveShadowStrategyDecision.DoesNotExist:
        prior = None
    if prior is not None and (
        prior.action != "ITERATE"
        or prior.next_query_strategy_hash != attempt.target_query_strategy_hash
        or prior.next_scheduled_for.isoformat()
        != attempt._next_scheduled_for(study, attempt.target_round_number)
    ):
        _fail("RELATED_TARGET_STRATEGY_DECISION_CONFLICT")
    attempt.full_clean()
    attempt.save(force_insert=True)
    return _reserved_dto(attempt)


@transaction.atomic
def materialize_profile_validated_related_target_discovery_v2(
    *,
    organization_id: UUID | str,
    short_name_validation_attempt_id: UUID | str,
) -> CommittedRelatedTargetDiscoveryV1:
    """Materialize the frozen V1 discovery receipt after V2 profile validation."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    validation_uuid = _uuid(
        short_name_validation_attempt_id,
        code="RELATED_TARGET_SHORT_NAME_VALIDATION_INVALID",
    )
    try:
        validation = (
            RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "committed_observation",
                "study",
                "source_search_run__strategy_decision",
                "source_candidate_observation",
                "source_evidence_snapshot",
                "target_search_run",
                "target_candidate_observation",
                "target_profile_attempt__parent_search_attempt",
            )
            .get(id=validation_uuid, organization_id=organization_uuid)
        )
    except RelatedEntityShortNameValidationAttempt.DoesNotExist:
        _fail("RELATED_TARGET_SHORT_NAME_VALIDATION_NOT_FOUND")
    observation = validation.committed_observation
    if (
        validation.status
        not in {
            RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED,
            RelatedEntityShortNameValidationStatus.SUCCEEDED,
        }
        or observation is None
        or observation.status != SearchAttemptStatus.SUCCEEDED
        or observation.id != validation.predicted_observation_id
        or observation.result_hash != validation.predicted_observation_result_hash
        or validation.target_search_run is None
        or validation.target_candidate_observation is None
        or validation.target_profile_attempt is None
    ):
        _fail("RELATED_TARGET_SHORT_NAME_VALIDATION_NOT_COMMITTABLE")
    existing = RelatedTargetDiscoveryAttempt.objects.filter(
        id=validation.predicted_related_target_discovery_id,
        organization_id=organization_uuid,
    ).first()
    if existing is not None:
        if existing.short_name_validation_attempt_id != validation.id:
            _fail("RELATED_TARGET_SHORT_NAME_DISCOVERY_REPLAY_CONFLICT")
        if existing.status == SearchAttemptStatus.SUCCEEDED:
            return load_committed_related_target_discovery_v1(
                organization_id=organization_uuid,
                related_target_discovery_attempt_id=existing.id,
                target_candidate_observation_id=(validation.target_candidate_observation_id),
            )
        attempt = existing
    else:
        attempt = RelatedTargetDiscoveryAttempt(
            id=validation.predicted_related_target_discovery_id,
            organization_id=organization_uuid,
            correlation_id=validation.source_search_run.correlation_id,
            related_entity_observation=observation,
            short_name_validation_attempt=validation,
            study=validation.study,
            source_search_run=validation.source_search_run,
            source_candidate_observation=(validation.source_candidate_observation),
            source_evidence_snapshot=validation.source_evidence_snapshot,
            operation_key=(
                f"related-target-discovery:{validation.predicted_related_target_discovery_id}"
            ),
            receipt_ref=(
                "related-target-discovery-attempt:"
                f"{validation.predicted_related_target_discovery_id}"
            ),
            lookup_mode=RelatedTargetLookupMode.CNINFO_DISCLOSED_NAME_SEARCH,
            target_round_number=validation.target_round_number,
            target_run_key=validation.target_run_key,
            target_query_document=validation.target_query_document,
            target_query_hash=validation.target_query_hash,
            target_query_strategy_hash=(validation.target_query_strategy_hash),
            target_iteration_input_document=(validation.target_iteration_input_document),
            target_iteration_input_hash=validation.target_iteration_input_hash,
            related_entity_observation_result_hash=observation.result_hash,
            source_search_run_query_hash=validation.source_search_run_query_hash,
            source_candidate_observation_hash=(validation.source_candidate_observation_hash),
            source_evidence_snapshot_hash=validation.source_snapshot_hash,
            source_text_span_set_hash=validation.source_text_span_set_hash,
            authority_document=validation.related_target_authority_document,
            authority_hash=validation.related_target_authority_hash,
            reserved_at=validation.reserved_at,
            status=SearchAttemptStatus.RESERVED,
            customer_side_effects=False,
            customer_write_operations=False,
        )
        try:
            attempt.full_clean()
        except Exception:
            _fail("RELATED_TARGET_SHORT_NAME_DISCOVERY_REBUILD_INVALID")
        attempt.save(force_insert=True)
    begin_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        target_search_run_id=validation.target_search_run_id,
    )
    return commit_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        target_candidate_observation_id=validation.target_candidate_observation_id,
        target_profile_attempt_id=validation.target_profile_attempt_id,
    )


def _start_preclaimed_target_search_run(
    *,
    attempt: RelatedTargetDiscoveryAttempt,
    started_at: datetime,
) -> SearchRun:
    """Create round 2 only from the immutable target-discovery preclaim."""

    study = attempt.study
    binding = study.search_provider_binding
    scheduled_raw = attempt._next_scheduled_for(study, attempt.target_round_number)
    scheduled_for = parse_datetime(scheduled_raw) if scheduled_raw is not None else None
    if scheduled_for is None or scheduled_for.tzinfo is None:
        _fail("RELATED_TARGET_SCHEDULE_INVALID")
    scheduled_for = scheduled_for.astimezone(UTC)
    started_at = started_at.astimezone(UTC)
    if started_at < scheduled_for:
        _fail("RELATED_TARGET_SEARCH_STARTED_EARLY")
    try:
        query = LiveRelatedTargetSearchQueryV1.model_validate_json(
            json.dumps(
                attempt.target_query_document,
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("RELATED_TARGET_QUERY_INVALID")
    if (
        query.model_dump(mode="json") != attempt.target_query_document
        or query.contract_version != LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1
        or canonical_sha256(attempt.target_query_document) != attempt.target_query_hash
    ):
        _fail("RELATED_TARGET_QUERY_INVALID")
    existing = (
        SearchRun.objects.select_for_update(of=("self",))
        .filter(
            organization_id=attempt.organization_id,
            study=study,
            round_number=attempt.target_round_number,
        )
        .first()
    )
    if existing is not None:
        if (
            existing.run_key != attempt.target_run_key
            or existing.scheduled_for != scheduled_for
            or existing.query_document != attempt.target_query_document
            or existing.query_hash != attempt.target_query_hash
            or existing.query_strategy_hash != attempt.target_query_strategy_hash
            or existing.provider_binding_id != binding.id
            or existing.query_contract_version != LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1
            or existing.initial_cursor is not None
        ):
            _fail("RELATED_TARGET_SEARCH_RUN_REPLAY_CONFLICT")
        try:
            existing.full_clean()
        except Exception:
            _fail("RELATED_TARGET_SEARCH_RUN_REPLAY_INVALID")
        return existing
    return start_search_run(
        organization_id=attempt.organization_id,
        study_id=study.id,
        provider_binding_id=binding.id,
        run_key=attempt.target_run_key,
        round_number=attempt.target_round_number,
        scheduled_for=scheduled_for,
        query_strategy_hash=attempt.target_query_strategy_hash,
        query_contract_version=LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
        query_document=attempt.target_query_document,
        initial_cursor=None,
        started_at=started_at,
        correlation_id=attempt.correlation_id,
    )


@transaction.atomic
def prepare_related_target_search_round_v1(
    *,
    organization_id: UUID | str,
    related_entity_observation_id: UUID | str,
) -> PreparedRelatedTargetSearchV1:
    """Complete round 1, preclaim round 2, persist ITERATE, then attach START.

    This phase performs database work only.  The transaction commits the
    observation-bound query authority, strategy decision, target SearchRun,
    and meta-operation START before any Provider or network call is allowed.
    """

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    observation_uuid = _uuid(
        related_entity_observation_id,
        code="RELATED_TARGET_OBSERVATION_INVALID",
    )
    try:
        observation = RelatedEntityObservationAttempt.objects.select_related(
            "source_candidate_observation__search_run",
        ).get(id=observation_uuid, organization_id=organization_uuid)
    except RelatedEntityObservationAttempt.DoesNotExist:
        _fail("RELATED_TARGET_OBSERVATION_NOT_FOUND")
    source_run = observation.source_candidate_observation.search_run
    if source_run.status == SearchRunStatus.RUNNING:
        source_run = complete_search_run(
            organization_id=organization_uuid,
            search_run_id=source_run.id,
        )
    if source_run.status != SearchRunStatus.COMPLETED:
        _fail("RELATED_TARGET_SOURCE_ROUND_NOT_COMPLETED")
    reserved = reserve_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_entity_observation_id=observation.id,
    )
    attempt = (
        RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
        .select_related(
            "study__search_provider_binding",
            "source_search_run",
            "related_entity_observation",
            "source_candidate_observation",
            "source_evidence_snapshot",
        )
        .get(id=reserved.related_target_discovery_attempt_id)
    )
    scheduled_raw = attempt._next_scheduled_for(
        attempt.study,
        attempt.target_round_number,
    )
    scheduled_for = parse_datetime(scheduled_raw) if scheduled_raw is not None else None
    if scheduled_for is None or scheduled_for.tzinfo is None:
        _fail("RELATED_TARGET_SCHEDULE_INVALID")
    now = _database_now()
    decision = record_live_shadow_strategy_decision(
        organization_id=organization_uuid,
        search_run_id=source_run.id,
        action=LiveShadowStrategyAction.ITERATE,
        reason_codes=["RELATED_ENTITY_TARGET_DISCOVERY_REQUIRED"],
        decision_input_document=attempt.target_iteration_input_document,
        evaluated_at=now,
        next_query_strategy_hash=attempt.target_query_strategy_hash,
        next_scheduled_for=scheduled_for,
    )
    target_run = _start_preclaimed_target_search_run(
        attempt=attempt,
        started_at=now,
    )
    started = begin_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        target_search_run_id=target_run.id,
    )
    return PreparedRelatedTargetSearchV1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        source_study_id=attempt.study_id,
        source_search_run_id=source_run.id,
        target_search_run_id=target_run.id,
        target_round_number=attempt.target_round_number,
        target_strategy_decision_id=decision.id,
        target_strategy_decision_hash=decision.decision_hash,
        target_query_strategy_hash=attempt.target_query_strategy_hash,
        target_iteration_input_hash=attempt.target_iteration_input_hash,
        authority_hash=attempt.authority_hash,
        status=started.status,
    )


@transaction.atomic
def begin_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_search_run_id: UUID | str,
) -> ReservedRelatedTargetDiscoveryV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        related_target_discovery_attempt_id,
        code="RELATED_TARGET_DISCOVERY_ATTEMPT_INVALID",
    )
    target_run_uuid = _uuid(
        target_search_run_id,
        code="RELATED_TARGET_SEARCH_RUN_INVALID",
    )
    try:
        attempt = (
            RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "related_entity_observation",
                "study",
                "source_search_run",
                "source_candidate_observation",
                "source_evidence_snapshot",
            )
            .get(id=attempt_uuid, organization_id=organization_uuid)
        )
        target_run = SearchRun.objects.select_for_update(of=("self",)).get(
            id=target_run_uuid,
            organization_id=organization_uuid,
        )
    except (RelatedTargetDiscoveryAttempt.DoesNotExist, SearchRun.DoesNotExist):
        _fail("RELATED_TARGET_DISCOVERY_START_LINEAGE_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.RUNNING:
        if attempt.target_search_run_id != target_run.id:
            _fail("RELATED_TARGET_DISCOVERY_START_REPLAY_CONFLICT")
        return _reserved_dto(attempt)
    if attempt.status != SearchAttemptStatus.RESERVED:
        _fail("RELATED_TARGET_DISCOVERY_NOT_RESERVED")
    attempt.target_search_run = target_run
    attempt.started_at = _database_now()
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "target_search_run",
            "started_at",
            "status",
            "updated_at",
        ]
    )
    return _reserved_dto(attempt)


@transaction.atomic
def commit_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
    target_profile_attempt_id: UUID | str,
) -> CommittedRelatedTargetDiscoveryV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        related_target_discovery_attempt_id,
        code="RELATED_TARGET_DISCOVERY_ATTEMPT_INVALID",
    )
    candidate_uuid = _uuid(
        target_candidate_observation_id,
        code="RELATED_TARGET_CANDIDATE_INVALID",
    )
    profile_uuid = _uuid(
        target_profile_attempt_id,
        code="RELATED_TARGET_PROFILE_ATTEMPT_INVALID",
    )
    try:
        attempt = (
            RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "related_entity_observation",
                "study",
                "source_search_run",
                "source_candidate_observation",
                "source_evidence_snapshot",
                "target_search_run",
            )
            .get(id=attempt_uuid, organization_id=organization_uuid)
        )
        candidate = SearchCandidateObservation.objects.select_related(
            "page_receipt__search_attempt",
        ).get(id=candidate_uuid, organization_id=organization_uuid)
        profile = CninfoIssuerProfileAttempt.objects.select_related(
            "parent_search_attempt",
        ).get(id=profile_uuid, organization_id=organization_uuid)
    except (
        RelatedTargetDiscoveryAttempt.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        CninfoIssuerProfileAttempt.DoesNotExist,
    ):
        _fail("RELATED_TARGET_DISCOVERY_COMMIT_LINEAGE_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        return load_committed_related_target_discovery_v1(
            organization_id=organization_uuid,
            related_target_discovery_attempt_id=attempt.id,
            target_candidate_observation_id=candidate_uuid,
        )
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("RELATED_TARGET_DISCOVERY_NOT_RUNNING")
    profile_result = profile.result_document
    attempt.target_candidate_observation = candidate
    attempt.target_profile_attempt = profile
    attempt.target_candidate_observation_hash = candidate.observation_hash
    attempt.target_profile_result_hash = profile.result_hash
    attempt.target_profile_allowlist_hash = str(profile_result.get("allowlisted_profile_hash", ""))
    attempt.legal_name = str(profile_result.get("legal_name", ""))
    attempt.geographic_region = str(profile_result.get("geographic_region", ""))
    attempt.official_domain_hint = str(profile_result.get("official_domain_hint", ""))
    attempt.completed_at = _database_now()
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.lineage_document = attempt._expected_lineage_document()
    attempt.lineage_hash = canonical_sha256(attempt.lineage_document)
    attempt.result_document = attempt._expected_result_document()
    attempt.result_hash = canonical_sha256(attempt.result_document)
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "target_candidate_observation",
            "target_profile_attempt",
            "target_candidate_observation_hash",
            "target_profile_result_hash",
            "target_profile_allowlist_hash",
            "legal_name",
            "geographic_region",
            "official_domain_hint",
            "completed_at",
            "status",
            "lineage_document",
            "lineage_hash",
            "result_document",
            "result_hash",
            "updated_at",
        ]
    )
    return load_committed_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.id,
        target_candidate_observation_id=candidate.id,
    )


@transaction.atomic
def fail_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    status: str,
    error_code: str,
) -> ReservedRelatedTargetDiscoveryV1:
    """Terminalize an exhausted/ambiguous target lane without creating facts.

    Retryable Search/Profile failures deliberately leave this meta-operation
    RUNNING: their own durable attempt ledgers decide whether a later attempt
    may execute.  This function is only for a pre-I/O cancellation or a final
    no-candidate/ambiguous outcome after that retry policy is exhausted.
    """

    if status not in {
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
        SearchAttemptStatus.CANCELLED,
    }:
        _fail("RELATED_TARGET_DISCOVERY_FAILURE_STATUS_INVALID")
    if (
        not isinstance(error_code, str)
        or not error_code
        or error_code != error_code.strip().upper()
        or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_" for character in error_code)
    ):
        _fail("RELATED_TARGET_DISCOVERY_FAILURE_CODE_INVALID")
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        related_target_discovery_attempt_id,
        code="RELATED_TARGET_DISCOVERY_ATTEMPT_INVALID",
    )
    try:
        attempt = (
            RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "related_entity_observation",
                "study",
                "source_search_run",
                "source_candidate_observation",
                "source_evidence_snapshot",
                "target_search_run",
            )
            .get(id=attempt_uuid, organization_id=organization_uuid)
        )
    except RelatedTargetDiscoveryAttempt.DoesNotExist:
        _fail("RELATED_TARGET_DISCOVERY_ATTEMPT_NOT_FOUND")
    if attempt.status == status:
        if attempt.error_code == error_code:
            return _reserved_dto(attempt)
        _fail("RELATED_TARGET_DISCOVERY_FAILURE_REPLAY_CONFLICT")
    expected_prior = (
        SearchAttemptStatus.RESERVED
        if status == SearchAttemptStatus.CANCELLED
        else SearchAttemptStatus.RUNNING
    )
    if attempt.status != expected_prior:
        _fail("RELATED_TARGET_DISCOVERY_FAILURE_TRANSITION_INVALID")
    attempt.completed_at = _database_now()
    attempt.status = status
    attempt.error_code = error_code
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "completed_at",
            "status",
            "error_code",
            "updated_at",
        ]
    )
    return _reserved_dto(attempt)


__all__ = [
    "CommittedRelatedTargetDiscoveryV1",
    "PreparedRelatedTargetSearchV1",
    "RelatedTargetDiscoveryExactOperationConflict",
    "ReservedRelatedTargetDiscoveryV1",
    "begin_related_target_discovery_v1",
    "commit_related_target_discovery_v1",
    "fail_related_target_discovery_v1",
    "load_committed_related_target_discovery_v1",
    "materialize_profile_validated_related_target_discovery_v2",
    "prepare_related_target_search_round_v1",
    "reserve_related_target_discovery_v1",
]
