"""Canonical PostgreSQL sink for one preclaimed CNInfo Search operation.

This module owns no network client and cannot reserve or start an attempt.  Its
caller must first complete the canonical pre-I/O sequence and pass the frozen
``LiveSearchExecutionRequestV1`` to :class:`CninfoCanonicalSearchProviderV1`.
Only the resulting signed page and process-local locator handoffs enter this
sink.  Page receipt, candidate observations and encrypted locator capabilities
are committed in one outer transaction.

The return value contains immutable refs and hashes only.  Exact source URLs,
CNInfo security codes and organization ids never leave this process boundary.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.db import transaction

from market_research.models import SearchOperationKind
from market_research.services import (
    MarketResearchConflict,
    commit_search_page_receipt,
    record_candidate_observation,
)
from market_research.source_locator_services import (
    PersistentSourceLocatorRefV2,
    persist_search_result_source_locator,
)
from providers.cninfo_canonical_search import (
    CninfoCanonicalLocatorHandoffV1,
    CninfoCanonicalSearchProviderV1,
)
from providers.live_search_contracts import LiveSearchResultPageV1


class CninfoCanonicalExactOperationConflict(MarketResearchConflict):
    """Stable fail-closed conflict without source locator disclosure."""


@dataclass(frozen=True, slots=True)
class CninfoCanonicalCandidateCommitRefV1:
    candidate_observation_id: UUID
    provider_candidate_ref: str
    observation_hash: str
    source_ref: str
    source_locator_ref: str
    source_locator_hash: str


@dataclass(frozen=True, slots=True)
class CninfoCanonicalSearchCommitV1:
    search_attempt_id: UUID
    search_page_receipt_id: UUID
    receipt_hash: str
    result_set_hash: str
    provider_receipt_payload_hash: str
    candidate_commits: tuple[CninfoCanonicalCandidateCommitRefV1, ...]


def _conflict(code: str) -> CninfoCanonicalExactOperationConflict:
    return CninfoCanonicalExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        raise _conflict(code) from None


def _validated_handoff_map(
    *,
    page: LiveSearchResultPageV1,
    handoffs: Sequence[CninfoCanonicalLocatorHandoffV1],
    verifier: CninfoCanonicalSearchProviderV1,
) -> dict[str, CninfoCanonicalLocatorHandoffV1]:
    frozen_handoffs = tuple(handoffs)
    if len(frozen_handoffs) != len(page.observations):
        raise _conflict("CNINFO_CANONICAL_LOCATOR_CARDINALITY_MISMATCH")
    by_candidate = {item.candidate_ref: item for item in frozen_handoffs}
    if len(by_candidate) != len(frozen_handoffs):
        raise _conflict("CNINFO_CANONICAL_LOCATOR_DUPLICATE")
    if set(by_candidate) != {item.candidate_ref for item in page.observations}:
        raise _conflict("CNINFO_CANONICAL_LOCATOR_CANDIDATE_MISMATCH")

    for observation in page.observations:
        if len(observation.source_refs) != 1:
            raise _conflict("CNINFO_CANONICAL_SOURCE_REF_CARDINALITY_MISMATCH")
        source = observation.source_refs[0]
        handoff = by_candidate[observation.candidate_ref]
        if (
            handoff.candidate_ref != observation.candidate_ref
            or handoff.issuer_name_hint != observation.legal_name_hint
            or handoff.source_ref != source.source_ref
            or handoff.document_id != source.document_id
            or handoff.source_locator_receipt != source.source_locator_receipt
            or handoff.search_attempt_ref != page.search_attempt_ref
            or handoff.query_hash != page.query_hash
            or handoff.provider_response_hash != page.provider_response_hash
            or handoff.provider_receipt_payload_hash != page.provider_receipt_payload_hash
            or handoff.result_set_hash != page.result_set_hash
            or handoff.captured_at != page.captured_at
            or verifier.verify_locator_handoff(handoff) is not True
        ):
            raise _conflict("CNINFO_CANONICAL_LOCATOR_LINEAGE_MISMATCH")
    return by_candidate


@transaction.atomic
def commit_cninfo_canonical_search_exact_operation_v1(
    *,
    organization_id: UUID | str,
    search_attempt_id: UUID | str,
    result_page: LiveSearchResultPageV1,
    locator_handoffs: Sequence[CninfoCanonicalLocatorHandoffV1],
    receipt_verifier: CninfoCanonicalSearchProviderV1,
    source_locator_encryption_key: bytes,
    source_locator_ttl: timedelta,
    source_locator_revocation_epoch: int = 1,
    actual_cost_micros: int | None = None,
) -> CninfoCanonicalSearchCommitV1:
    """Atomically accept a signed page, candidates and encrypted locators.

    The function deliberately has no Provider/search callback.  Therefore it
    cannot perform I/O before a durable SearchAttempt claim.  It accepts only a
    page whose ``search_attempt_ref`` is the exact caller-supplied attempt.
    """

    if not isinstance(result_page, LiveSearchResultPageV1):
        raise _conflict("CNINFO_CANONICAL_RESULT_PAGE_INVALID")
    if not isinstance(receipt_verifier, CninfoCanonicalSearchProviderV1):
        raise _conflict("CNINFO_CANONICAL_RECEIPT_VERIFIER_INVALID")
    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_CANONICAL_ORGANIZATION_ID_INVALID",
    )
    attempt_uuid = _uuid(
        search_attempt_id,
        code="CNINFO_CANONICAL_SEARCH_ATTEMPT_ID_INVALID",
    )
    if result_page.search_attempt_ref != str(attempt_uuid):
        raise _conflict("CNINFO_CANONICAL_SEARCH_ATTEMPT_MISMATCH")
    handoff_by_candidate = _validated_handoff_map(
        page=result_page,
        handoffs=locator_handoffs,
        verifier=receipt_verifier,
    )

    page = commit_search_page_receipt(
        organization_id=organization_uuid,
        search_attempt_id=attempt_uuid,
        result_page=result_page,
        receipt_verifier=receipt_verifier,
        actual_cost_micros=actual_cost_micros,
    )
    committed: list[CninfoCanonicalCandidateCommitRefV1] = []
    for observation in result_page.observations:
        source = observation.source_refs[0]
        candidate = record_candidate_observation(
            organization_id=organization_uuid,
            search_run_id=page.search_run_id,
            page_receipt_id=page.id,
            provider_candidate_ref=observation.candidate_ref,
            source_id=observation.source_id,
            legal_name_hint=observation.legal_name_hint,
            jurisdiction_hint=observation.jurisdiction_hint,
            registration_identifier_hint=(observation.registration_identifier_hint),
            official_domain_hint=observation.official_domain_hint,
            notice_identifier=observation.notice_identifier,
            notice_title=observation.notice_title,
            buyer_signal_type_hint=observation.buyer_signal_type_hint.value,
            published_at=observation.published_at,
            expires_at=observation.expires_at,
            sanitized_snippet=observation.sanitized_snippet,
            source_refs=observation.source_refs,
            operation_kind=SearchOperationKind.BUYER_EVIDENCE_SEARCH,
        )
        locator: PersistentSourceLocatorRefV2 = persist_search_result_source_locator(
            organization_id=organization_uuid,
            candidate_observation_id=candidate.id,
            source_ref=source.source_ref,
            source_url=handoff_by_candidate[observation.candidate_ref].exact_source_uri,
            encryption_key=source_locator_encryption_key,
            revocation_epoch=source_locator_revocation_epoch,
            ttl=source_locator_ttl,
        )
        committed.append(
            CninfoCanonicalCandidateCommitRefV1(
                candidate_observation_id=candidate.id,
                provider_candidate_ref=candidate.provider_candidate_ref,
                observation_hash=candidate.observation_hash,
                source_ref=source.source_ref,
                source_locator_ref=locator.locator_ref,
                source_locator_hash=locator.locator_hash,
            )
        )

    return CninfoCanonicalSearchCommitV1(
        search_attempt_id=attempt_uuid,
        search_page_receipt_id=page.id,
        receipt_hash=page.receipt_hash,
        result_set_hash=page.result_set_hash,
        provider_receipt_payload_hash=page.provider_receipt_payload_hash,
        candidate_commits=tuple(committed),
    )


__all__ = [
    "CninfoCanonicalCandidateCommitRefV1",
    "CninfoCanonicalExactOperationConflict",
    "CninfoCanonicalSearchCommitV1",
    "commit_cninfo_canonical_search_exact_operation_v1",
]
