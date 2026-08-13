"""Preclaimed deterministic RELATED_ENTITY_OBSERVATION exact operation.

This operation performs no network or customer-side action.  Its only input is
an immutable canonical V2 source snapshot plus exact offsets inside one
persisted page span.  The target mention is always derived from the committed
sanitized projection; callers cannot supply or complete an entity name.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import NoReturn
from uuid import UUID, uuid4

from django.db import transaction

from market_research.models import (
    EvidenceLevel,
    RelatedEntityNameKind,
    RelatedEntityObservationAttempt,
    RelatedEntityRelationType,
    RelatedEntityShortNameValidationAttempt,
    RelatedEntityShortNameValidationStatus,
    SearchAttemptStatus,
    SourceEvidenceSnapshot,
    text_sha256,
)
from market_research.related_entity_observation_contracts import (
    RelatedEntityObservationResultV1,
)
from market_research.services import MarketResearchConflict, _database_now
from providers.contracts import canonical_sha256


class RelatedEntityObservationExactOperationConflict(MarketResearchConflict):
    """Stable fail-closed related-entity exact-operation conflict."""


@dataclass(frozen=True, slots=True)
class CommittedRelatedEntityObservationV1:
    organization_id: UUID
    observation_attempt_id: UUID
    observation_result_hash: str
    selector_hash: str
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    source_sanitized_content_hash: str
    source_text_span_set_hash: str
    result: RelatedEntityObservationResultV1


@dataclass(frozen=True, slots=True)
class _DerivedSelection:
    evidence: SourceEvidenceSnapshot
    span: dict[str, object]
    target_mention: str
    target_name_kind: str
    target_mention_hash: str
    relation_context_hash: str


def _fail(code: str) -> NoReturn:
    raise RelatedEntityObservationExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _derive_name_kind(target_mention: str) -> str:
    return RelatedEntityObservationAttempt._name_kind(target_mention)


def _load_and_derive(
    *,
    organization_id: UUID,
    source_evidence_snapshot_id: UUID,
    span_ref: str,
    target_mention_start_char_offset: int,
    target_mention_end_char_offset: int,
    relation_context_start_char_offset: int,
    relation_context_end_char_offset: int,
    relation_type: str,
) -> _DerivedSelection:
    try:
        evidence = SourceEvidenceSnapshot.objects.select_related(
            "candidate_observation",
            "source_fetch_attempt",
        ).get(
            id=source_evidence_snapshot_id,
            organization_id=organization_id,
        )
    except SourceEvidenceSnapshot.DoesNotExist:
        _fail("RELATED_ENTITY_SOURCE_EVIDENCE_NOT_FOUND")
    fetch_attempt = evidence.source_fetch_attempt
    if (
        evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or not evidence.fetch_receipt_verified
        or fetch_attempt is None
        or fetch_attempt.status != SearchAttemptStatus.SUCCEEDED
        or not evidence.text_span_documents
        or canonical_sha256(
            {
                "schema_version": "showra.source-evidence-text-spans.v1",
                "text_spans": evidence.text_span_documents,
            }
        )
        != evidence.text_span_set_hash
    ):
        _fail("RELATED_ENTITY_SOURCE_EVIDENCE_NOT_CANONICAL_V2")
    span_matches = [
        item
        for item in evidence.text_span_documents
        if isinstance(item, dict) and item.get("span_ref") == span_ref
    ]
    if len(span_matches) != 1:
        _fail("RELATED_ENTITY_SOURCE_SPAN_NOT_UNIQUE")
    span = span_matches[0]
    span_start = span.get("start_char_offset")
    span_end = span.get("end_char_offset")
    if (
        not isinstance(span_start, int)
        or isinstance(span_start, bool)
        or not isinstance(span_end, int)
        or isinstance(span_end, bool)
        or not all(
            isinstance(value, int) and not isinstance(value, bool)
            for value in (
                target_mention_start_char_offset,
                target_mention_end_char_offset,
                relation_context_start_char_offset,
                relation_context_end_char_offset,
            )
        )
        or not (
            0
            <= span_start
            <= relation_context_start_char_offset
            <= target_mention_start_char_offset
            < target_mention_end_char_offset
            <= relation_context_end_char_offset
            <= span_end
            <= len(evidence.sanitized_content)
        )
        or relation_context_end_char_offset - relation_context_start_char_offset > 2000
    ):
        _fail("RELATED_ENTITY_SELECTION_OFFSETS_INVALID")
    target_mention = evidence.sanitized_content[
        target_mention_start_char_offset:target_mention_end_char_offset
    ]
    relation_context = evidence.sanitized_content[
        relation_context_start_char_offset:relation_context_end_char_offset
    ]
    if (
        not 2 <= len(target_mention) <= 500
        or target_mention != target_mention.strip()
        or any(marker in target_mention.lower() for marker in ("http", "@", "/", "\\"))
        or any(character in target_mention for character in ("\n", "\r", "\t"))
        or relation_context.count(target_mention) != 1
    ):
        _fail("RELATED_ENTITY_TARGET_MENTION_INVALID")
    if relation_type != RelatedEntityRelationType.DIRECT_CUSTOMER or not any(
        marker in relation_context for marker in ("主要客户", "客户")
    ):
        _fail("RELATED_ENTITY_RELATION_NOT_EXPLICIT")
    return _DerivedSelection(
        evidence=evidence,
        span=span,
        target_mention=target_mention,
        target_name_kind=_derive_name_kind(target_mention),
        target_mention_hash=text_sha256(target_mention),
        relation_context_hash=text_sha256(relation_context),
    )


def _selector_document(
    *,
    attempt_id: UUID,
    selection: _DerivedSelection,
    span_ref: str,
    target_mention_start_char_offset: int,
    target_mention_end_char_offset: int,
    relation_context_start_char_offset: int,
    relation_context_end_char_offset: int,
    relation_type: str,
) -> dict[str, object]:
    evidence = selection.evidence
    candidate = evidence.candidate_observation
    return {
        "schema_version": "showra.related-entity-observation-selector.v1",
        "observation_attempt_ref": str(attempt_id),
        "source_evidence_snapshot_ref": str(evidence.id),
        "source_evidence_snapshot_hash": evidence.snapshot_hash,
        "source_candidate_observation_ref": str(candidate.id),
        "source_candidate_observation_hash": candidate.observation_hash,
        "source_sanitized_content_hash": evidence.sanitized_content_hash,
        "source_text_span_set_hash": evidence.text_span_set_hash,
        "span_ref": span_ref,
        "page_status": selection.span["page_status"],
        "page_number": selection.span["page_number"],
        "target_mention_start_char_offset": target_mention_start_char_offset,
        "target_mention_end_char_offset": target_mention_end_char_offset,
        "relation_context_start_char_offset": relation_context_start_char_offset,
        "relation_context_end_char_offset": relation_context_end_char_offset,
        "relation_type": relation_type,
    }


def _stored_result(
    attempt: RelatedEntityObservationAttempt,
) -> RelatedEntityObservationResultV1:
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not attempt.result_document
        or not attempt.result_hash
        or canonical_sha256(attempt.result_document) != attempt.result_hash
    ):
        _fail("RELATED_ENTITY_RESULT_NOT_COMMITTED")
    try:
        return RelatedEntityObservationResultV1.model_validate_json(
            json.dumps(
                {**attempt.result_document, "result_hash": attempt.result_hash},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("RELATED_ENTITY_RESULT_CORRUPT")


def load_committed_related_entity_observation_v1(
    *,
    organization_id: UUID | str,
    observation_attempt_id: UUID | str,
) -> CommittedRelatedEntityObservationV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        observation_attempt_id,
        code="RELATED_ENTITY_ATTEMPT_INVALID",
    )
    try:
        attempt = RelatedEntityObservationAttempt.objects.select_related(
            "source_evidence_snapshot__candidate_observation",
        ).get(id=attempt_uuid, organization_id=organization_uuid)
    except RelatedEntityObservationAttempt.DoesNotExist:
        _fail("RELATED_ENTITY_COMMITTED_OBSERVATION_NOT_FOUND")
    result = _stored_result(attempt)
    evidence = attempt.source_evidence_snapshot
    candidate = evidence.candidate_observation
    selection = _load_and_derive(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence.id,
        span_ref=attempt.span_ref,
        target_mention_start_char_offset=attempt.target_mention_start_char_offset,
        target_mention_end_char_offset=attempt.target_mention_end_char_offset,
        relation_context_start_char_offset=attempt.relation_context_start_char_offset,
        relation_context_end_char_offset=attempt.relation_context_end_char_offset,
        relation_type=attempt.relation_type,
    )
    expected_selector = _selector_document(
        attempt_id=attempt.id,
        selection=selection,
        span_ref=attempt.span_ref,
        target_mention_start_char_offset=attempt.target_mention_start_char_offset,
        target_mention_end_char_offset=attempt.target_mention_end_char_offset,
        relation_context_start_char_offset=attempt.relation_context_start_char_offset,
        relation_context_end_char_offset=attempt.relation_context_end_char_offset,
        relation_type=attempt.relation_type,
    )
    if (
        attempt.source_candidate_observation_id != candidate.id
        or attempt.selector_document != expected_selector
        or attempt.selector_hash != canonical_sha256(expected_selector)
        or attempt.target_mention != selection.target_mention
        or attempt.target_name_kind != selection.target_name_kind
        or attempt.target_mention_hash != selection.target_mention_hash
        or attempt.relation_context_hash != selection.relation_context_hash
        or result.model_dump(mode="json", exclude={"result_hash"}) != attempt.result_document
    ):
        _fail("RELATED_ENTITY_COMMITTED_OBSERVATION_LINEAGE_MISMATCH")
    return CommittedRelatedEntityObservationV1(
        organization_id=organization_uuid,
        observation_attempt_id=attempt.id,
        observation_result_hash=attempt.result_hash,
        selector_hash=attempt.selector_hash,
        source_evidence_snapshot_id=evidence.id,
        source_evidence_snapshot_hash=evidence.snapshot_hash,
        source_candidate_observation_id=candidate.id,
        source_candidate_observation_hash=candidate.observation_hash,
        source_sanitized_content_hash=evidence.sanitized_content_hash,
        source_text_span_set_hash=evidence.text_span_set_hash,
        result=result,
    )


@transaction.atomic
def reserve_related_entity_observation_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    span_ref: str,
    target_mention_start_char_offset: int,
    target_mention_end_char_offset: int,
    relation_context_start_char_offset: int,
    relation_context_end_char_offset: int,
    relation_type: str = RelatedEntityRelationType.DIRECT_CUSTOMER,
) -> RelatedEntityObservationAttempt:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_ORGANIZATION_INVALID",
    )
    evidence_uuid = _uuid(
        source_evidence_snapshot_id,
        code="RELATED_ENTITY_SOURCE_EVIDENCE_INVALID",
    )
    selection = _load_and_derive(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
        span_ref=span_ref,
        target_mention_start_char_offset=target_mention_start_char_offset,
        target_mention_end_char_offset=target_mention_end_char_offset,
        relation_context_start_char_offset=relation_context_start_char_offset,
        relation_context_end_char_offset=relation_context_end_char_offset,
        relation_type=relation_type,
    )
    if selection.target_name_kind == RelatedEntityNameKind.DISCLOSED_NAME:
        _fail("RELATED_ENTITY_DISCLOSED_NAME_VALIDATION_REQUIRED")
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.related-entity-observation-operation.v1",
            "source_evidence_snapshot_ref": str(selection.evidence.id),
            "source_evidence_snapshot_hash": selection.evidence.snapshot_hash,
            "source_text_span_set_hash": selection.evidence.text_span_set_hash,
            "span_ref": span_ref,
            "target_mention_start_char_offset": target_mention_start_char_offset,
            "target_mention_end_char_offset": target_mention_end_char_offset,
            "relation_context_start_char_offset": relation_context_start_char_offset,
            "relation_context_end_char_offset": relation_context_end_char_offset,
            "relation_type": relation_type,
        }
    )
    operation_key = f"related-entity-observation:{operation_hash[7:]}"
    existing = (
        RelatedEntityObservationAttempt.objects.select_for_update()
        .filter(organization_id=organization_uuid, operation_key=operation_key)
        .first()
    )
    if existing is not None:
        return existing
    attempt_id = uuid4()
    selector = _selector_document(
        attempt_id=attempt_id,
        selection=selection,
        span_ref=span_ref,
        target_mention_start_char_offset=target_mention_start_char_offset,
        target_mention_end_char_offset=target_mention_end_char_offset,
        relation_context_start_char_offset=relation_context_start_char_offset,
        relation_context_end_char_offset=relation_context_end_char_offset,
        relation_type=relation_type,
    )
    attempt = RelatedEntityObservationAttempt(
        id=attempt_id,
        organization_id=organization_uuid,
        correlation_id=selection.evidence.correlation_id,
        source_evidence_snapshot=selection.evidence,
        source_candidate_observation=selection.evidence.candidate_observation,
        operation_key=operation_key,
        relation_type=relation_type,
        span_ref=span_ref,
        source_snapshot_hash=selection.evidence.snapshot_hash,
        source_sanitized_content_hash=selection.evidence.sanitized_content_hash,
        source_text_span_set_hash=selection.evidence.text_span_set_hash,
        target_mention_start_char_offset=target_mention_start_char_offset,
        target_mention_end_char_offset=target_mention_end_char_offset,
        relation_context_start_char_offset=relation_context_start_char_offset,
        relation_context_end_char_offset=relation_context_end_char_offset,
        selector_document=selector,
        selector_hash=canonical_sha256(selector),
        reserved_at=_database_now(),
        status=SearchAttemptStatus.RESERVED,
    )
    attempt.full_clean()
    attempt.save(force_insert=True)
    return attempt


@transaction.atomic
def reserve_profile_validated_related_entity_observation_v2(
    *,
    organization_id: UUID | str,
    short_name_validation_attempt_id: UUID | str,
) -> RelatedEntityObservationAttempt:
    """Materialize a RESERVED observation only from a verified V2 proposal."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_ORGANIZATION_INVALID",
    )
    validation_uuid = _uuid(
        short_name_validation_attempt_id,
        code="RELATED_ENTITY_SHORT_NAME_VALIDATION_INVALID",
    )
    try:
        validation = (
            RelatedEntityShortNameValidationAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "source_evidence_snapshot__candidate_observation",
                "target_profile_attempt",
                "committed_observation",
            )
            .get(id=validation_uuid, organization_id=organization_uuid)
        )
    except RelatedEntityShortNameValidationAttempt.DoesNotExist:
        _fail("RELATED_ENTITY_SHORT_NAME_VALIDATION_NOT_FOUND")
    if validation.status not in {
        RelatedEntityShortNameValidationStatus.PROFILE_VERIFIED,
        RelatedEntityShortNameValidationStatus.SUCCEEDED,
    }:
        _fail("RELATED_ENTITY_SHORT_NAME_PROFILE_NOT_VERIFIED")
    if validation.committed_observation is not None:
        existing = validation.committed_observation
        if existing.id != validation.predicted_observation_id:
            _fail("RELATED_ENTITY_SHORT_NAME_OBSERVATION_REPLAY_CONFLICT")
        return existing
    selection = _load_and_derive(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=validation.source_evidence_snapshot_id,
        span_ref=validation.span_ref,
        target_mention_start_char_offset=(validation.target_mention_start_char_offset),
        target_mention_end_char_offset=validation.target_mention_end_char_offset,
        relation_context_start_char_offset=(validation.relation_context_start_char_offset),
        relation_context_end_char_offset=validation.relation_context_end_char_offset,
        relation_type=RelatedEntityRelationType.DIRECT_CUSTOMER,
    )
    selector = _selector_document(
        attempt_id=validation.predicted_observation_id,
        selection=selection,
        span_ref=validation.span_ref,
        target_mention_start_char_offset=(validation.target_mention_start_char_offset),
        target_mention_end_char_offset=validation.target_mention_end_char_offset,
        relation_context_start_char_offset=(validation.relation_context_start_char_offset),
        relation_context_end_char_offset=validation.relation_context_end_char_offset,
        relation_type=RelatedEntityRelationType.DIRECT_CUSTOMER,
    )
    result_document = {
        **selector,
        "schema_version": "showra.related-entity-observation-result.v1",
        "target_mention": selection.target_mention,
        "target_name_kind": selection.target_name_kind,
        "target_mention_hash": selection.target_mention_hash,
        "relation_context_hash": selection.relation_context_hash,
        "assertion_scope": "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION",
        "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        "qualification_grants": [],
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    if (
        selection.target_name_kind != RelatedEntityNameKind.DISCLOSED_NAME
        or selection.target_mention != validation.proposed_target_mention
        or selection.target_mention_hash != validation.proposed_target_mention_hash
        or selection.relation_context_hash != validation.relation_context_hash
        or selector != validation.selector_document
        or canonical_sha256(selector) != validation.selector_hash
        or result_document != validation.predicted_observation_result_document
        or canonical_sha256(result_document) != validation.predicted_observation_result_hash
    ):
        _fail("RELATED_ENTITY_SHORT_NAME_SELECTION_DRIFTED")
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.related-entity-observation-operation.v1",
            "source_evidence_snapshot_ref": str(selection.evidence.id),
            "source_evidence_snapshot_hash": selection.evidence.snapshot_hash,
            "source_text_span_set_hash": selection.evidence.text_span_set_hash,
            "span_ref": validation.span_ref,
            "target_mention_start_char_offset": (validation.target_mention_start_char_offset),
            "target_mention_end_char_offset": (validation.target_mention_end_char_offset),
            "relation_context_start_char_offset": (validation.relation_context_start_char_offset),
            "relation_context_end_char_offset": (validation.relation_context_end_char_offset),
            "relation_type": RelatedEntityRelationType.DIRECT_CUSTOMER,
        }
    )
    attempt = RelatedEntityObservationAttempt(
        id=validation.predicted_observation_id,
        organization_id=organization_uuid,
        correlation_id=selection.evidence.correlation_id,
        source_evidence_snapshot=selection.evidence,
        source_candidate_observation=selection.evidence.candidate_observation,
        operation_key=f"related-entity-observation:{operation_hash[7:]}",
        relation_type=RelatedEntityRelationType.DIRECT_CUSTOMER,
        span_ref=validation.span_ref,
        source_snapshot_hash=selection.evidence.snapshot_hash,
        source_sanitized_content_hash=selection.evidence.sanitized_content_hash,
        source_text_span_set_hash=selection.evidence.text_span_set_hash,
        target_mention_start_char_offset=(validation.target_mention_start_char_offset),
        target_mention_end_char_offset=validation.target_mention_end_char_offset,
        relation_context_start_char_offset=(validation.relation_context_start_char_offset),
        relation_context_end_char_offset=validation.relation_context_end_char_offset,
        selector_document=selector,
        selector_hash=canonical_sha256(selector),
        reserved_at=_database_now(),
        status=SearchAttemptStatus.RESERVED,
    )
    attempt.full_clean()
    attempt.save(force_insert=True)
    validation.committed_observation = attempt
    validation.full_clean()
    validation.save(update_fields=["committed_observation", "updated_at"])
    return attempt


