"""Durable exact operation for observation-bound Jiangsu identifier discovery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import NoReturn
from uuid import UUID, uuid4

from django.db import transaction

from market_research.models import (
    JiangsuRegistryIdentifierDiscoveryAttempt,
    SearchAttemptStatus,
)
from market_research.related_target_discovery_exact_operation import (
    load_committed_related_target_discovery_v1,
)
from market_research.services import (
    MarketResearchConflict,
    _database_now,
    _set_live_shadow_organization_context,
)
from providers.contracts import canonical_sha256
from providers.errors import LiveProviderError
from providers.jiangsu_registry_identifier_discovery import (
    JiangsuRegistryIdentifierDiscoveryProviderV1,
    JiangsuRegistryIdentifierDiscoveryRequestV1,
    JiangsuRegistryIdentifierDiscoveryResultV1,
)
from providers.jiangsu_registry_identifier_discovery_authority import (
    JiangsuRegistryIdentifierDiscoveryAuthorityV1,
)


class JiangsuRegistryIdentifierExactOperationConflict(MarketResearchConflict):
    """Stable sanitized identifier-discovery conflict."""


@dataclass(frozen=True, slots=True)
class JiangsuRegistryIdentifierExecutionV1:
    attempt_id: UUID
    state: str
    result: JiangsuRegistryIdentifierDiscoveryResultV1
    provider_call_count: int
    upstream_request_count: int
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class CommittedJiangsuRegistryIdentifierV1:
    organization_id: UUID
    identifier_lookup_attempt_id: UUID
    identifier_result_hash: str
    identifier_document_hash: str
    authority_ref: str
    authority_hash: str
    related_target_discovery_attempt_id: UUID
    related_target_discovery_result_hash: str
    related_target_discovery_lineage_hash: str
    related_entity_observation_id: UUID
    related_entity_observation_result_hash: str
    source_study_id: UUID
    source_search_run_id: UUID
    source_candidate_observation_id: UUID
    source_evidence_snapshot_id: UUID
    target_search_run_id: UUID
    target_candidate_observation_id: UUID
    target_candidate_observation_hash: str
    target_profile_attempt_id: UUID
    target_profile_result_hash: str
    legal_name: str
    jurisdiction: str
    result: JiangsuRegistryIdentifierDiscoveryResultV1


def _fail(code: str) -> NoReturn:
    raise JiangsuRegistryIdentifierExactOperationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


def _stored_result(
    attempt: JiangsuRegistryIdentifierDiscoveryAttempt,
) -> JiangsuRegistryIdentifierDiscoveryResultV1:
    if (
        attempt.status != SearchAttemptStatus.SUCCEEDED
        or not attempt.provider_receipt_verified
        or not attempt.result_document
        or not attempt.result_hash
        or canonical_sha256(attempt.result_document) != attempt.result_hash
    ):
        _fail("JIANGSU_IDENTIFIER_RESULT_NOT_COMMITTED")
    try:
        return JiangsuRegistryIdentifierDiscoveryResultV1.model_validate_json(
            json.dumps(
                {**attempt.result_document, "result_hash": attempt.result_hash},
                ensure_ascii=False,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
    except (TypeError, ValueError):
        _fail("JIANGSU_IDENTIFIER_RESULT_CORRUPT")


@transaction.atomic
def load_committed_jiangsu_registry_identifier_v1(
    *,
    organization_id: UUID | str,
    identifier_lookup_attempt_id: UUID | str,
) -> CommittedJiangsuRegistryIdentifierV1:
    """Stable receipt-only consumer boundary; never discovers a latest row."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTIFIER_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(
        identifier_lookup_attempt_id,
        code="JIANGSU_IDENTIFIER_ATTEMPT_INVALID",
    )
    try:
        attempt = JiangsuRegistryIdentifierDiscoveryAttempt.objects.select_related(
            "related_target_discovery",
            "related_entity_observation",
            "target_candidate_observation",
            "target_profile_attempt",
        ).get(id=attempt_uuid, organization_id=organization_uuid)
    except JiangsuRegistryIdentifierDiscoveryAttempt.DoesNotExist:
        _fail("JIANGSU_IDENTIFIER_COMMITTED_RECEIPT_NOT_FOUND")
    result = _stored_result(attempt)
    discovery = load_committed_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=attempt.related_target_discovery_id,
        target_candidate_observation_id=attempt.target_candidate_observation_id,
    )
    if (
        result.identifier_lookup_attempt_ref != str(attempt.id)
        or result.provider_binding_ref != attempt.authority_ref
        or result.request_hash != attempt.request_hash
        or result.related_entity_observation_ref != str(discovery.related_entity_observation_id)
        or result.related_entity_observation_hash
        != discovery.related_entity_observation_result_hash
        or result.target_profile_attempt_ref != str(discovery.target_profile_attempt_id)
        or result.target_profile_result_hash != discovery.target_profile_result_hash
        or result.target_candidate_observation_ref != str(discovery.target_candidate_observation_id)
        or result.target_candidate_observation_hash != discovery.target_candidate_observation_hash
        or result.legal_name != discovery.legal_name
        or result.legal_name != attempt.legal_name
        or result.jurisdiction != discovery.geographic_region
        or result.jurisdiction != attempt.jurisdiction
        or result.identifier_document_hash != attempt.identifier_document_hash
        or result.provider_receipt_payload_hash != attempt.provider_receipt_payload_hash
        or result.evidence_level != "OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"
        or result.semantic_grants != ()
        or result.official_domain is not None
        or discovery.result_hash != attempt.related_target_discovery_result_hash
    ):
        _fail("JIANGSU_IDENTIFIER_COMMITTED_LINEAGE_MISMATCH")
    return CommittedJiangsuRegistryIdentifierV1(
        organization_id=organization_uuid,
        identifier_lookup_attempt_id=attempt.id,
        identifier_result_hash=attempt.result_hash,
        identifier_document_hash=attempt.identifier_document_hash,
        authority_ref=attempt.authority_ref,
        authority_hash=attempt.authority_hash,
        related_target_discovery_attempt_id=discovery.related_target_discovery_attempt_id,
        related_target_discovery_result_hash=discovery.result_hash,
        related_target_discovery_lineage_hash=discovery.lineage_hash,
        related_entity_observation_id=discovery.related_entity_observation_id,
        related_entity_observation_result_hash=(discovery.related_entity_observation_result_hash),
        source_study_id=discovery.source_study_id,
        source_search_run_id=discovery.source_search_run_id,
        source_candidate_observation_id=discovery.source_candidate_observation_id,
        source_evidence_snapshot_id=discovery.source_evidence_snapshot_id,
        target_search_run_id=discovery.target_search_run_id,
        target_candidate_observation_id=discovery.target_candidate_observation_id,
        target_candidate_observation_hash=discovery.target_candidate_observation_hash,
        target_profile_attempt_id=discovery.target_profile_attempt_id,
        target_profile_result_hash=discovery.target_profile_result_hash,
        legal_name=discovery.legal_name,
        jurisdiction=discovery.geographic_region,
        result=result,
    )


