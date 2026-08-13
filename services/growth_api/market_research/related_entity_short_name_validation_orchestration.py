"""Ref-only V2 proposal -> CNInfo short-name validation -> fact application.

The public boundary accepts only an organization and a committed source
snapshot reference.  A disclosed short name remains an unverified proposal
until one preclaimed round-2 CNInfo Search produces exactly one signed issuer
profile whose ``security_short_name`` is byte-for-byte equal to the source
span.  Only then are the V1 observation and target-discovery receipts
materialized atomically.  No caller supplies a name, offset, query, URL, or
future ledger identifier.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC
from typing import Any, NoReturn
from uuid import UUID, uuid5

from django.db import connection, transaction
from django.utils.dateparse import parse_datetime

from market_research.cninfo_canonical_orchestration import (
    execute_cninfo_canonical_search_exact_operation_v1,
    preflight_cninfo_canonical_search_exact_operation_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    RelatedEntityNameKind,
    RelatedEntityObservationAttempt,
    RelatedEntityShortNameValidationAttempt,
    RelatedEntityShortNameValidationStatus,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    SearchRunStatus,
    SourceEvidenceSnapshot,
    SourceFetchAttempt,
    canonical_sha256,
    text_sha256,
)
from market_research.related_entity_observation_exact_operation import (
    begin_related_entity_observation_v1,
    commit_related_entity_observation_v1,
    reserve_profile_validated_related_entity_observation_v2,
)
from market_research.related_entity_observation_orchestration import (
    _CUSTOMER_MARKERS,
    _FULL_LEGAL_NAME,
    _LEADING_PUNCTUATION,
    _NARRATIVE_PREFIXES,
    _has_explicit_relation_lead,
    _trim_company_prefix,
    _validate_canonical_evidence,
)
from market_research.related_target_discovery_exact_operation import (
    _start_preclaimed_target_search_run,
    materialize_profile_validated_related_target_discovery_v2,
)
from market_research.services import (
    MarketResearchConflict,
    _database_now,
    _set_live_shadow_organization_context,
    complete_search_run,
    record_live_shadow_strategy_decision,
)

_VALIDATION_NAMESPACE = UUID("fb2296cc-8401-4f28-90e6-ef50a4aeb155")
_OBSERVATION_NAMESPACE = UUID("52685054-c4f9-4847-a19a-c6b488662b59")
_DISCOVERY_NAMESPACE = UUID("5551a75d-497b-4e6e-859f-0f4502a92cf5")
_CLAUSE_TERMINATOR = re.compile(r"[。；;\n\r]")
_LIST_SEPARATOR = re.compile(r"[、，,]")
_SAFE_SHORT_NAME = re.compile(r"[A-Za-z0-9\u4e00-\u9fff·（）()]{2,32}")
_TRAILING_ENUMERATION = ("等客户", "等企业", "等公司", "等")


class RelatedEntityShortNameValidationConflict(MarketResearchConflict):
    """Stable fail-closed conflict for the short-name V2 lane."""


@dataclass(frozen=True, slots=True)
class RelatedEntityShortNameValidationPreflightV1:
    organization_id: UUID
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    validation_attempt_id: UUID
    predicted_observation_id: UUID
    predicted_related_target_discovery_id: UUID
    proposed_target_mention_hash: str
    target_query_hash: str
    target_query_strategy_hash: str
    authority_hash: str
    state: str
    network_request_count: int = 0
    model_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class RelatedEntityShortNameValidationExecutionV1:
    organization_id: UUID
    source_evidence_snapshot_id: UUID
    validation_attempt_id: UUID
    validation_result_hash: str
    observation_attempt_id: UUID | None
    observation_result_hash: str
    related_target_discovery_attempt_id: UUID | None
    related_target_discovery_result_hash: str
    target_search_run_id: UUID | None
    target_candidate_observation_id: UUID | None
    target_profile_attempt_id: UUID | None
    state: str
    provider_call_count: int
    network_request_count: int
    model_request_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class _ShortSelection:
    evidence: SourceEvidenceSnapshot
    span_ref: str
    target_start: int
    target_end: int
    context_start: int
    context_end: int
    target: str
    context: str


def _fail(code: str) -> NoReturn:
    raise RelatedEntityShortNameValidationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _short_slot(value: str, *, absolute_start: int) -> tuple[str, int, int] | None:
    cleaned, start = _trim_company_prefix(value, absolute_start=absolute_start)
    cleaned = cleaned.strip()
    for suffix in _TRAILING_ENUMERATION:
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix) + 1:
            cleaned = cleaned[: -len(suffix)].rstrip()
            break
    if (
        _FULL_LEGAL_NAME.fullmatch(cleaned)
        or _SAFE_SHORT_NAME.fullmatch(cleaned) is None
        or cleaned.isdecimal()
        or any(token in cleaned.lower() for token in ("http", "www", "@"))
        or cleaned.startswith(_NARRATIVE_PREFIXES)
    ):
        return None
    return cleaned, start, start + len(cleaned)


@transaction.atomic
def _select_short_name(
    *,
    organization_id: UUID,
    source_evidence_snapshot_id: UUID,
) -> _ShortSelection:
    _set_live_shadow_organization_context(organization_id)
    try:
        evidence = SourceEvidenceSnapshot.objects.select_related(
            "candidate_observation",
            "source_fetch_attempt",
        ).get(
            id=source_evidence_snapshot_id,
            organization_id=organization_id,
        )
    except SourceEvidenceSnapshot.DoesNotExist:
        _fail("RELATED_SHORT_NAME_SOURCE_EVIDENCE_NOT_FOUND")
    _validate_canonical_evidence(evidence)
    selections: dict[tuple[int, int], _ShortSelection] = {}
    source_legal_name = evidence.candidate_observation.legal_name_hint
    for span in evidence.text_span_documents:
        span_start = int(span["start_char_offset"])
        span_end = int(span["end_char_offset"])
        text = evidence.sanitized_content[span_start:span_end]
        markers = sorted(
            (
                (match.start(), marker)
                for marker in _CUSTOMER_MARKERS
                for match in re.finditer(re.escape(marker), text)
            ),
            key=lambda item: (item[0], -len(item[1])),
        )
        for marker_start, marker in markers:
            tail_start = marker_start + len(marker)
            tail = text[tail_start:]
            if not _has_explicit_relation_lead(tail):
                continue
            terminator = _CLAUSE_TERMINATOR.search(tail)
            if terminator is not None:
                tail = tail[: terminator.start()]
            segment_start = 0
            for separator in _LIST_SEPARATOR.finditer(tail):
                raw = tail[segment_start : separator.start()]
                absolute = span_start + tail_start + segment_start
                slot = _short_slot(raw, absolute_start=absolute)
                if slot is not None:
                    target, target_start, target_end = slot
                    context_start = span_start + marker_start
                    context = evidence.sanitized_content[context_start:target_end]
                    if target != source_legal_name and context.count(target) == 1:
                        selections[(target_start, target_end)] = _ShortSelection(
                            evidence=evidence,
                            span_ref=str(span["span_ref"]),
                            target_start=target_start,
                            target_end=target_end,
                            context_start=context_start,
                            context_end=target_end,
                            target=target,
                            context=context,
                        )
                segment_start = separator.end()
                remainder = tail[segment_start:].lstrip(_LEADING_PUNCTUATION)
                if remainder.startswith(_NARRATIVE_PREFIXES):
                    break
            else:
                raw = tail[segment_start:]
                absolute = span_start + tail_start + segment_start
                slot = _short_slot(raw, absolute_start=absolute)
                if slot is not None:
                    target, target_start, target_end = slot
                    context_start = span_start + marker_start
                    context = evidence.sanitized_content[context_start:target_end]
                    if target != source_legal_name and context.count(target) == 1:
                        selections[(target_start, target_end)] = _ShortSelection(
                            evidence=evidence,
                            span_ref=str(span["span_ref"]),
                            target_start=target_start,
                            target_end=target_end,
                            context_start=context_start,
                            context_end=target_end,
                            target=target,
                            context=context,
                        )
    if len(selections) != 1:
        _fail("RELATED_SHORT_NAME_PROPOSAL_NOT_UNIQUE")
    selection = next(iter(selections.values()))
    if (
        RelatedEntityObservationAttempt._name_kind(selection.target)
        != RelatedEntityNameKind.DISCLOSED_NAME
        or selection.evidence.sanitized_content[selection.target_start : selection.target_end]
        != selection.target
    ):
        _fail("RELATED_SHORT_NAME_PROPOSAL_INVALID")
    return selection


def _proposal_ids(selection: _ShortSelection) -> tuple[UUID, UUID, UUID]:
    seed = canonical_sha256(
        {
            "schema_version": "showra.related-entity-short-name-proposal-key.v1",
            "organization_ref": str(selection.evidence.organization_id),
            "source_evidence_snapshot_ref": str(selection.evidence.id),
            "source_evidence_snapshot_hash": selection.evidence.snapshot_hash,
            "source_text_span_set_hash": selection.evidence.text_span_set_hash,
            "span_ref": selection.span_ref,
            "target_mention_start_char_offset": selection.target_start,
            "target_mention_end_char_offset": selection.target_end,
            "relation_context_start_char_offset": selection.context_start,
            "relation_context_end_char_offset": selection.context_end,
        }
    )
    return (
        uuid5(_VALIDATION_NAMESPACE, seed),
        uuid5(_OBSERVATION_NAMESPACE, seed),
        uuid5(_DISCOVERY_NAMESPACE, seed),
    )


def _build_proposal(
    *,
    selection: _ShortSelection,
    reserved_at: Any,
) -> RelatedEntityShortNameValidationAttempt:
    evidence = selection.evidence
    candidate = evidence.candidate_observation
    source_run = candidate.search_run
    study = source_run.study
    validation_id, observation_id, discovery_id = _proposal_ids(selection)
    proposal = RelatedEntityShortNameValidationAttempt(
        id=validation_id,
        organization_id=evidence.organization_id,
        correlation_id=evidence.correlation_id,
        source_evidence_snapshot=evidence,
        source_candidate_observation=candidate,
        source_search_run=source_run,
        study=study,
        operation_key=f"related-short-name-validation:{validation_id}",
        receipt_ref=f"related-short-name-validation-attempt:{validation_id}",
        predicted_observation_id=observation_id,
        predicted_related_target_discovery_id=discovery_id,
        span_ref=selection.span_ref,
        target_mention_start_char_offset=selection.target_start,
        target_mention_end_char_offset=selection.target_end,
        relation_context_start_char_offset=selection.context_start,
        relation_context_end_char_offset=selection.context_end,
        proposed_target_mention=selection.target,
        proposed_target_mention_hash=text_sha256(selection.target),
        relation_context_hash=text_sha256(selection.context),
        source_snapshot_hash=evidence.snapshot_hash,
        source_sanitized_content_hash=evidence.sanitized_content_hash,
        source_text_span_set_hash=evidence.text_span_set_hash,
        source_candidate_observation_hash=candidate.observation_hash,
        source_search_run_query_hash=source_run.query_hash,
        selector_document={},
        selector_hash="sha256:" + "0" * 64,
        predicted_observation_result_document={},
        predicted_observation_result_hash="sha256:" + "0" * 64,
        target_round_number=2,
        target_run_key=f"live-search-run:{study.id}:round:2",
        target_query_document={},
        target_query_hash="sha256:" + "0" * 64,
        target_query_strategy_document={},
        target_query_strategy_hash="sha256:" + "0" * 64,
        target_iteration_input_document={},
        target_iteration_input_hash="sha256:" + "0" * 64,
        related_target_authority_document={},
        related_target_authority_hash="sha256:" + "0" * 64,
        authority_document={},
        authority_hash="sha256:" + "0" * 64,
        reserved_at=reserved_at,
        status=RelatedEntityShortNameValidationStatus.RESERVED,
        customer_side_effects=False,
        customer_write_operations=False,
    )
    selector = proposal._expected_selector_document()
    if selector is None:
        _fail("RELATED_SHORT_NAME_SELECTOR_INVALID")
    proposal.selector_document = selector
    proposal.selector_hash = canonical_sha256(selector)
    result = proposal._expected_observation_result_document()
    if result is None:
        _fail("RELATED_SHORT_NAME_SELECTOR_INVALID")
    proposal.predicted_observation_result_document = result
    proposal.predicted_observation_result_hash = canonical_sha256(result)
    target_probe = proposal._target_probe()
    target_query = target_probe._expected_target_query()
    if target_query is None:
        _fail("RELATED_SHORT_NAME_TARGET_QUERY_INVALID")
    proposal.target_query_document = target_query
    proposal.target_query_hash = canonical_sha256(target_query)
    target_probe = proposal._target_probe()
    strategy = target_probe._expected_strategy_document()
    proposal.target_query_strategy_document = strategy
    proposal.target_query_strategy_hash = canonical_sha256(strategy)
    iteration = target_probe._expected_iteration_input_document()
    proposal.target_iteration_input_document = iteration
    proposal.target_iteration_input_hash = canonical_sha256(iteration)
    target_probe = proposal._target_probe()
    related_authority = target_probe._expected_authority_document()
    proposal.related_target_authority_document = related_authority
    proposal.related_target_authority_hash = canonical_sha256(related_authority)
    authority = proposal._expected_authority_document()
    proposal.authority_document = authority
    proposal.authority_hash = canonical_sha256(authority)
    return proposal


def _provider_call_count(attempt: RelatedEntityShortNameValidationAttempt) -> int:
    if attempt.target_search_run_id is None:
        return 0
    return (
        SearchAttempt.objects.filter(
            organization_id=attempt.organization_id,
            search_run_id=attempt.target_search_run_id,
            network_started_at__isnull=False,
        ).count()
        + CninfoIssuerProfileAttempt.objects.filter(
            organization_id=attempt.organization_id,
            parent_search_attempt__search_run_id=attempt.target_search_run_id,
            network_started_at__isnull=False,
        ).count()
    )


@transaction.atomic
def _load_attempt(
    *,
    organization_id: UUID,
    attempt_id: UUID,
) -> RelatedEntityShortNameValidationAttempt | None:
    _set_live_shadow_organization_context(organization_id)
    return (
        RelatedEntityShortNameValidationAttempt.objects.select_related(
            "committed_observation",
            "target_search_run",
            "target_candidate_observation",
            "target_profile_attempt",
            "target_discovery_attempt",
        )
        .filter(id=attempt_id, organization_id=organization_id)
        .first()
    )


def _execution(
    attempt: RelatedEntityShortNameValidationAttempt,
    *,
    state: str,
    current_provider_call_count: int | None = None,
) -> RelatedEntityShortNameValidationExecutionV1:
    discovery = getattr(attempt, "target_discovery_attempt", None)
    call_count = (
        current_provider_call_count
        if current_provider_call_count is not None
        else (0 if state == "ALREADY_COMMITTED" else _provider_call_count(attempt))
    )
    return RelatedEntityShortNameValidationExecutionV1(
        organization_id=attempt.organization_id,
        source_evidence_snapshot_id=attempt.source_evidence_snapshot_id,
        validation_attempt_id=attempt.id,
        validation_result_hash=attempt.result_hash,
        observation_attempt_id=attempt.committed_observation_id,
        observation_result_hash=(
            attempt.committed_observation.result_hash
            if attempt.committed_observation_id is not None
            else ""
        ),
        related_target_discovery_attempt_id=(discovery.id if discovery is not None else None),
        related_target_discovery_result_hash=(
            discovery.result_hash if discovery is not None else ""
        ),
        target_search_run_id=attempt.target_search_run_id,
        target_candidate_observation_id=attempt.target_candidate_observation_id,
        target_profile_attempt_id=attempt.target_profile_attempt_id,
        state=state,
        provider_call_count=call_count,
        network_request_count=call_count,
    )


@transaction.atomic
def _preflight_related_entity_short_name_validation_with_dependencies_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> RelatedEntityShortNameValidationPreflightV1:
    """Build the exact proposal and Provider preflight with zero writes/network."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_SHORT_NAME_ORGANIZATION_INVALID",
    )
    evidence_uuid = _uuid(
        source_evidence_snapshot_id,
        code="RELATED_SHORT_NAME_SOURCE_EVIDENCE_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    selection = _select_short_name(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
    )
    proposal = _build_proposal(selection=selection, reserved_at=_database_now())
    existing = (
        RelatedEntityShortNameValidationAttempt.objects.select_related(
            "committed_observation",
        )
        .filter(id=proposal.id, organization_id=organization_uuid)
        .first()
    )
    if existing is not None:
        try:
            existing.full_clean()
        except Exception:
            _fail("RELATED_SHORT_NAME_PROPOSAL_REPLAY_INVALID")
        return RelatedEntityShortNameValidationPreflightV1(
            organization_id=organization_uuid,
            source_evidence_snapshot_id=existing.source_evidence_snapshot_id,
            source_evidence_snapshot_hash=existing.source_snapshot_hash,
            validation_attempt_id=existing.id,
            predicted_observation_id=existing.predicted_observation_id,
            predicted_related_target_discovery_id=(existing.predicted_related_target_discovery_id),
            proposed_target_mention_hash=existing.proposed_target_mention_hash,
            target_query_hash=existing.target_query_hash,
            target_query_strategy_hash=existing.target_query_strategy_hash,
            authority_hash=existing.authority_hash,
            state=existing.status,
        )
    provider = preflight_cninfo_canonical_search_exact_operation_v1(
        organization_id=organization_uuid,
        study_id=selection.evidence.candidate_observation.search_run.study_id,
        round_number=2,
        environment=environment,
        transport=transport,
    )
    if provider.network_request_count != 0 or provider.database_write_count != 0:
        _fail("RELATED_SHORT_NAME_PROVIDER_PREFLIGHT_SIDE_EFFECT")
    return RelatedEntityShortNameValidationPreflightV1(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=proposal.source_evidence_snapshot_id,
        source_evidence_snapshot_hash=proposal.source_snapshot_hash,
        validation_attempt_id=proposal.id,
        predicted_observation_id=proposal.predicted_observation_id,
        predicted_related_target_discovery_id=(proposal.predicted_related_target_discovery_id),
        proposed_target_mention_hash=proposal.proposed_target_mention_hash,
        target_query_hash=proposal.target_query_hash,
        target_query_strategy_hash=proposal.target_query_strategy_hash,
        authority_hash=proposal.authority_hash,
        state="READY",
    )


