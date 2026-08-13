"""Durable exact-operation orchestration for Jiangsu official registry reads."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import NoReturn
from uuid import UUID, uuid4

from django.db import transaction

from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.models import (
    JiangsuOfficialRegistryAttempt,
    SearchAttemptStatus,
)
from market_research.services import (
    MarketResearchConflict,
    _database_now,
    _set_live_shadow_organization_context,
)
from providers.contracts import canonical_sha256
from providers.errors import LiveProviderError
from providers.jiangsu_official_registry import (
    JiangsuOfficialRegistryProviderV1,
    JiangsuOfficialRegistryRequestV1,
    JiangsuOfficialRegistryResultV1,
)
from providers.jiangsu_official_registry_authority import (
    JiangsuOfficialRegistryAuthorityV1,
)


class JiangsuOfficialRegistryExactOperationConflict(MarketResearchConflict):
    """Stable sanitized Jiangsu registry conflict."""


@dataclass(frozen=True, slots=True)
class JiangsuOfficialRegistryExecutionV1:
    attempt_id: UUID
    state: str
    result: JiangsuOfficialRegistryResultV1
    provider_call_count: int
    upstream_request_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CommittedJiangsuOfficialRegistryEvidenceV1:
    organization_id: UUID
    registry_attempt_id: UUID
    registry_result_hash: str
    registry_document_hash: str
    candidate_observation_id: UUID
    candidate_observation_hash: str
    profile_attempt_id: UUID
    profile_result_hash: str
    authority_ref: str
    authority_hash: str
    result: JiangsuOfficialRegistryResultV1


def _fail(code: str) -> NoReturn:
    raise JiangsuOfficialRegistryExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _stored_result(
    attempt: JiangsuOfficialRegistryAttempt,
) -> JiangsuOfficialRegistryResultV1:
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not attempt.provider_receipt_verified
        or not attempt.result_document
        or not attempt.result_hash
        or canonical_sha256(attempt.result_document) != attempt.result_hash
    ):
        _fail("JIANGSU_REGISTRY_RESULT_NOT_COMMITTED")
    try:
        return JiangsuOfficialRegistryResultV1.model_validate_json(
            json.dumps(
                {**attempt.result_document, "result_hash": attempt.result_hash},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("JIANGSU_REGISTRY_RESULT_CORRUPT")


def load_committed_jiangsu_official_registry_evidence_v1(
    *,
    organization_id: UUID | str,
    registry_attempt_id: UUID | str,
) -> CommittedJiangsuOfficialRegistryEvidenceV1:
    """Stable read-only consumer boundary for a multi-source identity bundle."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_REGISTRY_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        registry_attempt_id,
        code="JIANGSU_REGISTRY_ATTEMPT_INVALID",
    )
    try:
        attempt = JiangsuOfficialRegistryAttempt.objects.select_related(
            "candidate_observation",
            "issuer_profile_attempt",
        ).get(id=attempt_uuid, organization_id=organization_uuid)
    except JiangsuOfficialRegistryAttempt.DoesNotExist:
        _fail("JIANGSU_REGISTRY_COMMITTED_EVIDENCE_NOT_FOUND")
    result = _stored_result(attempt)
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_uuid,
        profile_attempt_id=attempt.issuer_profile_attempt_id,
        candidate_observation_id=attempt.candidate_observation_id,
    )
    if (
        attempt.provider_receipt_payload_hash != result.provider_receipt_payload_hash
        or attempt.registry_document_hash != result.registry_document_hash
        or result.registry_attempt_ref != str(attempt.id)
        or result.provider_binding_ref != attempt.authority_ref
        or result.request_hash != attempt.request_hash
        or result.legal_name != profile.result.legal_name
        or result.legal_name != attempt.legal_name
        or result.registration_identifier != attempt.registration_identifier
        or result.jurisdiction != profile.result.geographic_region
        or result.jurisdiction != attempt.jurisdiction
        or result.evidence_level != "OFFICIAL_REGISTRY_RECORD"
        or result.semantic_grants != ()
        or result.official_domain is not None
    ):
        _fail("JIANGSU_REGISTRY_COMMITTED_EVIDENCE_LINEAGE_MISMATCH")
    return CommittedJiangsuOfficialRegistryEvidenceV1(
        organization_id=organization_uuid,
        registry_attempt_id=attempt.id,
        registry_result_hash=attempt.result_hash,
        registry_document_hash=attempt.registry_document_hash,
        candidate_observation_id=attempt.candidate_observation_id,
        candidate_observation_hash=profile.candidate_observation_hash,
        profile_attempt_id=attempt.issuer_profile_attempt_id,
        profile_result_hash=profile.profile_result_hash,
        authority_ref=attempt.authority_ref,
        authority_hash=attempt.authority_hash,
        result=result,
    )