@transaction.atomic
def begin_related_entity_observation_v1(
    *,
    organization_id: UUID | str,
    observation_attempt_id: UUID | str,
) -> RelatedEntityObservationAttempt:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        observation_attempt_id,
        code="RELATED_ENTITY_ATTEMPT_INVALID",
    )
    try:
        attempt = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except RelatedEntityObservationAttempt.DoesNotExist:
        _fail("RELATED_ENTITY_ATTEMPT_NOT_FOUND")
    if attempt.status in {SearchAttemptStatus.RUNNING, SearchAttemptStatus.SUCCEEDED}:
        return attempt
    if attempt.status != SearchAttemptStatus.RESERVED:
        _fail("RELATED_ENTITY_ATTEMPT_NOT_RESERVED")
    attempt.started_at = _database_now()
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.full_clean()
    attempt.save(update_fields=["started_at", "status", "updated_at"])
    return attempt


@transaction.atomic
def commit_related_entity_observation_v1(
    *,
    organization_id: UUID | str,
    observation_attempt_id: UUID | str,
) -> CommittedRelatedEntityObservationV1:
    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        observation_attempt_id,
        code="RELATED_ENTITY_ATTEMPT_INVALID",
    )
    try:
        attempt = RelatedEntityObservationAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except RelatedEntityObservationAttempt.DoesNotExist:
        _fail("RELATED_ENTITY_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        return load_committed_related_entity_observation_v1(
            organization_id=organization_uuid,
            observation_attempt_id=attempt.id,
        )
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("RELATED_ENTITY_ATTEMPT_NOT_RUNNING")
    selection = _load_and_derive(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=attempt.source_evidence_snapshot_id,
        span_ref=attempt.span_ref,
        target_mention_start_char_offset=attempt.target_mention_start_char_offset,
        target_mention_end_char_offset=attempt.target_mention_end_char_offset,
        relation_context_start_char_offset=attempt.relation_context_start_char_offset,
        relation_context_end_char_offset=attempt.relation_context_end_char_offset,
        relation_type=attempt.relation_type,
    )
    selector = _selector_document(
        attempt_id=attempt.id,
        selection=selection,
        span_ref=attempt.span_ref,
        target_mention_start_char_offset=attempt.target_mention_start_char_offset,
        target_mention_end_char_offset=attempt.target_mention_end_char_offset,
        relation_context_start_char_offset=attempt.relation_context_start_char_offset,
        relation_context_end_char_offset=attempt.relation_context_end_char_offset,
        relation_type=attempt.relation_type,
    )
    if selector != attempt.selector_document or canonical_sha256(selector) != attempt.selector_hash:
        _fail("RELATED_ENTITY_SELECTOR_CHANGED")
    result_document = {
        **selector,
        "schema_version": "showra.related-entity-observation-result.v1",
        "target_mention": selection.target_mention,
        "target_name_kind": selection.target_name_kind,
        "target_mention_hash": selection.target_mention_hash,
        "relation_context_hash": selection.relation_context_hash,
        "assertion_scope": "SOURCE_TEXT_EXPLICIT_CUSTOMER_MENTION",
        "evidence_level": EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT,
        "qualification_grants": [],
        "customer_side_effect_count": 0,
        "external_write_count": 0,
    }
    attempt.completed_at = _database_now()
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.target_mention = selection.target_mention
    attempt.target_name_kind = selection.target_name_kind
    attempt.target_mention_hash = selection.target_mention_hash
    attempt.relation_context_hash = selection.relation_context_hash
    attempt.result_document = result_document
    attempt.result_hash = canonical_sha256(result_document)
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "completed_at",
            "status",
            "target_mention",
            "target_name_kind",
            "target_mention_hash",
            "relation_context_hash",
            "result_document",
            "result_hash",
            "updated_at",
        ]
    )
    return load_committed_related_entity_observation_v1(
        organization_id=organization_uuid,
        observation_attempt_id=attempt.id,
    )


