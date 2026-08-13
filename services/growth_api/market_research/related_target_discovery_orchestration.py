"""Production composition for one observation-bound CNInfo target discovery.

The database-only preparation phase commits round-2 authority and START before
this module invokes the existing canonical CNInfo Search orchestration.  The
target company name is never accepted from the caller: it is recovered only
from the committed related-entity observation and the signed issuer profile.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NoReturn
from uuid import UUID

from django.db import transaction

from market_research.cninfo_canonical_orchestration import (
    execute_cninfo_canonical_search_exact_operation_v1,
    preflight_cninfo_canonical_search_exact_operation_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    RelatedEntityObservationAttempt,
    RelatedTargetDiscoveryAttempt,
    RelatedTargetLookupMode,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchPageReceipt,
    SearchRunStatus,
    SourceFetchAttempt,
    canonical_sha256,
)
from market_research.related_target_discovery_exact_operation import (
    CommittedRelatedTargetDiscoveryV1,
    PreparedRelatedTargetSearchV1,
    commit_related_target_discovery_v1,
    fail_related_target_discovery_v1,
    load_committed_related_target_discovery_v1,
    prepare_related_target_search_round_v1,
)
from market_research.services import (
    MarketResearchConflict,
    _set_live_shadow_organization_context,
    complete_search_run,
)


class RelatedTargetDiscoveryOrchestrationConflict(MarketResearchConflict):
    """Stable sanitized orchestration failure."""


@dataclass(frozen=True, slots=True)
class RelatedTargetDiscoveryExecutionOutcomeV1:
    organization_id: UUID
    related_target_discovery_attempt_id: UUID
    related_entity_observation_id: UUID
    source_search_run_id: UUID
    target_search_run_id: UUID | None
    target_strategy_decision_id: UUID | None
    target_candidate_observation_id: UUID | None
    target_profile_attempt_id: UUID | None
    authority_hash: str
    result_hash: str
    state: str
    committed: CommittedRelatedTargetDiscoveryV1 | None
    provider_call_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class RelatedTargetDiscoveryPreflightV1:
    organization_id: UUID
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
    target_round_number: int
    target_query_contract_version: str
    target_query_hash: str
    provider_binding_id: UUID
    provider_admission_id: UUID
    provider_registry_snapshot_hash: str
    preflight_hash: str
    state: str = "READY"
    network_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


def _fail(code: str) -> NoReturn:
    raise RelatedTargetDiscoveryOrchestrationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _durable_provider_call_count(attempt: RelatedTargetDiscoveryAttempt) -> int:
    if attempt.target_search_run_id is None:
        return 0
    search_count = SearchAttempt.objects.filter(
        organization_id=attempt.organization_id,
        search_run_id=attempt.target_search_run_id,
        network_started_at__isnull=False,
    ).count()
    profile_count = CninfoIssuerProfileAttempt.objects.filter(
        organization_id=attempt.organization_id,
        parent_search_attempt__search_run_id=attempt.target_search_run_id,
        network_started_at__isnull=False,
    ).count()
    return search_count + profile_count


def _terminal_outcome(
    *,
    attempt: RelatedTargetDiscoveryAttempt,
    provider_call_count: int,
) -> RelatedTargetDiscoveryExecutionOutcomeV1:
    return RelatedTargetDiscoveryExecutionOutcomeV1(
        organization_id=attempt.organization_id,
        related_target_discovery_attempt_id=attempt.id,
        related_entity_observation_id=attempt.related_entity_observation_id,
        source_search_run_id=attempt.source_search_run_id,
        target_search_run_id=attempt.target_search_run_id,
        target_strategy_decision_id=(
            attempt.source_search_run.strategy_decision.id
            if attempt.target_search_run_id is not None
            else None
        ),
        target_candidate_observation_id=None,
        target_profile_attempt_id=None,
        authority_hash=attempt.authority_hash,
        result_hash="",
        state=attempt.status,
        committed=None,
        provider_call_count=max(
            provider_call_count,
            _durable_provider_call_count(attempt),
        ),
    )


def _committed_outcome(
    *,
    committed: CommittedRelatedTargetDiscoveryV1,
    provider_call_count: int,
    state: str,
) -> RelatedTargetDiscoveryExecutionOutcomeV1:
    return RelatedTargetDiscoveryExecutionOutcomeV1(
        organization_id=committed.organization_id,
        related_target_discovery_attempt_id=(committed.related_target_discovery_attempt_id),
        related_entity_observation_id=committed.related_entity_observation_id,
        source_search_run_id=committed.source_search_run_id,
        target_search_run_id=committed.target_search_run_id,
        target_strategy_decision_id=committed.target_strategy_decision_id,
        target_candidate_observation_id=committed.target_candidate_observation_id,
        target_profile_attempt_id=committed.target_profile_attempt_id,
        authority_hash=committed.authority_hash,
        result_hash=committed.result_hash,
        state=state,
        committed=committed,
        provider_call_count=max(
            provider_call_count,
            SearchAttempt.objects.filter(
                organization_id=committed.organization_id,
                search_run_id=committed.target_search_run_id,
                network_started_at__isnull=False,
            ).count()
            + CninfoIssuerProfileAttempt.objects.filter(
                organization_id=committed.organization_id,
                parent_search_attempt__search_run_id=committed.target_search_run_id,
                network_started_at__isnull=False,
            ).count(),
        ),
    )


@transaction.atomic
def _load_attempt_for_observation(
    *,
    organization_id: UUID,
    observation_id: UUID,
) -> RelatedTargetDiscoveryAttempt | None:
    _set_live_shadow_organization_context(organization_id)
    return (
        RelatedTargetDiscoveryAttempt.objects.select_related(
            "source_search_run__strategy_decision",
            "target_search_run",
        )
        .filter(
            organization_id=organization_id,
            related_entity_observation_id=observation_id,
        )
        .first()
    )


@transaction.atomic
def preflight_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_entity_observation_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> RelatedTargetDiscoveryPreflightV1:
    """Validate the exact follow-up lane without writes or network requests."""

    from market_research.related_entity_observation_exact_operation import (
        load_committed_related_entity_observation_v1,
    )
    from providers.live_search_contracts import (
        LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
    )

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    observation_uuid = _uuid(
        related_entity_observation_id,
        code="RELATED_TARGET_OBSERVATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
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
    source_run = source_candidate.search_run
    study = source_run.study
    if (
        committed.observation_result_hash != observation.result_hash
        or source_run.status not in {SearchRunStatus.RUNNING, SearchRunStatus.COMPLETED}
        or study.planned_round_count != 2
        or source_run.round_number != 1
        or not study.multiround_authority_hash
    ):
        _fail("RELATED_TARGET_SOURCE_ROUND_NOT_ITERABLE")
    if (
        SearchAttempt.objects.filter(
            search_run=source_run,
            status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
        ).exists()
        or SourceFetchAttempt.objects.filter(
            search_run=source_run,
            status__in=[SearchAttemptStatus.RESERVED, SearchAttemptStatus.RUNNING],
        ).exists()
    ):
        _fail("RELATED_TARGET_SOURCE_ROUND_NOT_SETTLED")
    for receipt in SearchPageReceipt.objects.filter(search_run=source_run).only(
        "id",
        "accepted_hit_count",
    ):
        if (
            SearchCandidateObservation.objects.filter(
                search_run=source_run,
                page_receipt=receipt,
            ).count()
            != receipt.accepted_hit_count
        ):
            _fail("RELATED_TARGET_SOURCE_CANDIDATE_LEDGER_INCOMPLETE")
    target_round = source_run.round_number + 1
    query_probe = RelatedTargetDiscoveryAttempt(
        organization_id=organization_uuid,
        related_entity_observation=observation,
        study=study,
        source_search_run=source_run,
        source_candidate_observation=source_candidate,
        source_evidence_snapshot=observation.source_evidence_snapshot,
        target_round_number=target_round,
    )
    target_query = query_probe._expected_target_query()
    if target_query is None:
        _fail("RELATED_TARGET_QUERY_DERIVATION_FAILED")
    provider = preflight_cninfo_canonical_search_exact_operation_v1(
        organization_id=organization_uuid,
        study_id=study.id,
        round_number=target_round,
        environment=environment,
        transport=transport,
    )
    projection: dict[str, object] = {
        "schema_version": "showra.related-target-discovery-preflight.v1",
        "organization_ref": str(organization_uuid),
        "related_entity_observation_ref": str(observation.id),
        "related_entity_observation_result_hash": observation.result_hash,
        "source_study_ref": str(study.id),
        "source_search_run_ref": str(source_run.id),
        "source_search_run_query_hash": source_run.query_hash,
        "source_candidate_observation_ref": str(source_candidate.id),
        "source_candidate_observation_hash": source_candidate.observation_hash,
        "source_evidence_snapshot_ref": str(observation.source_evidence_snapshot_id),
        "source_evidence_snapshot_hash": observation.source_evidence_snapshot.snapshot_hash,
        "source_text_span_set_hash": observation.source_evidence_snapshot.text_span_set_hash,
        "study_multiround_authority_hash": study.multiround_authority_hash,
        "target_round_number": target_round,
        "target_query_contract_version": LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
        "target_query_hash": canonical_sha256(target_query),
        "provider_binding_ref": str(provider.provider_binding_id),
        "provider_admission_ref": str(provider.provider_admission_id),
        "provider_registry_snapshot_hash": provider.provider_registry_snapshot_hash,
        "network_request_count": 0,
        "database_write_count": 0,
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    return RelatedTargetDiscoveryPreflightV1(
        organization_id=organization_uuid,
        related_entity_observation_id=observation.id,
        related_entity_observation_result_hash=observation.result_hash,
        source_study_id=study.id,
        source_search_run_id=source_run.id,
        source_search_run_query_hash=source_run.query_hash,
        source_candidate_observation_id=source_candidate.id,
        source_candidate_observation_hash=source_candidate.observation_hash,
        source_evidence_snapshot_id=observation.source_evidence_snapshot_id,
        source_evidence_snapshot_hash=observation.source_evidence_snapshot.snapshot_hash,
        source_text_span_set_hash=observation.source_evidence_snapshot.text_span_set_hash,
        study_multiround_authority_hash=study.multiround_authority_hash,
        target_round_number=target_round,
        target_query_contract_version=LIVE_RELATED_TARGET_SEARCH_QUERY_VERSION_V1,
        target_query_hash=canonical_sha256(target_query),
        provider_binding_id=provider.provider_binding_id,
        provider_admission_id=provider.provider_admission_id,
        provider_registry_snapshot_hash=provider.provider_registry_snapshot_hash,
        preflight_hash=canonical_sha256(projection),
    )


@transaction.atomic
def _resolve_target_profile_pair(
    *,
    organization_id: UUID,
    prepared: PreparedRelatedTargetSearchV1,
    search_attempt_id: UUID,
    candidate_ids: tuple[UUID, ...],
) -> tuple[SearchCandidateObservation, CninfoIssuerProfileAttempt] | None:
    _set_live_shadow_organization_context(organization_id)
    attempt = (
        RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
        .select_related("related_entity_observation", "target_search_run")
        .get(
            id=prepared.related_target_discovery_attempt_id,
            organization_id=organization_id,
        )
    )
    if (
        attempt.status != SearchAttemptStatus.RUNNING
        or attempt.target_search_run_id != prepared.target_search_run_id
    ):
        _fail("RELATED_TARGET_DISCOVERY_NOT_RUNNING")
    candidates = tuple(
        SearchCandidateObservation.objects.select_related(
            "page_receipt__search_attempt",
        )
        .filter(
            id__in=candidate_ids,
            organization_id=organization_id,
            search_run_id=prepared.target_search_run_id,
            page_receipt__search_attempt_id=search_attempt_id,
        )
        .order_by("id")
    )
    candidate_by_ref = {candidate.provider_candidate_ref: candidate for candidate in candidates}
    profiles = tuple(
        CninfoIssuerProfileAttempt.objects.filter(
            organization_id=organization_id,
            parent_search_attempt_id=search_attempt_id,
            canonical_candidate_ref__in=tuple(candidate_by_ref),
            status=SearchAttemptStatus.SUCCEEDED,
            provider_receipt_verified=True,
        ).order_by("id")
    )
    matches: list[tuple[SearchCandidateObservation, CninfoIssuerProfileAttempt]] = []
    for profile in profiles:
        candidate = candidate_by_ref.get(profile.canonical_candidate_ref)
        result = profile.result_document
        if candidate is None or not isinstance(result, dict):
            continue
        observed_name = attempt.related_entity_observation.target_mention
        exact_name = (
            result.get("legal_name") == observed_name
            if attempt.lookup_mode == RelatedTargetLookupMode.CNINFO_EXACT_LEGAL_NAME
            else result.get("security_short_name") == observed_name
        )
        if (
            exact_name
            and candidate.legal_name_hint == result.get("legal_name")
            and candidate.jurisdiction_hint == result.get("geographic_region")
            and profile.result_hash
            and result.get("allowlisted_profile_hash")
            and result.get("official_domain_hint")
        ):
            matches.append((candidate, profile))
    if not matches:
        return None
    if len(matches) != 1:
        _fail("RELATED_TARGET_PROFILE_MATCH_AMBIGUOUS")
    return matches[0]


@transaction.atomic
def _terminalize_target_lane(
    *,
    organization_id: UUID,
    prepared: PreparedRelatedTargetSearchV1,
    status: str,
    error_code: str,
) -> RelatedTargetDiscoveryAttempt:
    _set_live_shadow_organization_context(organization_id)
    attempt = (
        RelatedTargetDiscoveryAttempt.objects.select_for_update(of=("self",))
        .select_related(
            "related_entity_observation",
            "study",
            "source_search_run__strategy_decision",
            "source_candidate_observation",
            "source_evidence_snapshot",
            "target_search_run",
        )
        .get(
            id=prepared.related_target_discovery_attempt_id,
            organization_id=organization_id,
        )
    )
    target_run = attempt.target_search_run
    if target_run is not None and target_run.status == SearchRunStatus.RUNNING:
        try:
            complete_search_run(
                organization_id=organization_id,
                search_run_id=target_run.id,
                error_code=error_code,
            )
        except Exception:
            # The target SearchAttempt ledger remains the authority for an
            # in-flight/ambiguous network result.  The meta-operation must not
            # stay RUNNING merely because the SearchRun cannot yet close.
            status = SearchAttemptStatus.AMBIGUOUS
            error_code = "RELATED_TARGET_SEARCH_RUN_RECONCILIATION_REQUIRED"
    fail_related_target_discovery_v1(
        organization_id=organization_id,
        related_target_discovery_attempt_id=attempt.id,
        status=status,
        error_code=error_code,
    )
    attempt.refresh_from_db()
    return attempt


def execute_related_target_discovery_v1(
    *,
    organization_id: UUID | str,
    related_entity_observation_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> RelatedTargetDiscoveryExecutionOutcomeV1:
    """Execute the exact round-2 Search and commit its unique profile lineage."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_TARGET_ORGANIZATION_INVALID",
    )
    observation_uuid = _uuid(
        related_entity_observation_id,
        code="RELATED_TARGET_OBSERVATION_INVALID",
    )
    existing = _load_attempt_for_observation(
        organization_id=organization_uuid,
        observation_id=observation_uuid,
    )
    if existing is not None and existing.status == SearchAttemptStatus.SUCCEEDED:
        committed = load_committed_related_target_discovery_v1(
            organization_id=organization_uuid,
            related_target_discovery_attempt_id=existing.id,
            target_candidate_observation_id=existing.target_candidate_observation_id,
        )
        return _committed_outcome(
            committed=committed,
            provider_call_count=0,
            state="ALREADY_COMMITTED",
        )
    if existing is not None and existing.status in {
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
        SearchAttemptStatus.CANCELLED,
    }:
        return _terminal_outcome(attempt=existing, provider_call_count=0)

    prepared = prepare_related_target_search_round_v1(
        organization_id=organization_uuid,
        related_entity_observation_id=observation_uuid,
    )
    provider_call_count = 0
    try:
        search = execute_cninfo_canonical_search_exact_operation_v1(
            organization_id=organization_uuid,
            study_id=prepared.source_study_id,
            round_number=prepared.target_round_number,
            environment=environment,
            transport=transport,
        )
        provider_call_count = search.provider_call_count
        pair = _resolve_target_profile_pair(
            organization_id=organization_uuid,
            prepared=prepared,
            search_attempt_id=search.search_attempt_id,
            candidate_ids=search.candidate_observation_ids,
        )
        complete_search_run(
            organization_id=organization_uuid,
            search_run_id=prepared.target_search_run_id,
        )
        if pair is None:
            terminal = _terminalize_target_lane(
                organization_id=organization_uuid,
                prepared=prepared,
                status=SearchAttemptStatus.FAILED_TERMINAL,
                error_code="RELATED_TARGET_PROFILE_NOT_FOUND",
            )
            return _terminal_outcome(
                attempt=terminal,
                provider_call_count=provider_call_count,
            )
        candidate, profile = pair
        committed = commit_related_target_discovery_v1(
            organization_id=organization_uuid,
            related_target_discovery_attempt_id=(prepared.related_target_discovery_attempt_id),
            target_candidate_observation_id=candidate.id,
            target_profile_attempt_id=profile.id,
        )
        return _committed_outcome(
            committed=committed,
            provider_call_count=provider_call_count,
            state="COMMITTED",
        )
    except Exception as exc:
        try:
            terminal = _terminalize_target_lane(
                organization_id=organization_uuid,
                prepared=prepared,
                status=SearchAttemptStatus.AMBIGUOUS,
                error_code="RELATED_TARGET_EXECUTION_AMBIGUOUS",
            )
        except Exception as settlement_error:
            try:
                fail_related_target_discovery_v1(
                    organization_id=organization_uuid,
                    related_target_discovery_attempt_id=(
                        prepared.related_target_discovery_attempt_id
                    ),
                    status=SearchAttemptStatus.AMBIGUOUS,
                    error_code="RELATED_TARGET_TERMINAL_RECONCILIATION_REQUIRED",
                )
            except Exception as final_settlement_error:
                raise RelatedTargetDiscoveryOrchestrationConflict(
                    "RELATED_TARGET_TERMINAL_RECONCILIATION_REQUIRED: "
                    "target execution and terminal settlement both failed closed"
                ) from final_settlement_error
            terminal = _load_attempt_for_observation(
                organization_id=organization_uuid,
                observation_id=observation_uuid,
            )
            if terminal is None:  # pragma: no cover - protected by the durable attempt
                raise RelatedTargetDiscoveryOrchestrationConflict(
                    "RELATED_TARGET_TERMINAL_RECONCILIATION_REQUIRED"
                ) from settlement_error
        raise RelatedTargetDiscoveryOrchestrationConflict(
            f"{terminal.error_code}: target Search/profile execution failed closed"
        ) from exc


__all__ = [
    "RelatedTargetDiscoveryExecutionOutcomeV1",
    "RelatedTargetDiscoveryOrchestrationConflict",
    "RelatedTargetDiscoveryPreflightV1",
    "execute_related_target_discovery_v1",
    "preflight_related_target_discovery_v1",
]
