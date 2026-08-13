"""Ref-only deterministic producer for related-customer observations.

Only a committed canonical SourceEvidenceSnapshot reference crosses the public
boundary.  The service revalidates its frozen page spans and commits only one
explicit full legal company name in a customer context.  A disclosed short
name returns a machine-readable continuation reason and is never completed or
committed by this V1 producer.  No model or network call is part of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, NoReturn
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from market_research.models import (
    EvidenceLevel,
    EvidenceReceiptLineageKind,
    RelatedEntityNameKind,
    RelatedEntityObservationAttempt,
    RelatedEntityRelationType,
    SearchAttemptStatus,
    SourceEvidenceSnapshot,
    canonical_sha256,
    text_sha256,
)
from market_research.related_entity_observation_exact_operation import (
    CommittedRelatedEntityObservationV1,
    begin_related_entity_observation_v1,
    commit_related_entity_observation_v1,
    load_committed_related_entity_observation_v1,
    reserve_related_entity_observation_v1,
)
from market_research.services import (
    MarketResearchConflict,
    _set_live_shadow_organization_context,
)

_CUSTOMER_MARKERS = ("主要客户", "客户")
_CLAUSE_TERMINATORS = re.compile(r"[。；;\n\r]")
_LIST_SEPARATORS = re.compile(r"[、，,]")
_LEADING_PUNCTUATION = " \t：:，,、；;（(【[“\"'《<"
_LEADING_CONNECTORS = (
    "主要包括",
    "分别包括",
    "分别为",
    "分别是",
    "包括",
    "如下",
    "为",
    "有",
    "是",
)
_FULL_LEGAL_NAME = re.compile(
    r"(?P<name>[A-Za-z0-9\u4e00-\u9fff·（）()]{2,80}"
    r"(?:股份有限公司|有限责任公司|集团有限公司|有限公司))"
)
_NARRATIVE_PREFIXES = (
    "并",
    "向其",
    "其",
    "报告期",
    "供应",
    "采购",
    "销售",
    "需求",
    "业务",
    "产品",
    "主要",
    "从事",
    "用于",
)


class RelatedEntityObservationOrchestrationConflict(MarketResearchConflict):
    """Stable fail-closed deterministic-producer conflict."""


@dataclass(frozen=True, slots=True)
class RelatedEntityObservationPreflightV1:
    organization_id: UUID
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_fetch_attempt_id: UUID
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    span_ref: str
    selection_hash: str
    target_mention_hash: str
    operation_key: str
    observation_attempt_id: UUID | None
    observation_result_hash: str | None
    state: Literal["READY", "RESERVED", "RUNNING", "ALREADY_COMMITTED"]
    network_request_count: int = 0
    model_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class RelatedEntityObservationExecutionV1:
    organization_id: UUID
    source_evidence_snapshot_id: UUID
    source_evidence_snapshot_hash: str
    source_candidate_observation_id: UUID
    source_candidate_observation_hash: str
    observation_attempt_id: UUID
    observation_result_hash: str
    selector_hash: str
    state: Literal["COMMITTED", "ALREADY_COMMITTED"]
    network_request_count: int = 0
    model_request_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class _SelectedObservation:
    evidence: SourceEvidenceSnapshot
    span_ref: str
    target_start: int
    target_end: int
    context_start: int
    context_end: int
    target_hash: str
    context_hash: str
    selection_hash: str
    operation_key: str


def _fail(code: str) -> NoReturn:
    raise RelatedEntityObservationOrchestrationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _trim_company_prefix(value: str, *, absolute_start: int) -> tuple[str, int]:
    stripped = value.lstrip(_LEADING_PUNCTUATION)
    absolute_start += len(value) - len(stripped)
    changed = True
    while changed:
        changed = False
        for connector in _LEADING_CONNECTORS:
            if stripped.startswith(connector):
                stripped = stripped[len(connector) :]
                absolute_start += len(connector)
                stripped_again = stripped.lstrip(_LEADING_PUNCTUATION)
                absolute_start += len(stripped) - len(stripped_again)
                stripped = stripped_again
                changed = True
                break
    return stripped, absolute_start


def _company_from_segment(
    value: str,
    *,
    absolute_start: int,
) -> tuple[str, int, int] | None:
    cleaned, name_start = _trim_company_prefix(
        value,
        absolute_start=absolute_start,
    )
    legal_match = _FULL_LEGAL_NAME.match(cleaned)
    if legal_match is not None:
        name = legal_match.group("name")
        start = name_start + legal_match.start("name")
        return name, start, start + len(name)
    return None


def _has_explicit_relation_lead(tail: str) -> bool:
    if not tail:
        return False
    if tail[0] in _LEADING_PUNCTUATION:
        return True
    return tail.startswith(_LEADING_CONNECTORS)


def _has_unverified_disclosed_slot(text: str) -> bool:
    for marker in _CUSTOMER_MARKERS:
        for match in re.finditer(re.escape(marker), text):
            tail = text[match.end() :]
            if not _has_explicit_relation_lead(tail):
                continue
            terminator = _CLAUSE_TERMINATORS.search(tail)
            if terminator is not None:
                tail = tail[: terminator.start()]
            first_segment = _LIST_SEPARATORS.split(tail, maxsplit=1)[0]
            cleaned, _ = _trim_company_prefix(
                first_segment,
                absolute_start=0,
            )
            if cleaned.strip():
                return True
    return False


def _validate_canonical_evidence(evidence: SourceEvidenceSnapshot) -> None:
    attempt = evidence.source_fetch_attempt
    candidate = evidence.candidate_observation
    try:
        evidence.full_clean()
        candidate.full_clean()
        if attempt is not None:
            attempt.full_clean()
    except ValidationError:
        _fail("RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_INVALID")
    span_set_document = {
        "schema_version": "showra.source-evidence-text-spans.v1",
        "text_spans": evidence.text_span_documents,
    }
    if (
        evidence.evidence_level != EvidenceLevel.FETCHED_ORIGIN_SNAPSHOT
        or evidence.receipt_lineage_kind != EvidenceReceiptLineageKind.SOURCE_FETCH
        or not evidence.fetch_receipt_verified
        or attempt is None
        or attempt.status != SearchAttemptStatus.SUCCEEDED
        or attempt.candidate_observation_id != candidate.id
        or evidence.snapshot_hash != canonical_sha256(evidence.snapshot_document)
        or evidence.sanitized_content_hash != text_sha256(evidence.sanitized_content)
        or evidence.snapshot_document.get("text_spans") != evidence.text_span_documents
        or evidence.text_span_set_hash != canonical_sha256(span_set_document)
        or evidence.snapshot_document.get("text_span_set_hash") != evidence.text_span_set_hash
    ):
        _fail("RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_INVALID")
    previous_end = -1
    for index, span in enumerate(evidence.text_span_documents):
        if not isinstance(span, dict):
            _fail("RELATED_ENTITY_PRODUCER_SOURCE_SPANS_INVALID")
        start = span.get("start_char_offset")
        end = span.get("end_char_offset")
        span_ref = span.get("span_ref")
        if (
            not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(end, int)
            or isinstance(end, bool)
            or not isinstance(span_ref, str)
            or not span_ref
            or start < 0
            or start >= end
            or end > len(evidence.sanitized_content)
            or (index == 0 and start != 0)
            or start < previous_end
            or (index > 0 and evidence.sanitized_content[previous_end:start] != "\n")
            or span.get("text_hash") != text_sha256(evidence.sanitized_content[start:end])
        ):
            _fail("RELATED_ENTITY_PRODUCER_SOURCE_SPANS_INVALID")
        previous_end = end
    if previous_end != len(evidence.sanitized_content):
        _fail("RELATED_ENTITY_PRODUCER_SOURCE_SPANS_INVALID")


def _company_candidates_in_span(
    *,
    text: str,
    span_start: int,
    source_legal_name: str,
) -> tuple[tuple[int, int, int, int], ...]:
    candidates: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    marker_matches = sorted(
        (
            (match.start(), marker)
            for marker in _CUSTOMER_MARKERS
            for match in re.finditer(re.escape(marker), text)
        ),
        key=lambda item: (item[0], -len(item[1])),
    )
    for marker_start, marker in marker_matches:
        tail_start = marker_start + len(marker)
        tail = text[tail_start:]
        if not _has_explicit_relation_lead(tail):
            continue
        terminator = _CLAUSE_TERMINATORS.search(tail)
        if terminator is not None:
            tail = tail[: terminator.start()]
        segment_start = 0
        for separator in _LIST_SEPARATORS.finditer(tail):
            segments = ((segment_start, separator.start()),)
            segment_start = separator.end()
            for local_start, local_end in segments:
                raw = tail[local_start:local_end]
                if raw.lstrip(_LEADING_PUNCTUATION).startswith(_NARRATIVE_PREFIXES):
                    continue
                absolute = span_start + tail_start + local_start
                company = _company_from_segment(raw, absolute_start=absolute)
                if company is not None:
                    name, target_start, target_end = company
                    if name != source_legal_name and text.count(name) == 1:
                        key = (target_start, target_end)
                        previous = candidates.get(key)
                        context_start = span_start + marker_start
                        current = (
                            target_start,
                            target_end,
                            context_start,
                            target_end,
                        )
                        if previous is None or context_start < previous[2]:
                            candidates[key] = current
        raw = tail[segment_start:]
        if raw.lstrip(_LEADING_PUNCTUATION).startswith(_NARRATIVE_PREFIXES):
            continue
        absolute = span_start + tail_start + segment_start
        company = _company_from_segment(raw, absolute_start=absolute)
        if company is not None:
            name, target_start, target_end = company
            if name != source_legal_name and text.count(name) == 1:
                key = (target_start, target_end)
                previous = candidates.get(key)
                context_start = span_start + marker_start
                current = (target_start, target_end, context_start, target_end)
                if previous is None or context_start < previous[2]:
                    candidates[key] = current
    return tuple(candidates[key] for key in sorted(candidates))


@transaction.atomic
def _select_observation(
    *,
    organization_id: UUID,
    source_evidence_snapshot_id: UUID,
) -> _SelectedObservation:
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
        _fail("RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_NOT_FOUND")
    _validate_canonical_evidence(evidence)
    selections: list[tuple[dict[str, object], int, int, int, int]] = []
    source_name = evidence.candidate_observation.legal_name_hint
    for span in evidence.text_span_documents:
        start = int(span["start_char_offset"])
        end = int(span["end_char_offset"])
        text = evidence.sanitized_content[start:end]
        for offsets in _company_candidates_in_span(
            text=text,
            span_start=start,
            source_legal_name=source_name,
        ):
            selections.append((span, *offsets))
    if not selections and any(
        _has_unverified_disclosed_slot(
            evidence.sanitized_content[
                int(span["start_char_offset"]) : int(span["end_char_offset"])
            ]
        )
        for span in evidence.text_span_documents
    ):
        _fail("RELATED_ENTITY_PRODUCER_FULL_LEGAL_NAME_REQUIRED")
    if len(selections) != 1:
        _fail("RELATED_ENTITY_PRODUCER_SELECTION_NOT_UNIQUE")
    span, target_start, target_end, context_start, context_end = selections[0]
    target = evidence.sanitized_content[target_start:target_end]
    context = evidence.sanitized_content[context_start:context_end]
    if (
        RelatedEntityObservationAttempt._name_kind(target) != RelatedEntityNameKind.FULL_LEGAL_NAME
        or context.count(target) != 1
        or context_end - context_start > 2000
        or not any(marker in context for marker in _CUSTOMER_MARKERS)
    ):
        _fail("RELATED_ENTITY_PRODUCER_SELECTION_INVALID")
    selection_document = {
        "schema_version": "showra.related-entity-observation-production-selection.v1",
        "source_evidence_snapshot_ref": str(evidence.id),
        "source_evidence_snapshot_hash": evidence.snapshot_hash,
        "source_sanitized_content_hash": evidence.sanitized_content_hash,
        "source_text_span_set_hash": evidence.text_span_set_hash,
        "span_ref": span["span_ref"],
        "target_mention_start_char_offset": target_start,
        "target_mention_end_char_offset": target_end,
        "relation_context_start_char_offset": context_start,
        "relation_context_end_char_offset": context_end,
        "relation_type": RelatedEntityRelationType.DIRECT_CUSTOMER,
    }
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.related-entity-observation-operation.v1",
            "source_evidence_snapshot_ref": str(evidence.id),
            "source_evidence_snapshot_hash": evidence.snapshot_hash,
            "source_text_span_set_hash": evidence.text_span_set_hash,
            "span_ref": span["span_ref"],
            "target_mention_start_char_offset": target_start,
            "target_mention_end_char_offset": target_end,
            "relation_context_start_char_offset": context_start,
            "relation_context_end_char_offset": context_end,
            "relation_type": RelatedEntityRelationType.DIRECT_CUSTOMER,
        }
    )
    return _SelectedObservation(
        evidence=evidence,
        span_ref=str(span["span_ref"]),
        target_start=target_start,
        target_end=target_end,
        context_start=context_start,
        context_end=context_end,
        target_hash=text_sha256(target),
        context_hash=text_sha256(context),
        selection_hash=canonical_sha256(selection_document),
        operation_key=f"related-entity-observation:{operation_hash[7:]}",
    )


@transaction.atomic
def preflight_related_entity_observation_from_snapshot_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
) -> RelatedEntityObservationPreflightV1:
    """Select one canonical observation with zero writes and zero I/O."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_PRODUCER_ORGANIZATION_INVALID",
    )
    evidence_uuid = _uuid(
        source_evidence_snapshot_id,
        code="RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    selection = _select_observation(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
    )
    existing = RelatedEntityObservationAttempt.objects.filter(
        organization_id=organization_uuid,
        operation_key=selection.operation_key,
    ).first()
    state: Literal["READY", "RESERVED", "RUNNING", "ALREADY_COMMITTED"]
    result_hash: str | None = None
    if existing is None:
        state = "READY"
    elif existing.status == SearchAttemptStatus.RESERVED:
        state = "RESERVED"
    elif existing.status == SearchAttemptStatus.RUNNING:
        state = "RUNNING"
    elif existing.status == SearchAttemptStatus.SUCCEEDED:
        committed = load_committed_related_entity_observation_v1(
            organization_id=organization_uuid,
            observation_attempt_id=existing.id,
        )
        state = "ALREADY_COMMITTED"
        result_hash = committed.observation_result_hash
    else:
        _fail("RELATED_ENTITY_PRODUCER_ATTEMPT_STATE_INVALID")
    candidate = selection.evidence.candidate_observation
    fetch_attempt = selection.evidence.source_fetch_attempt
    if fetch_attempt is None:  # already closed by canonical validation
        _fail("RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_INVALID")
    return RelatedEntityObservationPreflightV1(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=selection.evidence.id,
        source_evidence_snapshot_hash=selection.evidence.snapshot_hash,
        source_fetch_attempt_id=fetch_attempt.id,
        source_candidate_observation_id=candidate.id,
        source_candidate_observation_hash=candidate.observation_hash,
        span_ref=selection.span_ref,
        selection_hash=selection.selection_hash,
        target_mention_hash=selection.target_hash,
        operation_key=selection.operation_key,
        observation_attempt_id=existing.id if existing is not None else None,
        observation_result_hash=result_hash,
        state=state,
    )


