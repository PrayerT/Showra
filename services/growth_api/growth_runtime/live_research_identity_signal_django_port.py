"""Django application port for canonical identity and buyer-signal facts.

The port has no Provider, model, page, channel, or send dependency.  It only
consumes two already committed canonical SourceEvidenceSnapshot rows and
materializes the existing LegalEntityIdentity/BuyerSignalObservation ledgers
after revalidating the complete LIVE authority fence.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils.dateparse import parse_datetime

from growth_runtime.journey_contracts import canonical_payload_hash
from market_research.models import (
    BuyerSignalObservation,
    EvidenceLevel,
    LegalEntityAlias,
    LegalEntityAliasType,
    LegalEntityIdentity,
    LiveShadowLineageState,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRun,
    SearchRunStatus,
    SourceEvidenceSnapshot,
    policy_covers_region,
)
from market_research.services import (
    MarketResearchConflict,
    MarketResearchScopeError,
    _database_now,
    _set_live_shadow_organization_context,
    record_buyer_signal,
    resolve_legal_entity,
)
from team_runtime.models import RuntimeDesiredState, RuntimeObservedState
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .live_research_identity_signal_contracts import (
    CANONICAL_IDENTITY_SIGNAL_SCHEMA_V1,
    CanonicalBuyerSignalFactsV1,
    CanonicalIdentitySignalApplicationV1,
    CanonicalIdentitySignalStatusV1,
    CanonicalRegistryIdentityFactsV1,
)
from .live_research_identity_signal_pipeline import (
    CanonicalCandidateProjectionV1,
    CanonicalResearchScopeV1,
    CanonicalSnapshotTextV1,
    IdentitySignalExtractionBlocked,
    extract_buyer_signal_facts_v1,
    extract_registry_identity_facts_v1,
)


def _ref(prefix: str, value: object) -> str:
    return f"{prefix}:{value}"


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _result_hash_document(
    *,
    status: CanonicalIdentitySignalStatusV1,
    organization_id: UUID,
    run: SearchRun,
    candidate: SearchCandidateObservation,
    registry: SourceEvidenceSnapshot,
    origin: SourceEvidenceSnapshot,
    evaluated_at: datetime,
    reason_codes: tuple[str, ...],
    identity_facts: CanonicalRegistryIdentityFactsV1 | None,
    signal_facts: CanonicalBuyerSignalFactsV1 | None,
    legal_entity_ref: str | None,
    buyer_signal_ref: str | None,
    canonical_write_count: int,
) -> dict[str, Any]:
    return {
        "schema_version": CANONICAL_IDENTITY_SIGNAL_SCHEMA_V1,
        "status": status.value,
        "organization_id": str(organization_id),
        "search_run_ref": _ref("search-run", run.id),
        "candidate_observation_ref": _ref("search-candidate", candidate.id),
        "registry_evidence_snapshot_ref": _ref("source-evidence-snapshot", registry.id),
        "origin_evidence_snapshot_ref": _ref("source-evidence-snapshot", origin.id),
        "evaluated_at": _iso(evaluated_at),
        "reason_codes": list(reason_codes),
        "identity_facts": (
            identity_facts.model_dump(mode="json") if identity_facts is not None else None
        ),
        "signal_facts": (
            signal_facts.model_dump(mode="json") if signal_facts is not None else None
        ),
        "legal_entity_ref": legal_entity_ref,
        "buyer_signal_ref": buyer_signal_ref,
        "canonical_write_count": canonical_write_count,
        "provider_call_count": 0,
        "model_call_count": 0,
        "page_write_count": 0,
        "send_count": 0,
        "customer_side_effect_count": 0,
    }


def _build_result(
    *,
    status: CanonicalIdentitySignalStatusV1,
    organization_id: UUID,
    run: SearchRun,
    candidate: SearchCandidateObservation,
    registry: SourceEvidenceSnapshot,
    origin: SourceEvidenceSnapshot,
    evaluated_at: datetime,
    reason_codes: tuple[str, ...],
    identity_facts: CanonicalRegistryIdentityFactsV1 | None = None,
    signal_facts: CanonicalBuyerSignalFactsV1 | None = None,
    legal_entity_ref: str | None = None,
    buyer_signal_ref: str | None = None,
    canonical_write_count: int = 0,
) -> CanonicalIdentitySignalApplicationV1:
    reason_codes = tuple(sorted(set(reason_codes)))
    document = _result_hash_document(
        status=status,
        organization_id=organization_id,
        run=run,
        candidate=candidate,
        registry=registry,
        origin=origin,
        evaluated_at=evaluated_at,
        reason_codes=reason_codes,
        identity_facts=identity_facts,
        signal_facts=signal_facts,
        legal_entity_ref=legal_entity_ref,
        buyer_signal_ref=buyer_signal_ref,
        canonical_write_count=canonical_write_count,
    )
    return CanonicalIdentitySignalApplicationV1(
        **document,
        application_hash=canonical_payload_hash(document),
    )


def _parsed_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise IdentitySignalExtractionBlocked("FROZEN_SEARCH_WINDOW_INVALID")
    parsed = parse_datetime(value)
    if parsed is None or parsed.tzinfo is None:
        raise IdentitySignalExtractionBlocked("FROZEN_SEARCH_WINDOW_INVALID")
    return parsed.astimezone(UTC)


def _scope_from_run(run: SearchRun) -> CanonicalResearchScopeV1:
    study_scope = run.study.research_scope_document
    product_terms = study_scope.get("product_terms") if isinstance(study_scope, dict) else None
    application_terms = (
        study_scope.get("application_terms") if isinstance(study_scope, dict) else None
    )
    if (
        not isinstance(product_terms, list)
        or not product_terms
        or not all(isinstance(value, str) and value for value in product_terms)
        or not isinstance(application_terms, list)
        or not application_terms
        or not all(isinstance(value, str) and value for value in application_terms)
    ):
        raise IdentitySignalExtractionBlocked("FROZEN_RESEARCH_SCOPE_TERMS_INVALID")
    query = run.query_document
    if not isinstance(query, dict):
        raise IdentitySignalExtractionBlocked("FROZEN_QUERY_DOCUMENT_INVALID")
    return CanonicalResearchScopeV1(
        product_terms=tuple(product_terms),
        application_terms=tuple(application_terms),
        published_after=_parsed_datetime(query.get("published_after")),
        published_before=_parsed_datetime(query.get("published_before")),
    )


def _snapshot_projection(evidence: SourceEvidenceSnapshot) -> CanonicalSnapshotTextV1:
    return CanonicalSnapshotTextV1(
        snapshot_ref=_ref("source-evidence-snapshot", evidence.id),
        snapshot_hash=evidence.snapshot_hash,
        content_hash=evidence.source_content_hash,
        sanitized_text=evidence.sanitized_content,
        captured_at=evidence.captured_at,
    )


def _candidate_projection(candidate: SearchCandidateObservation) -> CanonicalCandidateProjectionV1:
    return CanonicalCandidateProjectionV1(
        legal_name_hint=candidate.legal_name_hint,
        jurisdiction_hint=candidate.jurisdiction_hint,
        registration_identifier_hint=candidate.registration_identifier_hint,
        official_domain_hint=candidate.official_domain_hint,
        notice_identifier=candidate.notice_identifier,
        buyer_signal_type_hint=candidate.buyer_signal_type_hint,
        published_at_hint=candidate.published_at,
    )


def _validate_snapshot(
    *,
    evidence: SourceEvidenceSnapshot,
    expected_level: str,
    run: SearchRun,
    candidate: SearchCandidateObservation,
    evaluated_at: datetime,
) -> None:
    attempt = evidence.source_fetch_attempt
    if (
        evidence.execution_mode != ExecutionMode.LIVE
        or evidence.simulation
        or evidence.organization_id != run.organization_id
        or evidence.candidate_observation_id != candidate.id
        or evidence.evidence_level != expected_level
        or not evidence.fetch_receipt_verified
        or attempt is None
        or attempt.status != SearchAttemptStatus.SUCCEEDED
        or attempt.search_run_id != run.id
        or attempt.candidate_observation_id != candidate.id
        or not attempt.operation_key
        or attempt.ledger_completed_at is None
        or attempt.completed_at is None
        or attempt.staged_result_ref == ""
        or evidence.captured_at > evaluated_at
        or (evidence.expires_at is not None and evidence.expires_at <= evaluated_at)
    ):
        raise IdentitySignalExtractionBlocked("CANONICAL_FETCH_VERIFIED_SNAPSHOT_REQUIRED")
    try:
        attempt.full_clean()
        evidence.full_clean()
    except ValidationError as error:
        raise IdentitySignalExtractionBlocked("CANONICAL_FETCH_SNAPSHOT_LINEAGE_INVALID") from error


def _validate_live_authority(run: SearchRun, *, evaluated_at: datetime) -> None:
    study = run.study
    mandate = run.mandate
    binding = run.runtime_binding
    team = binding.team
    try:
        study.full_clean()
        run.full_clean()
    except ValidationError as error:
        raise IdentitySignalExtractionBlocked("CANONICAL_STUDY_LINEAGE_INVALID") from error
    if (
        run.execution_mode != ExecutionMode.LIVE
        or run.simulation
        or run.status == SearchRunStatus.FAILED
        or study.lineage_state != LiveShadowLineageState.BOUND
        or evaluated_at < study.admitted_at
        or evaluated_at >= study.expires_at
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != run.mandate_version
        or evaluated_at < mandate.effective_from
        or (mandate.expires_at is not None and evaluated_at >= mandate.expires_at)
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != run.runtime_activation_epoch
        or binding.generation != run.runtime_generation
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
    ):
        raise IdentitySignalExtractionBlocked("CANONICAL_LIVE_AUTHORITY_NOT_CURRENT")


def _extract_loaded(
    *,
    run: SearchRun,
    candidate: SearchCandidateObservation,
    registry: SourceEvidenceSnapshot,
    origin: SourceEvidenceSnapshot,
    expected_run_query_hash: str,
    expected_candidate_hash: str,
    expected_registry_snapshot_hash: str,
    expected_origin_snapshot_hash: str,
    evaluated_at: datetime,
) -> tuple[CanonicalRegistryIdentityFactsV1, CanonicalBuyerSignalFactsV1]:
    if evaluated_at.tzinfo is None:
        raise IdentitySignalExtractionBlocked("EVALUATED_AT_MUST_BE_AWARE")
    evaluated_at = evaluated_at.astimezone(UTC)
    if (
        run.query_hash != expected_run_query_hash
        or candidate.observation_hash != expected_candidate_hash
        or registry.snapshot_hash != expected_registry_snapshot_hash
        or origin.snapshot_hash != expected_origin_snapshot_hash
    ):
        raise IdentitySignalExtractionBlocked("CANONICAL_EXPECTED_HASH_MISMATCH")
    _validate_live_authority(run, evaluated_at=evaluated_at)
    _validate_snapshot(
        evidence=registry,
        expected_level=EvidenceLevel.OFFICIAL_REGISTRY_RECORD,
        run=run,
        candidate=candidate,
        evaluated_at=evaluated_at,
    )
    _validate_snapshot(
        evidence=origin,
        expected_level=EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        run=run,
        candidate=candidate,
        evaluated_at=evaluated_at,
    )
    candidate_projection = _candidate_projection(candidate)
    identity = extract_registry_identity_facts_v1(
        snapshot=_snapshot_projection(registry),
        candidate=candidate_projection,
    )
    mandate = run.mandate
    if not policy_covers_region(
        identity.jurisdiction, mandate.allowed_regions
    ) or policy_covers_region(identity.jurisdiction, mandate.blocked_regions):
        raise IdentitySignalExtractionBlocked("REGISTERED_REGION_OUTSIDE_MANDATE")
    if identity.operating_status != "ACTIVE":
        raise IdentitySignalExtractionBlocked("LEGAL_ENTITY_NOT_ACTIVE")
    signal = extract_buyer_signal_facts_v1(
        snapshot=_snapshot_projection(origin),
        candidate=candidate_projection,
        identity=identity,
        scope=_scope_from_run(run),
        evaluated_at=evaluated_at,
    )
    return identity, signal


def _load_graph(
    *,
    organization_id: UUID,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    registry_evidence_snapshot_id: UUID | str,
    origin_evidence_snapshot_id: UUID | str,
    lock: bool,
) -> tuple[SearchRun, SearchCandidateObservation, SourceEvidenceSnapshot, SourceEvidenceSnapshot]:
    run_query = SearchRun.objects.select_related(
        "study__portfolio_snapshot",
        "study__product_snapshot",
        "study__product_promotion_assessment",
        "study__product_market_hypothesis",
        "study__search_provider_binding",
        "mandate",
        "runtime_binding__team",
        "provider_binding",
        "product_snapshot",
    )
    candidate_query = SearchCandidateObservation.objects.select_related(
        "search_run",
        "page_receipt",
        "resolved_identity",
    )
    evidence_query = SourceEvidenceSnapshot.objects.select_related(
        "candidate_observation__search_run__study",
        "source_fetch_attempt__search_run__study",
        "source_fetch_attempt__candidate_observation",
        "source_fetch_attempt__fetch_provider_binding",
        "source_fetch_attempt__provider_admission",
    )
    if lock:
        run_query = run_query.select_for_update()
        candidate_query = candidate_query.select_for_update()
        evidence_query = evidence_query.select_for_update()
    try:
        run = run_query.get(
            id=search_run_id,
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        candidate = candidate_query.get(
            id=candidate_observation_id,
            organization_id=organization_id,
            search_run_id=run.id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        registry = evidence_query.get(
            id=registry_evidence_snapshot_id,
            organization_id=organization_id,
            candidate_observation_id=candidate.id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
        origin = evidence_query.get(
            id=origin_evidence_snapshot_id,
            organization_id=organization_id,
            candidate_observation_id=candidate.id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
        )
    except (
        SearchRun.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
        SourceEvidenceSnapshot.DoesNotExist,
    ) as error:
        raise MarketResearchScopeError("CANONICAL_IDENTITY_SIGNAL_SCOPE_MISMATCH") from error
    return run, candidate, registry, origin


def preview_canonical_identity_signal_application(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    registry_evidence_snapshot_id: UUID | str,
    origin_evidence_snapshot_id: UUID | str,
    expected_run_query_hash: str,
    expected_candidate_hash: str,
    expected_registry_snapshot_hash: str,
    expected_origin_snapshot_hash: str,
    evaluated_at: datetime | None = None,
) -> CanonicalIdentitySignalApplicationV1:
    """Read-only deterministic readiness check over canonical committed rows."""

    try:
        normalized_organization_id = UUID(str(organization_id))
    except (TypeError, ValueError) as error:
        raise MarketResearchScopeError("INVALID_LIVE_SHADOW_ORGANIZATION_CONTEXT") from error
    run, candidate, registry, origin = _load_graph(
        organization_id=normalized_organization_id,
        search_run_id=search_run_id,
        candidate_observation_id=candidate_observation_id,
        registry_evidence_snapshot_id=registry_evidence_snapshot_id,
        origin_evidence_snapshot_id=origin_evidence_snapshot_id,
        lock=False,
    )
    evaluated_at = (evaluated_at or _database_now()).astimezone(UTC)
    try:
        identity, signal = _extract_loaded(
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            expected_run_query_hash=expected_run_query_hash,
            expected_candidate_hash=expected_candidate_hash,
            expected_registry_snapshot_hash=expected_registry_snapshot_hash,
            expected_origin_snapshot_hash=expected_origin_snapshot_hash,
            evaluated_at=evaluated_at,
        )
    except IdentitySignalExtractionBlocked as error:
        return _build_result(
            status=CanonicalIdentitySignalStatusV1.BLOCKED,
            organization_id=normalized_organization_id,
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            evaluated_at=evaluated_at,
            reason_codes=(error.code,),
        )
    return _build_result(
        status=CanonicalIdentitySignalStatusV1.READY,
        organization_id=normalized_organization_id,
        run=run,
        candidate=candidate,
        registry=registry,
        origin=origin,
        evaluated_at=evaluated_at,
        reason_codes=("CANONICAL_IDENTITY_SIGNAL_READY",),
        identity_facts=identity,
        signal_facts=signal,
    )


@transaction.atomic
def apply_canonical_identity_signal_evidence(
    *,
    organization_id: UUID | str,
    search_run_id: UUID | str,
    candidate_observation_id: UUID | str,
    registry_evidence_snapshot_id: UUID | str,
    origin_evidence_snapshot_id: UUID | str,
    expected_run_query_hash: str,
    expected_candidate_hash: str,
    expected_registry_snapshot_hash: str,
    expected_origin_snapshot_hash: str,
) -> CanonicalIdentitySignalApplicationV1:
    """Atomically materialize canonical facts or return BLOCKED with zero writes."""

    normalized_organization_id = _set_live_shadow_organization_context(organization_id)
    run, candidate, registry, origin = _load_graph(
        organization_id=normalized_organization_id,
        search_run_id=search_run_id,
        candidate_observation_id=candidate_observation_id,
        registry_evidence_snapshot_id=registry_evidence_snapshot_id,
        origin_evidence_snapshot_id=origin_evidence_snapshot_id,
        lock=True,
    )
    evaluated_at = _database_now().astimezone(UTC)
    try:
        identity_facts, signal_facts = _extract_loaded(
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            expected_run_query_hash=expected_run_query_hash,
            expected_candidate_hash=expected_candidate_hash,
            expected_registry_snapshot_hash=expected_registry_snapshot_hash,
            expected_origin_snapshot_hash=expected_origin_snapshot_hash,
            evaluated_at=evaluated_at,
        )
    except IdentitySignalExtractionBlocked as error:
        return _build_result(
            status=CanonicalIdentitySignalStatusV1.BLOCKED,
            organization_id=normalized_organization_id,
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            evaluated_at=evaluated_at,
            reason_codes=(error.code,),
        )

    existing_entity = candidate.resolved_identity
    if existing_entity is not None and (
        existing_entity.legal_name != identity_facts.legal_name
        or existing_entity.jurisdiction != identity_facts.jurisdiction
        or existing_entity.registration_identifier != identity_facts.registration_identifier
        or existing_entity.official_domain != identity_facts.official_domain
        or existing_entity.operating_status != identity_facts.operating_status
        or existing_entity.verification_evidence_id != registry.id
    ):
        return _build_result(
            status=CanonicalIdentitySignalStatusV1.BLOCKED,
            organization_id=normalized_organization_id,
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            evaluated_at=evaluated_at,
            reason_codes=("CANONICAL_LEGAL_ENTITY_FACT_CONFLICT",),
        )
    existing_signal = None
    if existing_entity is not None:
        existing_signal = (
            BuyerSignalObservation.objects.select_for_update()
            .filter(
                organization_id=normalized_organization_id,
                legal_entity=existing_entity,
                candidate_observation=candidate,
                source_evidence=origin,
                signal_type=signal_facts.signal_type,
                signal_identifier=signal_facts.signal_identifier,
            )
            .first()
        )
        if existing_signal is not None and (
            existing_signal.published_at != signal_facts.published_at
            or existing_signal.expires_at != signal_facts.expires_at
            or existing_signal.observation_document.get("facts_hash") != signal_facts.facts_hash
        ):
            return _build_result(
                status=CanonicalIdentitySignalStatusV1.BLOCKED,
                organization_id=normalized_organization_id,
                run=run,
                candidate=candidate,
                registry=registry,
                origin=origin,
                evaluated_at=evaluated_at,
                reason_codes=("CANONICAL_BUYER_SIGNAL_FACT_CONFLICT",),
            )

    matching_entity_ids_before = set(
        LegalEntityIdentity.objects.filter(
            organization_id=normalized_organization_id,
            jurisdiction=identity_facts.jurisdiction,
        )
        .filter(
            Q(registration_identifier=identity_facts.registration_identifier)
            | Q(official_domain=identity_facts.official_domain)
        )
        .values_list("id", flat=True)
    )
    matching_aliases = Q(
        alias_type=LegalEntityAliasType.LEGAL_NAME,
        alias_value=identity_facts.legal_name,
    ) | Q(
        alias_type=LegalEntityAliasType.OFFICIAL_DOMAIN,
        alias_value=identity_facts.official_domain,
    )
    matching_alias_ids_before = set(
        LegalEntityAlias.objects.filter(
            organization_id=normalized_organization_id,
        )
        .filter(matching_aliases)
        .values_list("id", flat=True)
    )
    matching_signal_ids_before = set(
        BuyerSignalObservation.objects.filter(
            organization_id=normalized_organization_id,
            signal_type=signal_facts.signal_type,
            signal_identifier=signal_facts.signal_identifier,
        ).values_list("id", flat=True)
    )
    candidate_was_resolved = candidate.resolved_identity_id is not None

    try:
        # The savepoint guarantees a downstream signal conflict cannot leave a
        # newly resolved identity or alias behind.
        with transaction.atomic():
            entity = resolve_legal_entity(
                organization_id=normalized_organization_id,
                candidate_observation_id=candidate.id,
                verification_evidence_id=registry.id,
                legal_name=identity_facts.legal_name,
                jurisdiction=identity_facts.jurisdiction,
                registration_identifier=identity_facts.registration_identifier,
                official_domain=identity_facts.official_domain,
                operating_status=identity_facts.operating_status,
                verified_at=evaluated_at,
            )
            observation_document = {
                "schema_version": "showra.growth.canonical-buyer-signal-observation.v1",
                "candidate_observation_ref": _ref("search-candidate", candidate.id),
                "source_evidence_snapshot_ref": _ref("source-evidence-snapshot", origin.id),
                "identity_facts_hash": identity_facts.facts_hash,
                "facts_hash": signal_facts.facts_hash,
                "freshness_policy_version": signal_facts.freshness_policy_version,
                "matched_product_term": signal_facts.matched_product_term,
                "matched_application_term": signal_facts.matched_application_term,
                "spans": [span.model_dump(mode="json") for span in signal_facts.spans],
                "provider_call_count": 0,
                "model_call_count": 0,
                "customer_side_effect_count": 0,
            }
            signal = record_buyer_signal(
                organization_id=normalized_organization_id,
                legal_entity_id=entity.id,
                candidate_observation_id=candidate.id,
                source_evidence_id=origin.id,
                signal_type=signal_facts.signal_type,
                signal_identifier=signal_facts.signal_identifier,
                published_at=signal_facts.published_at,
                expires_at=signal_facts.expires_at,
                captured_at=origin.captured_at,
                observation_document=observation_document,
            )
    except (
        IntegrityError,
        MarketResearchConflict,
        MarketResearchScopeError,
        ValidationError,
    ):
        return _build_result(
            status=CanonicalIdentitySignalStatusV1.BLOCKED,
            organization_id=normalized_organization_id,
            run=run,
            candidate=candidate,
            registry=registry,
            origin=origin,
            evaluated_at=evaluated_at,
            reason_codes=("CANONICAL_IDENTITY_SIGNAL_APPLICATION_CONFLICT",),
        )

    canonical_write_count = (
        (0 if entity.id in matching_entity_ids_before else 1)
        + LegalEntityAlias.objects.filter(
            organization_id=normalized_organization_id,
            legal_entity=entity,
        )
        .filter(matching_aliases)
        .exclude(id__in=matching_alias_ids_before)
        .count()
        + (0 if signal.id in matching_signal_ids_before else 1)
        + (0 if candidate_was_resolved else 1)
    )
    status = (
        CanonicalIdentitySignalStatusV1.APPLIED
        if canonical_write_count
        else CanonicalIdentitySignalStatusV1.REPLAYED
    )
    return _build_result(
        status=status,
        organization_id=normalized_organization_id,
        run=run,
        candidate=candidate,
        registry=registry,
        origin=origin,
        evaluated_at=evaluated_at,
        reason_codes=(
            "CANONICAL_IDENTITY_SIGNAL_APPLIED"
            if status is CanonicalIdentitySignalStatusV1.APPLIED
            else "CANONICAL_IDENTITY_SIGNAL_REPLAYED",
        ),
        identity_facts=identity_facts,
        signal_facts=signal_facts,
        legal_entity_ref=_ref("legal-entity", entity.id),
        buyer_signal_ref=_ref("buyer-signal", signal.id),
        canonical_write_count=canonical_write_count,
    )


__all__ = [
    "apply_canonical_identity_signal_evidence",
    "preview_canonical_identity_signal_application",
]