@transaction.atomic
def _prepare_short_name_validation(
    *,
    organization_id: UUID,
    source_evidence_snapshot_id: UUID,
) -> RelatedEntityShortNameValidationAttempt:
    _set_live_shadow_organization_context(organization_id)
    selection = _select_short_name(
        organization_id=organization_id,
        source_evidence_snapshot_id=source_evidence_snapshot_id,
    )
    proposal = _build_proposal(selection=selection, reserved_at=_database_now())
    existing = (
        RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
        .select_related(
            "study__search_provider_binding",
            "source_search_run",
            "target_search_run",
            "target_candidate_observation",
            "target_profile_attempt",
            "committed_observation",
        )
        .filter(id=proposal.id, organization_id=organization_id)
        .first()
    )
    if existing is not None:
        return existing
    source_run = proposal.source_search_run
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
        _fail("RELATED_SHORT_NAME_SOURCE_ROUND_NOT_SETTLED")
    if source_run.status == SearchRunStatus.RUNNING:
        source_run = complete_search_run(
            organization_id=organization_id,
            search_run_id=source_run.id,
        )
        proposal.source_search_run = source_run
    if source_run.status != SearchRunStatus.COMPLETED:
        _fail("RELATED_SHORT_NAME_SOURCE_ROUND_NOT_COMPLETED")
    proposal.full_clean()
    proposal.save(force_insert=True)
    scheduled_raw = proposal._target_probe()._next_scheduled_for(proposal.study, 2)
    scheduled_for = parse_datetime(scheduled_raw) if scheduled_raw else None
    if scheduled_for is None or scheduled_for.tzinfo is None:
        _fail("RELATED_SHORT_NAME_TARGET_SCHEDULE_INVALID")
    now = _database_now()
    record_live_shadow_strategy_decision(
        organization_id=organization_id,
        search_run_id=source_run.id,
        action="ITERATE",
        reason_codes=["RELATED_ENTITY_SHORT_NAME_PROFILE_VALIDATION_REQUIRED"],
        decision_input_document=proposal.target_iteration_input_document,
        evaluated_at=now,
        next_query_strategy_hash=proposal.target_query_strategy_hash,
        next_scheduled_for=scheduled_for.astimezone(UTC),
    )
    target_run = _start_preclaimed_target_search_run(
        attempt=proposal._target_probe(),
        started_at=now,
    )
    proposal.target_search_run = target_run
    proposal.started_at = now
    proposal.status = RelatedEntityShortNameValidationStatus.RUNNING
    proposal.full_clean()
    proposal.save(update_fields=["target_search_run", "started_at", "status", "updated_at"])
    return proposal