def execute_related_entity_observation_exact_operation_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
    span_ref: str,
    target_mention_start_char_offset: int,
    target_mention_end_char_offset: int,
    relation_context_start_char_offset: int,
    relation_context_end_char_offset: int,
    relation_type: str = RelatedEntityRelationType.DIRECT_CUSTOMER,
) -> CommittedRelatedEntityObservationV1:
    attempt = reserve_related_entity_observation_v1(
        organization_id=organization_id,
        source_evidence_snapshot_id=source_evidence_snapshot_id,
        span_ref=span_ref,
        target_mention_start_char_offset=target_mention_start_char_offset,
        target_mention_end_char_offset=target_mention_end_char_offset,
        relation_context_start_char_offset=relation_context_start_char_offset,
        relation_context_end_char_offset=relation_context_end_char_offset,
        relation_type=relation_type,
    )
    begin_related_entity_observation_v1(
        organization_id=organization_id,
        observation_attempt_id=attempt.id,
    )
    return commit_related_entity_observation_v1(
        organization_id=organization_id,
        observation_attempt_id=attempt.id,
    )


__all__ = [
    "CommittedRelatedEntityObservationV1",
    "RelatedEntityObservationExactOperationConflict",
    "begin_related_entity_observation_v1",
    "commit_related_entity_observation_v1",
    "execute_related_entity_observation_exact_operation_v1",
    "load_committed_related_entity_observation_v1",
    "reserve_profile_validated_related_entity_observation_v2",
    "reserve_related_entity_observation_v1",
]
