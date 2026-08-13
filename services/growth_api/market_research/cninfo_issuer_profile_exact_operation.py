"""Preclaimed exact-operation ledger for one CNInfo issuer-profile read.

The profile endpoint is used only to turn CNInfo's own security short name into
the explicit ``ORGNAME`` published by CNInfo.  It remains issuer-origin
evidence: this module never creates a registry identity, operating status,
domain-ownership assertion, buyer predicate, or Journey/Page authorization.

Reservation, network START, Provider I/O, and receipt commit are deliberately
separate durable phases.  A RUNNING/AMBIGUOUS attempt is never fetched again;
only an already committed signed result may be replayed without network I/O.
"""

from __future__ import annotations

import json
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NoReturn
from uuid import UUID, uuid4

from django.db import transaction

from market_research.models import (
    CninfoIssuerProfileAttempt,
    SearchAttempt,
    SearchAttemptStatus,
    SearchCandidateObservation,
    search_provider_binding_fingerprint,
)
from market_research.services import (
    MarketResearchConflict,
    _assert_live_shadow_preflight,
    _database_now,
)
from providers.cninfo_issuer_profile import (
    CninfoIssuerProfileProviderV1,
    CninfoIssuerProfileRequestV1,
    CninfoIssuerProfileResultV1,
    cninfo_issuer_profile_candidate_ref_v1,
    cninfo_issuer_profile_target_hash_v1,
    cninfo_issuer_profile_target_ref_v1,
)
from providers.contracts import canonical_sha256
from providers.errors import LiveProviderError
from providers.live_search_contracts import LiveSearchExecutionRequestV1
from providers.official_disclosure_lookup import OfficialDisclosureDiscoveryTargetV1


class CninfoIssuerProfileExactOperationConflict(MarketResearchConflict):
    """Stable fail-closed profile exact-operation conflict."""


@dataclass(frozen=True, slots=True)
class CninfoIssuerProfileExecutionV1:
    attempt_id: UUID
    state: str
    result: CninfoIssuerProfileResultV1
    provider_call_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CommittedCninfoIssuerProfileEvidenceV1:
    organization_id: UUID
    profile_attempt_id: UUID
    profile_result_hash: str
    parent_search_attempt_id: UUID
    search_run_id: UUID
    candidate_observation_id: UUID
    candidate_ref: str
    candidate_observation_hash: str
    candidate_source_ref_set_hash: str
    resolved_identity_id: UUID | None
    resolved_identity_hash: str | None
    result: CninfoIssuerProfileResultV1


def _fail(code: str) -> NoReturn:
    raise CninfoIssuerProfileExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _load_parent(
    *,
    organization_id: UUID,
    parent_search_attempt_id: UUID,
    for_update: bool,
) -> SearchAttempt:
    queryset = SearchAttempt.objects.select_related(
        "search_run__study__search_provider_binding",
        "provider_admission",
    )
    if for_update:
        queryset = queryset.select_for_update(of=("self",))
    try:
        return queryset.get(
            id=parent_search_attempt_id,
            organization_id=organization_id,
        )
    except SearchAttempt.DoesNotExist:
        _fail("CNINFO_ISSUER_PROFILE_PARENT_NOT_FOUND")


def _assert_parent_authority(
    *,
    parent: SearchAttempt,
    execution_request: LiveSearchExecutionRequestV1,
    checked_at: datetime,
) -> None:
    study = parent.search_run.study
    binding = study.search_provider_binding
    admission = parent.provider_admission
    _assert_live_shadow_preflight(study, checked_at=checked_at)
    if (
        parent.status != SearchAttemptStatus.RUNNING
        or parent.operation_key is None
        or admission is None
        or parent.search_run.provider_binding_id != binding.id
        or admission.provider_binding_id != binding.id
        or admission.binding_fingerprint != search_provider_binding_fingerprint(binding)
        or not admission.issued_at <= checked_at < admission.expires_at
        or not binding.admitted_at <= checked_at
        or (binding.expires_at is not None and checked_at >= binding.expires_at)
        or (
            binding.source_policy_expires_at is not None
            and checked_at >= binding.source_policy_expires_at
        )
        or not _execution_request_matches_parent(
            parent=parent,
            execution_request=execution_request,
        )
    ):
        _fail("CNINFO_ISSUER_PROFILE_PARENT_AUTHORITY_MISMATCH")