@transaction.atomic
def run_related_entity_observation_from_snapshot_v1(
    *,
    organization_id: UUID | str,
    source_evidence_snapshot_id: UUID | str,
) -> RelatedEntityObservationExecutionV1:
    """Reserve, begin, and commit the unique deterministic observation."""

    organization_uuid = _uuid(
        organization_id,
        code="RELATED_ENTITY_PRODUCER_ORGANIZATION_INVALID",
    )
    evidence_uuid = _uuid(
        source_evidence_snapshot_id,
        code="RELATED_ENTITY_PRODUCER_SOURCE_EVIDENCE_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    selection = _select_observation(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=evidence_uuid,
    )
    existing = RelatedEntityObservationAttempt.objects.filter(
        organization_id=organization_uuid,
        operation_key=selection.operation_key,
    ).first()
    already_committed = existing is not None and existing.status == SearchAttemptStatus.SUCCEEDED
    attempt = reserve_related_entity_observation_v1(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=selection.evidence.id,
        span_ref=selection.span_ref,
        target_mention_start_char_offset=selection.target_start,
        target_mention_end_char_offset=selection.target_end,
        relation_context_start_char_offset=selection.context_start,
        relation_context_end_char_offset=selection.context_end,
        relation_type=RelatedEntityRelationType.DIRECT_CUSTOMER,
    )
    begin_related_entity_observation_v1(
        organization_id=organization_uuid,
        observation_attempt_id=attempt.id,
    )
    committed: CommittedRelatedEntityObservationV1 = commit_related_entity_observation_v1(
        organization_id=organization_uuid,
        observation_attempt_id=attempt.id,
    )
    return RelatedEntityObservationExecutionV1(
        organization_id=organization_uuid,
        source_evidence_snapshot_id=committed.source_evidence_snapshot_id,
        source_evidence_snapshot_hash=committed.source_evidence_snapshot_hash,
        source_candidate_observation_id=committed.source_candidate_observation_id,
        source_candidate_observation_hash=committed.source_candidate_observation_hash,
        observation_attempt_id=committed.observation_attempt_id,
        observation_result_hash=committed.observation_result_hash,
        selector_hash=committed.selector_hash,
        state="ALREADY_COMMITTED" if already_committed else "COMMITTED",
    )


__all__ = [
    "RelatedEntityObservationExecutionV1",
    "RelatedEntityObservationOrchestrationConflict",
    "RelatedEntityObservationPreflightV1",
    "preflight_related_entity_observation_from_snapshot_v1",
    "run_related_entity_observation_from_snapshot_v1",
]