@transaction.atomic
def _resolve_profile_pair(
    *,
    attempt: RelatedEntityShortNameValidationAttempt,
    search_attempt_id: UUID,
    candidate_ids: tuple[UUID, ...],
) -> tuple[SearchCandidateObservation, CninfoIssuerProfileAttempt] | None:
    _set_live_shadow_organization_context(attempt.organization_id)
    candidates = tuple(
        SearchCandidateObservation.objects.select_related(
            "page_receipt__search_attempt",
        ).filter(
            id__in=candidate_ids,
            organization_id=attempt.organization_id,
            search_run_id=attempt.target_search_run_id,
            page_receipt__search_attempt_id=search_attempt_id,
        )
    )
    candidate_by_ref = {candidate.provider_candidate_ref: candidate for candidate in candidates}
    profiles = CninfoIssuerProfileAttempt.objects.filter(
        organization_id=attempt.organization_id,
        parent_search_attempt_id=search_attempt_id,
        canonical_candidate_ref__in=tuple(candidate_by_ref),
        status=SearchAttemptStatus.SUCCEEDED,
        provider_receipt_verified=True,
    )
    matches: list[tuple[SearchCandidateObservation, CninfoIssuerProfileAttempt]] = []
    for profile in profiles:
        candidate = candidate_by_ref.get(profile.canonical_candidate_ref)
        result = profile.result_document
        if (
            candidate is not None
            and result.get("security_short_name") == attempt.proposed_target_mention
            and candidate.legal_name_hint == result.get("legal_name")
            and candidate.jurisdiction_hint == result.get("geographic_region")
            and result.get("official_domain_hint")
            and result.get("allowlisted_profile_hash")
            and profile.result_hash
        ):
            matches.append((candidate, profile))
    if len(matches) > 1:
        _fail("RELATED_SHORT_NAME_PROFILE_MATCH_AMBIGUOUS")
    return matches[0] if matches else None