def _execution_request_matches_parent(
    *,
    parent: SearchAttempt,
    execution_request: LiveSearchExecutionRequestV1,
) -> bool:
    return (
        execution_request.search_attempt_ref == str(parent.id)
        and execution_request.provider_binding_ref == str(parent.search_run.provider_binding_id)
        and execution_request.request_nonce == parent.request_nonce
        and execution_request.query_hash == parent.query_hash
        and canonical_sha256(execution_request) == parent.execution_request_hash
        and execution_request.model_dump(mode="json") == parent.execution_request_document
    )


def _stored_result(attempt: CninfoIssuerProfileAttempt) -> CninfoIssuerProfileResultV1:
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not attempt.result_document
        or not attempt.result_hash
        or canonical_sha256(attempt.result_document) != attempt.result_hash
    ):
        _fail("CNINFO_ISSUER_PROFILE_RESULT_NOT_COMMITTED")
    try:
        return CninfoIssuerProfileResultV1.model_validate_json(
            json.dumps(
                {**attempt.result_document, "result_hash": attempt.result_hash},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("CNINFO_ISSUER_PROFILE_RESULT_CORRUPT")


def load_committed_cninfo_issuer_profile_evidence_v1(
    *,
    organization_id: UUID | str,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
) -> CommittedCninfoIssuerProfileEvidenceV1:
    """Read and deterministically close one profile-attempt→Candidate binding.

    This is the stable consumer boundary for an IdentityEvidenceBundle.  It
    verifies committed hashes and exact Search lineage, but intentionally does
    not turn the issuer profile into registry evidence or resolve an identity.
    """

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_ISSUER_PROFILE_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        profile_attempt_id,
        code="CNINFO_ISSUER_PROFILE_ATTEMPT_INVALID",
    )
    candidate_uuid = _uuid(
        candidate_observation_id,
        code="CNINFO_ISSUER_PROFILE_CANDIDATE_INVALID",
    )
    try:
        attempt = CninfoIssuerProfileAttempt.objects.select_related(
            "parent_search_attempt__search_run"
        ).get(id=attempt_uuid, organization_id=organization_uuid)
        candidate = SearchCandidateObservation.objects.select_related(
            "page_receipt__search_attempt",
            "resolved_identity",
        ).get(id=candidate_uuid, organization_id=organization_uuid)
    except (
        CninfoIssuerProfileAttempt.DoesNotExist,
        SearchCandidateObservation.DoesNotExist,
    ):
        _fail("CNINFO_ISSUER_PROFILE_COMMITTED_EVIDENCE_NOT_FOUND")
    result = _stored_result(attempt)
    identity = candidate.resolved_identity
    if (
        not attempt.provider_receipt_verified
        or attempt.provider_receipt_payload_hash != result.provider_receipt_payload_hash
        or result.profile_attempt_ref != str(attempt.id)
        or result.parent_search_attempt_ref != str(attempt.parent_search_attempt_id)
        or result.provider_binding_ref != str(attempt.search_provider_binding_id)
        or result.target_ref != attempt.target_ref
        or result.target_hash != attempt.target_hash
        or result.canonical_candidate_ref != attempt.canonical_candidate_ref
        or result.request_hash != attempt.request_hash
        or result.security_code != attempt.security_code
        or result.cninfo_organization_id != attempt.cninfo_organization_id
        or result.issuer_name_hint != attempt.issuer_name_hint
        or candidate.search_run_id != attempt.parent_search_attempt.search_run_id
        or candidate.page_receipt.search_attempt_id != attempt.parent_search_attempt_id
        or candidate.provider_candidate_ref != attempt.canonical_candidate_ref
        or candidate.legal_name_hint != result.legal_name
        or candidate.jurisdiction_hint != result.geographic_region
        or candidate.registration_identifier_hint != ""
        or candidate.official_domain_hint != ""
        or candidate.buyer_signal_type_hint != "UNKNOWN"
        or canonical_sha256(candidate.observation_document) != candidate.observation_hash
        or canonical_sha256({"source_refs": candidate.source_ref_documents})
        != candidate.source_ref_set_hash
    ):
        _fail("CNINFO_ISSUER_PROFILE_CANDIDATE_LINEAGE_MISMATCH")
    return CommittedCninfoIssuerProfileEvidenceV1(
        organization_id=organization_uuid,
        profile_attempt_id=attempt.id,
        profile_result_hash=attempt.result_hash,
        parent_search_attempt_id=attempt.parent_search_attempt_id,
        search_run_id=candidate.search_run_id,
        candidate_observation_id=candidate.id,
        candidate_ref=candidate.provider_candidate_ref,
        candidate_observation_hash=candidate.observation_hash,
        candidate_source_ref_set_hash=candidate.source_ref_set_hash,
        resolved_identity_id=identity.id if identity is not None else None,
        resolved_identity_hash=(identity.identity_hash if identity is not None else None),
        result=result,
    )


@transaction.atomic
def reserve_cninfo_issuer_profile_attempt_v1(
    *,
    organization_id: UUID | str,
    parent_search_attempt_id: UUID | str,
    execution_request: LiveSearchExecutionRequestV1,
    target: OfficialDisclosureDiscoveryTargetV1,
) -> CninfoIssuerProfileAttempt:
    """Persist an exact request before any issuer-profile Provider I/O."""

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_ISSUER_PROFILE_ORGANIZATION_INVALID",
    )
    parent_uuid = _uuid(
        parent_search_attempt_id,
        code="CNINFO_ISSUER_PROFILE_PARENT_INVALID",
    )
    if not isinstance(execution_request, LiveSearchExecutionRequestV1):
        _fail("CNINFO_ISSUER_PROFILE_EXECUTION_REQUEST_INVALID")
    if not isinstance(target, OfficialDisclosureDiscoveryTargetV1):
        _fail("CNINFO_ISSUER_PROFILE_TARGET_INVALID")
    checked_at = _database_now()
    parent = _load_parent(
        organization_id=organization_uuid,
        parent_search_attempt_id=parent_uuid,
        for_update=True,
    )
    target_hash = cninfo_issuer_profile_target_hash_v1(target)
    target_ref = cninfo_issuer_profile_target_ref_v1(target)
    operation_key = f"cninfo-profile:{parent.id}:{target_hash.removeprefix('sha256:')[:40]}"
    existing = (
        CninfoIssuerProfileAttempt.objects.select_for_update()
        .filter(organization_id=organization_uuid, operation_key=operation_key)
        .first()
    )
    if existing is not None:
        if (
            existing.parent_search_attempt_id != parent.id
            or existing.target_ref != target_ref
            or existing.target_hash != target_hash
            or not _execution_request_matches_parent(
                parent=parent,
                execution_request=execution_request,
            )
        ):
            _fail("CNINFO_ISSUER_PROFILE_RESERVATION_COLLISION")
        return existing

    _assert_parent_authority(
        parent=parent,
        execution_request=execution_request,
        checked_at=checked_at,
    )

    attempt_id = uuid4()
    request_nonce = canonical_sha256(
        {
            "schema_version": "showra.cninfo-issuer-profile-request-nonce.v1",
            "attempt_ref": str(attempt_id),
            "parent_request_nonce": parent.request_nonce,
            "target_hash": target_hash,
        }
    )
    request = CninfoIssuerProfileRequestV1(
        profile_attempt_ref=str(attempt_id),
        parent_search_attempt_ref=str(parent.id),
        provider_binding_ref=str(parent.search_run.provider_binding_id),
        target_ref=target_ref,
        target_hash=target_hash,
        canonical_candidate_ref=cninfo_issuer_profile_candidate_ref_v1(target),
        security_code=target.security_code,
        cninfo_organization_id=target.cninfo_organization_id,
        issuer_name_hint=target.issuer_name_hint,
        geographic_regions=execution_request.query.geographic_regions,
        request_nonce=request_nonce,
    )
    admission = parent.provider_admission
    binding = parent.search_run.study.search_provider_binding
    deadlines = [
        checked_at + timedelta(seconds=admission.reservation_ttl_seconds),
        admission.expires_at,
        parent.search_run.study.expires_at,
    ]
    if binding.expires_at is not None:
        deadlines.append(binding.expires_at)
    if binding.source_policy_expires_at is not None:
        deadlines.append(binding.source_policy_expires_at)
    reservation_expires_at = min(deadlines)
    if reservation_expires_at <= checked_at:
        _fail("CNINFO_ISSUER_PROFILE_AUTHORITY_EXPIRED")
    attempt = CninfoIssuerProfileAttempt(
        id=attempt_id,
        organization_id=organization_uuid,
        correlation_id=parent.correlation_id,
        parent_search_attempt=parent,
        search_provider_binding=binding,
        provider_admission=admission,
        operation_key=operation_key,
        target_ref=target_ref,
        target_hash=target_hash,
        canonical_candidate_ref=request.canonical_candidate_ref,
        security_code=target.security_code,
        cninfo_organization_id=target.cninfo_organization_id,
        issuer_name_hint=target.issuer_name_hint,
        geographic_regions=list(execution_request.query.geographic_regions),
        request_nonce=request_nonce,
        request_document=request.model_dump(mode="json"),
        request_hash=canonical_sha256(request),
        reserved_at=checked_at,
        reservation_expires_at=reservation_expires_at,
        status=SearchAttemptStatus.RESERVED,
    )
    attempt.full_clean()
    attempt.save(force_insert=True)
    return attempt