@transaction.atomic
def reserve_jiangsu_official_registry_attempt_v1(
    *,
    organization_id: UUID | str,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
    authority: JiangsuOfficialRegistryAuthorityV1,
    registration_identifier_hint: str | None = None,
    identifier_lookup_attempt_id: UUID | str | None = None,
) -> JiangsuOfficialRegistryAttempt:
    """Persist exact-pair input; new rows require a committed identifier receipt."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_REGISTRY_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    profile_uuid = _uuid(
        profile_attempt_id,
        code="JIANGSU_REGISTRY_PROFILE_ATTEMPT_INVALID",
    )
    candidate_uuid = _uuid(
        candidate_observation_id,
        code="JIANGSU_REGISTRY_CANDIDATE_INVALID",
    )
    if not isinstance(authority, JiangsuOfficialRegistryAuthorityV1):
        _fail("JIANGSU_REGISTRY_AUTHORITY_INVALID")
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_uuid,
        profile_attempt_id=profile_uuid,
        candidate_observation_id=candidate_uuid,
    )
    checked_at = _database_now()
    if not authority.admitted_at <= checked_at < authority.expires_at:
        _fail("JIANGSU_REGISTRY_AUTHORITY_NOT_ACTIVE")
    identifier = None
    if identifier_lookup_attempt_id is not None:
        from market_research.jiangsu_registry_identifier_exact_operation import (
            load_committed_jiangsu_registry_identifier_v1,
        )

        identifier = load_committed_jiangsu_registry_identifier_v1(
            organization_id=organization_uuid,
            identifier_lookup_attempt_id=identifier_lookup_attempt_id,
        )
        if (
            identifier.target_profile_attempt_id != profile_uuid
            or identifier.target_candidate_observation_id != candidate_uuid
            or identifier.legal_name != profile.result.legal_name
            or identifier.jurisdiction != profile.result.geographic_region
            or (
                registration_identifier_hint is not None
                and registration_identifier_hint != identifier.result.registration_identifier
            )
        ):
            _fail("JIANGSU_REGISTRY_IDENTIFIER_RECEIPT_LINEAGE_MISMATCH")
        registration_identifier_hint = identifier.result.registration_identifier
    try:
        provisional_request = JiangsuOfficialRegistryRequestV1(
            registry_attempt_ref=str(uuid4()),
            provider_binding_ref=authority.authority_ref,
            legal_name=profile.result.legal_name,
            registration_identifier=registration_identifier_hint,
            jurisdiction=authority.jurisdiction,
            request_nonce="sha256:" + "0" * 64,
        )
    except (TypeError, ValueError):
        _fail("JIANGSU_REGISTRY_QUERY_HINT_INVALID")
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-operation.v1",
            "candidate_ref": profile.candidate_ref,
            "legal_name": provisional_request.legal_name,
            "registration_identifier_hint": provisional_request.registration_identifier,
        }
    )
    operation_key = f"jiangsu-registry:{operation_hash[7:]}"
    existing = (
        JiangsuOfficialRegistryAttempt.objects.select_for_update()
        .filter(organization_id=organization_uuid, operation_key=operation_key)
        .first()
    )
    if existing is not None:
        if (
            existing.candidate_observation_id != candidate_uuid
            or existing.issuer_profile_attempt_id != profile_uuid
            or existing.legal_name != provisional_request.legal_name
            or existing.registration_identifier != provisional_request.registration_identifier
            or existing.jurisdiction != provisional_request.jurisdiction
            or (
                identifier is not None
                and existing.identifier_lookup_attempt_id != identifier.identifier_lookup_attempt_id
            )
        ):
            _fail("JIANGSU_REGISTRY_RESERVATION_COLLISION")
        return existing
    if identifier is None:
        _fail("JIANGSU_REGISTRY_IDENTIFIER_RECEIPT_REQUIRED")
    attempt_id = uuid4()
    request_nonce = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-request-nonce.v1",
            "attempt_ref": str(attempt_id),
            "candidate_observation_hash": profile.candidate_observation_hash,
            "profile_result_hash": profile.profile_result_hash,
            "authority_hash": authority.authority_hash,
        }
    )
    request = JiangsuOfficialRegistryRequestV1(
        registry_attempt_ref=str(attempt_id),
        provider_binding_ref=authority.authority_ref,
        legal_name=profile.result.legal_name,
        registration_identifier=provisional_request.registration_identifier,
        jurisdiction=authority.jurisdiction,
        request_nonce=request_nonce,
    )
    reservation_expires_at = min(
        checked_at + timedelta(seconds=30),
        authority.expires_at,
    )
    if reservation_expires_at <= checked_at:
        _fail("JIANGSU_REGISTRY_AUTHORITY_EXPIRED")
    attempt = JiangsuOfficialRegistryAttempt(
        id=attempt_id,
        organization_id=organization_uuid,
        correlation_id=profile.candidate_observation_id,
        candidate_observation_id=candidate_uuid,
        issuer_profile_attempt_id=profile_uuid,
        identifier_lookup_attempt_id=identifier.identifier_lookup_attempt_id,
        operation_key=operation_key,
        authority_ref=authority.authority_ref,
        authority_document=authority.model_dump(mode="json"),
        authority_hash=authority.authority_hash,
        provider_id=authority.provider_id,
        provider_version=authority.provider_version,
        source_id=authority.source_id,
        provider_config_hash=authority.provider_config_hash,
        source_policy_hash=authority.source_policy_hash,
        network_policy_hash=authority.network_policy_hash,
        receipt_key_id=authority.receipt_key_id,
        receipt_key_version=authority.receipt_key_version,
        legal_name=request.legal_name,
        registration_identifier=request.registration_identifier,
        jurisdiction=request.jurisdiction,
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


def reserve_jiangsu_official_registry_from_identifier_receipt_v1(
    *,
    organization_id: UUID | str,
    identifier_lookup_attempt_id: UUID | str,
    authority: JiangsuOfficialRegistryAuthorityV1,
) -> JiangsuOfficialRegistryAttempt:
    """Receipt-only production reservation; no legal name or USCC argument."""

    from market_research.jiangsu_registry_identifier_exact_operation import (
        load_committed_jiangsu_registry_identifier_v1,
    )

    identifier = load_committed_jiangsu_registry_identifier_v1(
        organization_id=organization_id,
        identifier_lookup_attempt_id=identifier_lookup_attempt_id,
    )
    return reserve_jiangsu_official_registry_attempt_v1(
        organization_id=organization_id,
        profile_attempt_id=identifier.target_profile_attempt_id,
        candidate_observation_id=identifier.target_candidate_observation_id,
        authority=authority,
        identifier_lookup_attempt_id=identifier.identifier_lookup_attempt_id,
    )


@transaction.atomic
def begin_jiangsu_official_registry_attempt_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
) -> JiangsuOfficialRegistryAttempt:
    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_REGISTRY_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(attempt_id, code="JIANGSU_REGISTRY_ATTEMPT_INVALID")
    try:
        attempt = JiangsuOfficialRegistryAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except JiangsuOfficialRegistryAttempt.DoesNotExist:
        _fail("JIANGSU_REGISTRY_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        return attempt
    if attempt.status != SearchAttemptStatus.RESERVED:
        _fail("JIANGSU_REGISTRY_RECONCILIATION_REQUIRED")
    checked_at = _database_now()
    if checked_at >= attempt.reservation_expires_at:
        _fail("JIANGSU_REGISTRY_RESERVATION_EXPIRED")
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.network_started_at = checked_at
    attempt.full_clean()
    attempt.save(update_fields=["status", "network_started_at", "updated_at"])
    return attempt


@transaction.atomic
def commit_jiangsu_official_registry_result_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
    result: JiangsuOfficialRegistryResultV1,
    receipt_verifier: JiangsuOfficialRegistryProviderV1,
) -> JiangsuOfficialRegistryResultV1:
    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_REGISTRY_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(attempt_id, code="JIANGSU_REGISTRY_ATTEMPT_INVALID")
    if not isinstance(result, JiangsuOfficialRegistryResultV1) or not isinstance(
        receipt_verifier, JiangsuOfficialRegistryProviderV1
    ):
        _fail("JIANGSU_REGISTRY_RESULT_INVALID")
    try:
        attempt = JiangsuOfficialRegistryAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except JiangsuOfficialRegistryAttempt.DoesNotExist:
        _fail("JIANGSU_REGISTRY_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        committed = _stored_result(attempt)
        if committed.result_hash != result.result_hash:
            _fail("JIANGSU_REGISTRY_REPLAY_RESULT_MISMATCH")
        return committed
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("JIANGSU_REGISTRY_COMMIT_PHASE_INVALID")
    completed_at = _database_now()
    checks = (
        (
            "JIANGSU_REGISTRY_RECEIPT_SIGNATURE_INVALID",
            receipt_verifier.verify_receipt(result) is True,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_ATTEMPT_MISMATCH",
            result.registry_attempt_ref == str(attempt.id),
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_AUTHORITY_MISMATCH",
            result.provider_binding_ref == attempt.authority_ref,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_REQUEST_MISMATCH",
            result.request_hash == attempt.request_hash,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_IDENTITY_MISMATCH",
            result.legal_name == attempt.legal_name
            and result.registration_identifier == attempt.registration_identifier
            and result.jurisdiction == attempt.jurisdiction,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_KEY_MISMATCH",
            result.receipt_key_id == attempt.receipt_key_id
            and result.receipt_key_version == attempt.receipt_key_version,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_CAPTURE_WINDOW_INVALID",
            attempt.network_started_at <= result.captured_at < attempt.reservation_expires_at
            and result.captured_at <= completed_at,
        ),
        (
            "JIANGSU_REGISTRY_RECEIPT_EVIDENCE_SCOPE_INVALID",
            result.evidence_level == "OFFICIAL_REGISTRY_RECORD"
            and result.semantic_grants == ()
            and result.official_domain is None,
        ),
    )
    for code, valid in checks:
        if not valid:
            _fail(code)
    attempt.result_document = result.model_dump(mode="json", exclude={"result_hash"})
    attempt.result_hash = result.result_hash
    attempt.registry_document_hash = result.registry_document_hash
    attempt.provider_receipt_payload_hash = result.provider_receipt_payload_hash
    attempt.provider_receipt_verified = True
    attempt.completed_at = completed_at
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "result_document",
            "result_hash",
            "registry_document_hash",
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
    organization_id: UUID,
    attempt_id: UUID,
    status: str,
    error_code: str,
) -> None:
    _set_live_shadow_organization_context(organization_id)
    attempt = JiangsuOfficialRegistryAttempt.objects.select_for_update().get(
        id=attempt_id,
        organization_id=organization_id,
    )
    if attempt.status != SearchAttemptStatus.RUNNING:
        return
    attempt.status = status
    attempt.error_code = error_code
    attempt.completed_at = _database_now()
    attempt.full_clean()
    attempt.save(update_fields=["status", "error_code", "completed_at", "updated_at"])


def execute_jiangsu_official_registry_exact_operation_v1(
    *,
    organization_id: UUID | str,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
    authority: JiangsuOfficialRegistryAuthorityV1,
    provider: JiangsuOfficialRegistryProviderV1,
    registration_identifier_hint: str | None = None,
    identifier_lookup_attempt_id: UUID | str | None = None,
) -> JiangsuOfficialRegistryExecutionV1:
    """Reserve → START → exactly two GETs → signed result commit/replay."""

    if not isinstance(provider, JiangsuOfficialRegistryProviderV1):
        _fail("JIANGSU_REGISTRY_PROVIDER_INVALID")
    if (
        provider._receipt_key_id != authority.receipt_key_id  # noqa: SLF001
        or provider._receipt_key_version  # noqa: SLF001
        != authority.receipt_key_version
    ):
        _fail("JIANGSU_REGISTRY_PROVIDER_AUTHORITY_MISMATCH")
    attempt = reserve_jiangsu_official_registry_attempt_v1(
        organization_id=organization_id,
        profile_attempt_id=profile_attempt_id,
        candidate_observation_id=candidate_observation_id,
        registration_identifier_hint=registration_identifier_hint,
        identifier_lookup_attempt_id=identifier_lookup_attempt_id,
        authority=authority,
    )
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        result = _stored_result(attempt)
        if provider.verify_receipt(result) is not True:
            _fail("JIANGSU_REGISTRY_COMMITTED_RECEIPT_INVALID")
        return JiangsuOfficialRegistryExecutionV1(
            attempt_id=attempt.id,
            state="ALREADY_COMMITTED",
            result=result,
            provider_call_count=0,
            upstream_request_count=0,
        )
    if attempt.identifier_lookup_attempt_id is None:
        _fail("JIANGSU_REGISTRY_LEGACY_NONTERMINAL_RECONCILIATION_REQUIRED")
    if attempt.status == SearchAttemptStatus.RUNNING:
        _settle_failed_attempt(
            organization_id=attempt.organization_id,
            attempt_id=attempt.id,
            status=SearchAttemptStatus.AMBIGUOUS,
            error_code="JIANGSU_REGISTRY_PRIOR_RESPONSE_AMBIGUOUS",
        )
        _fail("JIANGSU_REGISTRY_PRIOR_RESPONSE_RECONCILED")
    if attempt.status in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
        SearchAttemptStatus.CANCELLED,
    }:
        _fail("JIANGSU_REGISTRY_TERMINAL_ATTEMPT_REPLAY_BLOCKED")
    attempt = begin_jiangsu_official_registry_attempt_v1(
        organization_id=organization_id,
        attempt_id=attempt.id,
    )
    request = JiangsuOfficialRegistryRequestV1.model_validate_json(
        json.dumps(attempt.request_document, ensure_ascii=False)
    )
    try:
        result = provider.fetch(request)
        committed = commit_jiangsu_official_registry_result_v1(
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
            code = "JIANGSU_REGISTRY_RESPONSE_AMBIGUOUS"
        try:
            _settle_failed_attempt(
                organization_id=attempt.organization_id,
                attempt_id=attempt.id,
                status=status,
                error_code=code,
            )
        except Exception as settlement_error:
            raise JiangsuOfficialRegistryExactOperationConflict(
                "JIANGSU_REGISTRY_FAILURE_SETTLEMENT_REQUIRED"
            ) from settlement_error
        raise
    return JiangsuOfficialRegistryExecutionV1(
        attempt_id=attempt.id,
        state="COMMITTED",
        result=committed,
        provider_call_count=1,
        upstream_request_count=2,
    )


def execute_jiangsu_official_registry_from_identifier_receipt_v1(
    *,
    organization_id: UUID | str,
    identifier_lookup_attempt_id: UUID | str,
    authority: JiangsuOfficialRegistryAuthorityV1,
    provider: JiangsuOfficialRegistryProviderV1,
) -> JiangsuOfficialRegistryExecutionV1:
    """Production exact-pair operation whose USCC comes only from a receipt."""

    from market_research.jiangsu_registry_identifier_exact_operation import (
        load_committed_jiangsu_registry_identifier_v1,
    )

    identifier = load_committed_jiangsu_registry_identifier_v1(
        organization_id=organization_id,
        identifier_lookup_attempt_id=identifier_lookup_attempt_id,
    )
    return execute_jiangsu_official_registry_exact_operation_v1(
        organization_id=organization_id,
        profile_attempt_id=identifier.target_profile_attempt_id,
        candidate_observation_id=identifier.target_candidate_observation_id,
        authority=authority,
        provider=provider,
        identifier_lookup_attempt_id=identifier.identifier_lookup_attempt_id,
    )


__all__ = [
    "CommittedJiangsuOfficialRegistryEvidenceV1",
    "JiangsuOfficialRegistryExactOperationConflict",
    "JiangsuOfficialRegistryExecutionV1",
    "begin_jiangsu_official_registry_attempt_v1",
    "commit_jiangsu_official_registry_result_v1",
    "execute_jiangsu_official_registry_from_identifier_receipt_v1",
    "execute_jiangsu_official_registry_exact_operation_v1",
    "load_committed_jiangsu_official_registry_evidence_v1",
    "reserve_jiangsu_official_registry_attempt_v1",
    "reserve_jiangsu_official_registry_from_identifier_receipt_v1",
]