@transaction.atomic
def _profile_verified(
    *,
    attempt_id: UUID,
    organization_id: UUID,
    candidate: SearchCandidateObservation,
    profile: CninfoIssuerProfileAttempt,
) -> RelatedEntityShortNameValidationAttempt:
    _set_live_shadow_organization_context(organization_id)
    attempt = (
        RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
        .select_related("target_search_run")
        .get(id=attempt_id, organization_id=organization_id)
    )
    if attempt.status == RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED:
        return attempt
    if attempt.status != RelatedEntityShortNameValidationStatus.RUNNING:
        _fail("RELATED_SHORT_NAME_VALIDATION_NOT_RUNNING")
    result = profile.result_document
    attempt.target_candidate_observation = candidate
    attempt.target_profile_attempt = profile
    attempt.target_candidate_observation_hash = candidate.observation_hash
    attempt.target_profile_result_hash = profile.result_hash
    attempt.target_profile_allowlist_hash = str(result["allowlisted_profile_hash"])
    attempt.resolved_legal_name = str(result["legal_name"])
    attempt.geographic_region = str(result["geographic_region"])
    attempt.official_domain_hint = str(result["official_domain_hint"])
    attempt.profile_verified_at = _database_now()
    attempt.status = RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "target_candidate_observation",
            "target_profile_attempt",
            "target_candidate_observation_hash",
            "target_profile_result_hash",
            "target_profile_allowlist_hash",
            "resolved_legal_name",
            "geographic_region",
            "official_domain_hint",
            "profile_verified_at",
            "status",
            "updated_at",
        ]
    )
    return attempt