@transaction.atomic
def begin_cninfo_issuer_profile_attempt_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
    execution_request: LiveSearchExecutionRequestV1,
) -> CninfoIssuerProfileAttempt:
    """Commit durable START in its own transaction before Provider I/O."""

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_ISSUER_PROFILE_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        attempt_id,
        code="CNINFO_ISSUER_PROFILE_ATTEMPT_INVALID",
    )
    try:
        attempt = (
            CninfoIssuerProfileAttempt.objects.select_for_update(of=("self",))
            .select_related(
                "parent_search_attempt__search_run__study__search_provider_binding",
                "provider_admission",
            )
            .get(id=attempt_uuid, organization_id=organization_uuid)
        )
    except CninfoIssuerProfileAttempt.DoesNotExist:
        _fail("CNINFO_ISSUER_PROFILE_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        return attempt
    if attempt.status != SearchAttemptStatus.RESERVED:
        _fail("CNINFO_ISSUER_PROFILE_RECONCILIATION_REQUIRED")
    checked_at = _database_now()
    if checked_at >= attempt.reservation_expires_at:
        _fail("CNINFO_ISSUER_PROFILE_RESERVATION_EXPIRED")
    _assert_parent_authority(
        parent=attempt.parent_search_attempt,
        execution_request=execution_request,
        checked_at=checked_at,
    )
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.network_started_at = checked_at
    attempt.full_clean()
    attempt.save(update_fields=["status", "network_started_at", "updated_at"])
    return attempt


@transaction.atomic
def commit_cninfo_issuer_profile_result_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
    result: CninfoIssuerProfileResultV1,
    receipt_verifier: CninfoIssuerProfileProviderV1,
) -> CninfoIssuerProfileResultV1:
    """Atomically commit only one verified allowlisted signed projection."""

    organization_uuid = _uuid(
        organization_id,
        code="CNINFO_ISSUER_PROFILE_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        attempt_id,
        code="CNINFO_ISSUER_PROFILE_ATTEMPT_INVALID",
    )
    if not isinstance(result, CninfoIssuerProfileResultV1) or not isinstance(
        receipt_verifier, CninfoIssuerProfileProviderV1
    ):
        _fail("CNINFO_ISSUER_PROFILE_RESULT_INVALID")
    try:
        attempt = CninfoIssuerProfileAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except CninfoIssuerProfileAttempt.DoesNotExist:
        _fail("CNINFO_ISSUER_PROFILE_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        committed = _stored_result(attempt)
        if committed.result_hash != result.result_hash:
            _fail("CNINFO_ISSUER_PROFILE_REPLAY_RESULT_MISMATCH")
        return committed
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("CNINFO_ISSUER_PROFILE_COMMIT_PHASE_INVALID")
    completed_at = _database_now()
    if (
        receipt_verifier.verify_receipt(result) is not True
        or result.profile_attempt_ref != str(attempt.id)
        or result.parent_search_attempt_ref != str(attempt.parent_search_attempt_id)
        or result.provider_binding_ref != str(attempt.search_provider_binding_id)
        or result.target_ref != attempt.target_ref
        or result.target_hash != attempt.target_hash
        or result.canonical_candidate_ref != attempt.canonical_candidate_ref
        or result.request_hash != attempt.request_hash
        or result.security_code != attempt.security_code
        or result.cninfo_organization_id != attempt.cninfo_organization_id
        or result.issuer_name_hint != attempt.issuer_name_hint
        or result.captured_at < attempt.network_started_at
        or result.captured_at >= attempt.reservation_expires_at
        or result.captured_at > completed_at
    ):
        _fail("CNINFO_ISSUER_PROFILE_RECEIPT_LINEAGE_MISMATCH")
    result_document = result.model_dump(mode="json", exclude={"result_hash"})
    attempt.result_document = result_document
    attempt.result_hash = result.result_hash
    attempt.provider_receipt_payload_hash = result.provider_receipt_payload_hash
    attempt.provider_receipt_verified = True
    attempt.completed_at = completed_at
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "result_document",
            "result_hash",
            "provider_receipt_payload_hash",
            "provider_receipt_verified",
            "completed_at",
            "status",
            "updated_at",
        ]
    )
    return result