@transaction.atomic
def reserve_jiangsu_registry_identifier_attempt_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
    authority: JiangsuRegistryIdentifierDiscoveryAuthorityV1,
) -> JiangsuRegistryIdentifierDiscoveryAttempt:
    """Freeze all target authority before the first official-registry GET."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTIFIER_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    discovery_uuid = _uuid(
        related_target_discovery_attempt_id,
        code="JIANGSU_IDENTIFIER_TARGET_DISCOVERY_INVALID",
    )
    candidate_uuid = _uuid(
        target_candidate_observation_id,
        code="JIANGSU_IDENTIFIER_TARGET_CANDIDATE_INVALID",
    )
    if not isinstance(authority, JiangsuRegistryIdentifierDiscoveryAuthorityV1):
        _fail("JIANGSU_IDENTIFIER_AUTHORITY_INVALID")
    discovery = load_committed_related_target_discovery_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=discovery_uuid,
        target_candidate_observation_id=candidate_uuid,
    )
    checked_at = _database_now()
    if not authority.admitted_at <= checked_at < authority.expires_at:
        _fail("JIANGSU_IDENTIFIER_AUTHORITY_NOT_ACTIVE")
    if discovery.geographic_region != authority.jurisdiction:
        _fail("JIANGSU_IDENTIFIER_JURISDICTION_NOT_AUTHORIZED")
    operation_hash = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-identifier-operation.v1",
            "related_target_discovery_ref": str(discovery.related_target_discovery_attempt_id),
            "related_target_discovery_result_hash": discovery.result_hash,
            "target_candidate_observation_ref": str(discovery.target_candidate_observation_id),
            "target_candidate_observation_hash": (discovery.target_candidate_observation_hash),
            "target_profile_attempt_ref": str(discovery.target_profile_attempt_id),
            "target_profile_result_hash": discovery.target_profile_result_hash,
            "legal_name": discovery.legal_name,
            "jurisdiction": discovery.geographic_region,
        }
    )
    operation_key = f"jiangsu-identifier:{operation_hash[7:]}"
    existing = (
        JiangsuRegistryIdentifierDiscoveryAttempt.objects.select_for_update()
        .filter(organization_id=organization_uuid, operation_key=operation_key)
        .first()
    )
    if existing is not None:
        if (
            existing.related_target_discovery_id != discovery.related_target_discovery_attempt_id
            or existing.related_entity_observation_id != discovery.related_entity_observation_id
            or existing.target_candidate_observation_id != discovery.target_candidate_observation_id
            or existing.target_profile_attempt_id != discovery.target_profile_attempt_id
            or existing.legal_name != discovery.legal_name
            or existing.jurisdiction != discovery.geographic_region
        ):
            _fail("JIANGSU_IDENTIFIER_RESERVATION_COLLISION")
        return existing
    attempt_id = uuid4()
    request_nonce = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-identifier-nonce.v1",
            "attempt_ref": str(attempt_id),
            "related_target_discovery_result_hash": discovery.result_hash,
            "target_candidate_observation_hash": (discovery.target_candidate_observation_hash),
            "target_profile_result_hash": discovery.target_profile_result_hash,
            "authority_hash": authority.authority_hash,
        }
    )
    request = JiangsuRegistryIdentifierDiscoveryRequestV1(
        identifier_lookup_attempt_ref=str(attempt_id),
        provider_binding_ref=authority.authority_ref,
        related_entity_observation_ref=str(discovery.related_entity_observation_id),
        related_entity_observation_hash=(discovery.related_entity_observation_result_hash),
        target_profile_attempt_ref=str(discovery.target_profile_attempt_id),
        target_profile_result_hash=discovery.target_profile_result_hash,
        target_candidate_observation_ref=str(discovery.target_candidate_observation_id),
        target_candidate_observation_hash=(discovery.target_candidate_observation_hash),
        legal_name=discovery.legal_name,
        jurisdiction=discovery.geographic_region,
        request_nonce=request_nonce,
    )
    reservation_expires_at = min(
        checked_at + timedelta(seconds=30),
        authority.expires_at,
    )
    if reservation_expires_at <= checked_at:
        _fail("JIANGSU_IDENTIFIER_AUTHORITY_EXPIRED")
    attempt = JiangsuRegistryIdentifierDiscoveryAttempt(
        id=attempt_id,
        organization_id=organization_uuid,
        correlation_id=discovery.target_candidate_observation_id,
        related_target_discovery_id=discovery.related_target_discovery_attempt_id,
        related_entity_observation_id=discovery.related_entity_observation_id,
        target_candidate_observation_id=discovery.target_candidate_observation_id,
        target_profile_attempt_id=discovery.target_profile_attempt_id,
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
        related_target_discovery_result_hash=discovery.result_hash,
        related_entity_observation_result_hash=(discovery.related_entity_observation_result_hash),
        target_candidate_observation_hash=(discovery.target_candidate_observation_hash),
        target_profile_result_hash=discovery.target_profile_result_hash,
        legal_name=request.legal_name,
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


@transaction.atomic
def begin_jiangsu_registry_identifier_attempt_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
) -> JiangsuRegistryIdentifierDiscoveryAttempt:
    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTIFIER_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(attempt_id, code="JIANGSU_IDENTIFIER_ATTEMPT_INVALID")
    try:
        attempt = JiangsuRegistryIdentifierDiscoveryAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except JiangsuRegistryIdentifierDiscoveryAttempt.DoesNotExist:
        _fail("JIANGSU_IDENTIFIER_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        return attempt
    if attempt.status != SearchAttemptStatus.RESERVED:
        _fail("JIANGSU_IDENTIFIER_RECONCILIATION_REQUIRED")
    checked_at = _database_now()
    if checked_at >= attempt.reservation_expires_at:
        _fail("JIANGSU_IDENTIFIER_RESERVATION_EXPIRED")
    attempt.status = SearchAttemptStatus.RUNNING
    attempt.network_started_at = checked_at
    attempt.full_clean()
    attempt.save(update_fields=["status", "network_started_at", "updated_at"])
    return attempt


@transaction.atomic
def commit_jiangsu_registry_identifier_result_v1(
    *,
    organization_id: UUID | str,
    attempt_id: UUID | str,
    result: JiangsuRegistryIdentifierDiscoveryResultV1,
    receipt_verifier: JiangsuRegistryIdentifierDiscoveryProviderV1,
) -> JiangsuRegistryIdentifierDiscoveryResultV1:
    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTIFIER_ORGANIZATION_INVALID",
    )
    _set_live_shadow_organization_context(organization_uuid)
    attempt_uuid = _uuid(attempt_id, code="JIANGSU_IDENTIFIER_ATTEMPT_INVALID")
    if not isinstance(result, JiangsuRegistryIdentifierDiscoveryResultV1) or not isinstance(
        receipt_verifier,
        JiangsuRegistryIdentifierDiscoveryProviderV1,
    ):
        _fail("JIANGSU_IDENTIFIER_RESULT_INVALID")
    try:
        attempt = JiangsuRegistryIdentifierDiscoveryAttempt.objects.select_for_update().get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except JiangsuRegistryIdentifierDiscoveryAttempt.DoesNotExist:
        _fail("JIANGSU_IDENTIFIER_ATTEMPT_NOT_FOUND")
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        committed = _stored_result(attempt)
        if committed.result_hash != result.result_hash:
            _fail("JIANGSU_IDENTIFIER_REPLAY_RESULT_MISMATCH")
        return committed
    if attempt.status != SearchAttemptStatus.RUNNING:
        _fail("JIANGSU_IDENTIFIER_COMMIT_PHASE_INVALID")
    completed_at = _database_now()
    checks = (
        (
            "JIANGSU_IDENTIFIER_RECEIPT_SIGNATURE_INVALID",
            receipt_verifier.verify_receipt(result) is True,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_ATTEMPT_MISMATCH",
            result.identifier_lookup_attempt_ref == str(attempt.id),
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_AUTHORITY_MISMATCH",
            result.provider_binding_ref == attempt.authority_ref,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_REQUEST_MISMATCH",
            result.request_hash == attempt.request_hash,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_LINEAGE_MISMATCH",
            result.related_entity_observation_ref == str(attempt.related_entity_observation_id)
            and result.related_entity_observation_hash
            == attempt.related_entity_observation_result_hash
            and result.target_profile_attempt_ref == str(attempt.target_profile_attempt_id)
            and result.target_profile_result_hash == attempt.target_profile_result_hash
            and result.target_candidate_observation_ref
            == str(attempt.target_candidate_observation_id)
            and result.target_candidate_observation_hash
            == attempt.target_candidate_observation_hash,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_TARGET_MISMATCH",
            result.legal_name == attempt.legal_name and result.jurisdiction == attempt.jurisdiction,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_KEY_MISMATCH",
            result.receipt_key_id == attempt.receipt_key_id
            and result.receipt_key_version == attempt.receipt_key_version,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_CAPTURE_WINDOW_INVALID",
            attempt.network_started_at <= result.captured_at < attempt.reservation_expires_at
            and result.captured_at <= completed_at,
        ),
        (
            "JIANGSU_IDENTIFIER_RECEIPT_EVIDENCE_SCOPE_INVALID",
            result.evidence_level == "OFFICIAL_REGISTRY_IDENTIFIER_DISCOVERY"
            and result.semantic_grants == ()
            and result.official_domain is None,
        ),
    )
    for code, valid in checks:
        if not valid:
            _fail(code)
    attempt.result_document = result.model_dump(mode="json", exclude={"result_hash"})
    attempt.result_hash = result.result_hash
    attempt.identifier_document_hash = result.identifier_document_hash
    attempt.provider_receipt_payload_hash = result.provider_receipt_payload_hash
    attempt.provider_receipt_verified = True
    attempt.completed_at = completed_at
    attempt.status = SearchAttemptStatus.SUCCEEDED
    attempt.full_clean()
    attempt.save(
        update_fields=[
            "result_document",
            "result_hash",
            "identifier_document_hash",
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
    attempt = JiangsuRegistryIdentifierDiscoveryAttempt.objects.select_for_update().get(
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


def execute_jiangsu_registry_identifier_exact_operation_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
    authority: JiangsuRegistryIdentifierDiscoveryAuthorityV1,
    provider: JiangsuRegistryIdentifierDiscoveryProviderV1,
) -> JiangsuRegistryIdentifierExecutionV1:
    """Reserve → START → two GETs → signed receipt commit/replay."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTIFIER_ORGANIZATION_INVALID",
    )
    if not isinstance(provider, JiangsuRegistryIdentifierDiscoveryProviderV1):
        _fail("JIANGSU_IDENTIFIER_PROVIDER_INVALID")
    if (
        provider._receipt_key_id != authority.receipt_key_id  # noqa: SLF001
        or provider._receipt_key_version  # noqa: SLF001
        != authority.receipt_key_version
    ):
        _fail("JIANGSU_IDENTIFIER_PROVIDER_AUTHORITY_MISMATCH")
    attempt = reserve_jiangsu_registry_identifier_attempt_v1(
        organization_id=organization_uuid,
        related_target_discovery_attempt_id=related_target_discovery_attempt_id,
        target_candidate_observation_id=target_candidate_observation_id,
        authority=authority,
    )
    if attempt.status == SearchAttemptStatus.SUCCEEDED:
        result = _stored_result(attempt)
        if provider.verify_receipt(result) is not True:
            _fail("JIANGSU_IDENTIFIER_COMMITTED_RECEIPT_INVALID")
        return JiangsuRegistryIdentifierExecutionV1(
            attempt_id=attempt.id,
            state="ALREADY_COMMITTED",
            result=result,
            provider_call_count=0,
            upstream_request_count=0,
        )
    if attempt.status == SearchAttemptStatus.RUNNING:
        _settle_failed_attempt(
            organization_id=organization_uuid,
            attempt_id=attempt.id,
            status=SearchAttemptStatus.AMBIGUOUS,
            error_code="JIANGSU_IDENTIFIER_PRIOR_RESPONSE_AMBIGUOUS",
        )
        _fail("JIANGSU_IDENTIFIER_PRIOR_RESPONSE_RECONCILED")
    if attempt.status in {
        SearchAttemptStatus.FAILED_RETRYABLE,
        SearchAttemptStatus.FAILED_TERMINAL,
        SearchAttemptStatus.AMBIGUOUS,
        SearchAttemptStatus.CANCELLED,
    }:
        _fail("JIANGSU_IDENTIFIER_TERMINAL_ATTEMPT_REPLAY_BLOCKED")
    attempt = begin_jiangsu_registry_identifier_attempt_v1(
        organization_id=organization_uuid,
        attempt_id=attempt.id,
    )
    request = JiangsuRegistryIdentifierDiscoveryRequestV1.model_validate_json(
        json.dumps(attempt.request_document, ensure_ascii=False)
    )
    try:
        result = provider.fetch(request)
        committed = commit_jiangsu_registry_identifier_result_v1(
            organization_id=organization_uuid,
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
            code = "JIANGSU_IDENTIFIER_RESPONSE_AMBIGUOUS"
        try:
            _settle_failed_attempt(
                organization_id=organization_uuid,
                attempt_id=attempt.id,
                status=status,
                error_code=code,
            )
        except Exception as settlement_error:
            raise JiangsuRegistryIdentifierExactOperationConflict(
                "JIANGSU_IDENTIFIER_FAILURE_SETTLEMENT_REQUIRED"
            ) from settlement_error
        raise
    return JiangsuRegistryIdentifierExecutionV1(
        attempt_id=attempt.id,
        state="COMMITTED",
        result=committed,
        provider_call_count=1,
        upstream_request_count=2,
    )


__all__ = [
    "CommittedJiangsuRegistryIdentifierV1",
    "JiangsuRegistryIdentifierExactOperationConflict",
    "JiangsuRegistryIdentifierExecutionV1",
    "begin_jiangsu_registry_identifier_attempt_v1",
    "commit_jiangsu_registry_identifier_result_v1",
    "execute_jiangsu_registry_identifier_exact_operation_v1",
    "load_committed_jiangsu_registry_identifier_v1",
    "reserve_jiangsu_registry_identifier_attempt_v1",
]