@transaction.atomic
def _apply_verified_proposal(
    *,
    organization_id: UUID,
    attempt_id: UUID,
) -> RelatedEntityShortNameValidationAttempt:
    _set_live_shadow_organization_context(organization_id)
    attempt = (
        RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
        .select_related(
            "committed_observation",
            "target_search_run",
            "target_candidate_observation",
            "target_profile_attempt",
        )
        .get(id=attempt_id, organization_id=organization_id)
    )
    if attempt.status == RelatedEntityShortNameValidationStatus.SUCCEEDED:
        return attempt
    if attempt.status != RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED:
        _fail("RELATED_SHORT_NAME_PROFILE_NOT_VERIFIED")
    observation = reserve_profile_validated_related_entity_observation_v2(
        organization_id=organization_id,
        short_name_validation_attempt_id=attempt.id,
    )
    begin_related_entity_observation_v1(
        organization_id=organization_id,
        observation_attempt_id=observation.id,
    )
    committed_observation = commit_related_entity_observation_v1(
        organization_id=organization_id,
        observation_attempt_id=observation.id,
    )
    if committed_observation.observation_result_hash != attempt.predicted_observation_result_hash:
        _fail("RELATED_SHORT_NAME_OBSERVATION_APPLICATION_DRIFTED")
    discovery = materialize_profile_validated_related_target_discovery_v2(
        organization_id=organization_id,
        short_name_validation_attempt_id=attempt.id,
    )
    attempt.refresh_from_db()
    result = {
        "schema_version": "showra.related-entity-short-name-validation-result.v1",
        "authority_hash": attempt.authority_hash,
        "validation_attempt_ref": str(attempt.id),
        "receipt_ref": attempt.receipt_ref,
        "proposed_target_mention": attempt.proposed_target_mention,
        "proposed_target_mention_hash": attempt.proposed_target_mention_hash,
        "target_search_run_ref": str(attempt.target_search_run_id),
        "target_search_run_query_hash": attempt.target_query_hash,
        "target_candidate_observation_ref": str(attempt.target_candidate_observation_id),
        "target_candidate_observation_hash": attempt.target_candidate_observation_hash,
        "target_profile_attempt_ref": str(attempt.target_profile_attempt_id),
        "target_profile_result_hash": attempt.target_profile_result_hash,
        "target_profile_allowlist_hash": attempt.target_profile_allowlist_hash,
        "resolved_legal_name": attempt.resolved_legal_name,
        "geographic_region": attempt.geographic_region,
        "official_domain_hint": attempt.official_domain_hint,
        "committed_observation_ref": str(attempt.committed_observation_id),
        "committed_observation_result_hash": (attempt.predicted_observation_result_hash),
        "related_target_discovery_ref": str(discovery.related_target_discovery_attempt_id),
        "related_target_discovery_result_hash": discovery.result_hash,
        "qualification_grants": [],
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    attempt.completed_at = _database_now()
    attempt.status = RelatedEntityShortNameValidationStatus.SUCCEEDED
    attempt.result_document = result
    attempt.result_hash = canonical_sha256(result)
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "completed_at",
            "status",
            "result_document",
            "result_hash",
            "updated_at",
        ]
    )
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute(
                "SET CONSTRAINTS "
                "market_related_short_name_validation_triad, "
                "market_related_short_name_observation_triad, "
                "market_related_short_name_discovery_triad IMMEDIATE"
            )
            cursor.execute(
                "SET CONSTRAINTS "
                "market_related_short_name_validation_triad, "
                "market_related_short_name_observation_triad, "
                "market_related_short_name_discovery_triad DEFERRED"
            )
    return attempt