@transaction.atomic
def _settle_failed_attempt(
    *,
    attempt_id: UUID,
    status: str,
    error_code: str,
) -> None:
    attempt = CninfoIssuerProfileAttempt.objects.select_for_update().get(id=attempt_id)
    if attempt.status != SearchAttemptStatus.RUNNING:
        return
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = _database_now()
    attempt.full_clean()
    attempt.save(update_fields=["status", "error_code", "completed_at", "updated_at"])


def execute_cninfo_issuer_profile_exact_operation_v1(
    *,
    organization_id: UUID | str,
    parent_search_attempt_id: UUID | str,
    execution_request: LiveSearchExecutionRequestV1,
    target: OfficialDisclosureDiscoveryTargetV1,
    provider: CninfoIssuerProfileProviderV1,
) -> CninfoIssuerProfileExecutionV1:
    """Reserve → START → fetch once → atomically commit/replay one profile."""

    if not isinstance(provider, CninfoIssuerProfileProviderV1):
        _fail("CNINFO_ISSUER_PROFILE_PROVIDER_INVALID")
    attempt = reserve_cninfo_issuer_profile_attempt_v1(
        organization_id=organization_id,
        parent_search_attempt_id=parent_search_attempt_id,
        execution_request=execution_request,
        target=target,
    )
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        result = _stored_result(attempt)
        if provider.verify_receipt(result) is not True:
            _fail("CNINFO_ISSUER_PROFILE_COMMITTED_RECEIPT_INVALID")
        return CninfoIssuerProfileExecutionV1(
            attempt_id=attempt.id,
            state="ALREADY_COMMITTED",
            result=result,
            provider_call_count=0,
        )
    attempt = begin_cninfo_issuer_profile_attempt_v1(
        organization_id=organization_id,
        attempt_id=attempt.id,
        execution_request=execution_request,
    )
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        result = _stored_result(attempt)
        return CninfoIssuerProfileExecutionV1(
            attempt_id=attempt.id,
            state="ALREADY_COMMITTED",
            result=result,
            provider_call_count=0,
        )
    request = CninfoIssuerProfileRequestV1.model_validate_json(
        json.dumps(
            attempt.request_document,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    try:
        result = provider.fetch(request)
        committed = commit_cninfo_issuer_profile_result_v1(
            organization_id=organization_id,
            attempt_id=attempt.id,
            result=result,
            receipt_verifier=provider,
        )
    except Exception as error:
        if isinstance(error, LiveProviderError) and not error.retryable:
            status = SearchAttemptStatus.FAILED_TERMINAL
            code = error.code
        else:
            status = SearchAttemptStatus.AMBIGUOUS
            code = "CNINFO_ISSUER_PROFILE_RESPONSE_AMBIGUOUS"
        with suppress(Exception):
            _settle_failed_attempt(
                attempt_id=attempt.id,
                status=status,
                error_code=code,
            )
        # Never hide the original Provider/commit failure. A surviving RUNNING
        # row is itself fail-closed and cannot be fetched again.
        raise
    return CninfoIssuerProfileExecutionV1(
        attempt_id=attempt.id,
        state="COMMITTED",
        result=committed,
        provider_call_count=1,
    )


__all__ = [
    "CninfoIssuerProfileExactOperationConflict",
    "CninfoIssuerProfileExecutionV1",
    "CommittedCninfoIssuerProfileEvidenceV1",
    "begin_cninfo_issuer_profile_attempt_v1",
    "commit_cninfo_issuer_profile_result_v1",
    "execute_cninfo_issuer_profile_exact_operation_v1",
    "load_committed_cninfo_issuer_profile_evidence_v1",
    "reserve_cninfo_issuer_profile_attempt_v1",
]