@transaction.atomic
def _terminalize(
    *,
    organization_id: UUID,
    attempt_id: UUID,
    status: str,
    error_code: str,
) -> RelatedEntityShortNameValidationAttempt:
    _set_live_shadow_organization_context(organization_id)
    attempt = (
        RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
        .select_related("target_search_run")
        .get(id=attempt_id, organization_id=organization_id)
    )
    if attempt.status in {
        RelatedEntityShortNameValidationStatus.SUCCEEDED,
        RelatedEntityShortNameValidationStatus.FAILED_TERMINAL,
        RelatedEntityShortNameValidationStatus.AMBIGUOUS,
        RelatedEntityShortNameValidationStatus.CANCELLED,
    }:
        return attempt
    if (
        attempt.target_search_run is not None
        and attempt.target_search_run.status == SearchRunStatus.RUNNING
    ):
        try:
            complete_search_run(
                organization_id=organization_id,
                search_run_id=attempt.target_search_run_id,
                error_code=error_code,
            )
        except Exception as error:
            raise RelatedEntityShortNameValidationConflict(
                "RELATED_SHORT_NAME_TARGET_RECONCILIATION_REQUIRED"
            ) from error
        attempt.target_search_run.refresh_from_db()
        if attempt.target_search_run.status == SearchRunStatus.RUNNING:
            _fail("RELATED_SHORT_NAME_TARGET_RECONCILIATION_REQUIRED")
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = _database_now()
    attempt.full_clean()
    attempt.save(update_fields=["status", "error_code", "completed_at", "updated_at"])
    return attempt


def _run_related_entity_short_name_validation_with_dependencies_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    environment: dict[str, str] | None = None,
    transport: Any = None,
) -> RelatedEntityShortNameValidationExecutionV1:
    """Execute one exact short-name validation, then atomically apply facts."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_SHORT_NAME_ORGANIZATION_INVALID",
    )
    evidence_uuid = _uuid(
        source_evidence_snapshot_id,
        code="RELATED_SHORT_NAME_SOURCE_EVIDENCE_INVALID",
    )
    selection = _select_short_name(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
    )
    validation_id, _, _ = _proposal_ids(selection)
    existing = _load_attempt(
        organization_id=organization_uuid,
        attempt_id=validation_id,
    )
    if existing is not None and existing.status == RelatedEntityShortNameValidationStatus.SUCCEEDED:
        return _execution(existing, state="ALREADY_COMMITTED")
    if existing is not None and existing.status in {
        RelatedEntityShortNameValidationStatus.FAILED_TERMINAL,
        RelatedEntityShortNameValidationStatus.AMBIGUOUS,
        RelatedEntityShortNameValidationStatus.CANCELLED,
    }:
        return _execution(
            existing,
            state=existing.status,
            current_provider_call_count=0,
        )
    attempt = _prepare_short_name_validation(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
    )
    if attempt.status == RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED:
        try:
            applied = _apply_verified_proposal(
                organization_id=organization_uuid,
                attempt_id=attempt.id,
            )
        except Exception as error:
            raise RelatedEntityShortNameValidationConflict(
                "RELATED_SHORT_NAME_APPLICATION_RECONCILIATION_REQUIRED"
            ) from error
        return _execution(
            applied,
            state="COMMITTED_FROM_PROFILE_VERIFIED_REPLAY",
            current_provider_call_count=0,
        )
    try:
        search = execute_cninfo_canonical_search_exact_operation_v1(
            organization_id=organization_uuid,
            study_id=attempt.study_id,
            round_number=2,
            environment=environment,
            transport=transport,
        )
        pair = _resolve_profile_pair(
            attempt=attempt,
            search_attempt_id=search.search_attempt_id,
            candidate_ids=search.candidate_observation_ids,
        )
        complete_search_run(
            organization_id=organization_uuid,
            search_run_id=attempt.target_search_run_id,
        )
        if pair is None:
            terminal = _terminalize(
                organization_id=organization_uuid,
                attempt_id=attempt.id,
                status=RelatedEntityShortNameValidationStatus.FAILED_TERMINAL,
                error_code="RELATED_SHORT_NAME_PROFILE_NOT_FOUND",
            )
            return _execution(terminal, state=terminal.status)
        verified = _profile_verified(
            attempt_id=attempt.id,
            organization_id=organization_uuid,
            candidate=pair[0],
            profile=pair[1],
        )
        applied = _apply_verified_proposal(
            organization_id=organization_uuid,
            attempt_id=verified.id,
        )
        return _execution(applied, state="COMMITTED")
    except Exception as exc:
        recovered = _load_attempt(
            organization_id=organization_uuid,
            attempt_id=attempt.id,
        )
        if (
            recovered is not None
            and recovered.status == RelatedEntityShortNameValidationStatus.SUCCEEDED
        ):
            return _execution(
                recovered,
                state="COMMITTED_AFTER_RESPONSE_LOSS",
                current_provider_call_count=_provider_call_count(recovered),
            )
        if (
            recovered is not None
            and recovered.status == RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED
        ):
            raise RelatedEntityShortNameValidationConflict(
                "RELATED_SHORT_NAME_APPLICATION_RECONCILIATION_REQUIRED"
            ) from exc
        try:
            terminal = _terminalize(
                organization_id=organization_uuid,
                attempt_id=attempt.id,
                status=RelatedEntityShortNameValidationStatus.AMBIGUOUS,
                error_code="RELATED_SHORT_NAME_EXECUTION_AMBIGUOUS",
            )
        except Exception as settlement_error:
            raise RelatedEntityShortNameValidationConflict(
                "RELATED_SHORT_NAME_FAILURE_SETTLEMENT_REQUIRED"
            ) from settlement_error
        raise RelatedEntityShortNameValidationConflict(
            f"{terminal.error_code}: short-name validation failed closed"
        ) from exc


def preflight_related_entity_short_name_validation_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
) -> RelatedEntityShortNameValidationPreflightV1:
    """Production preflight boundary; callers supply only canonical references."""

    return _preflight_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=organization_id,
        source_evidence_snapshot_id=source_evidence_snapshot_id,
    )


def run_related_entity_short_name_validation_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
) -> RelatedEntityShortNameValidationExecutionV1:
    """Production execution boundary; Provider dependencies are server-owned."""

    return _run_related_entity_short_name_validation_with_dependencies_v1(
        organization_id=organization_id,
        source_evidence_snapshot_id=source_evidence_snapshot_id,
    )


__all__ = [
    "RelatedEntityShortNameValidationConflict",
    "RelatedEntityShortNameValidationExecutionV1",
    "RelatedEntityShortNameValidationPreflightV1",
    "preflight_related_entity_short_name_validation_v1",
    "run_related_entity_short_name_validation_v1",
]
