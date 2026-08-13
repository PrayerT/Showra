"""Production-facing orchestration for one Jiangsu registry exact read."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    JiangsuOfficialRegistryExecutionV1,
    execute_jiangsu_official_registry_exact_operation_v1,
    execute_jiangsu_official_registry_from_identifier_receipt_v1,
)
from market_research.jiangsu_registry_identifier_exact_operation import (
    load_committed_jiangsu_registry_identifier_v1,
)
from market_research.services import _database_now
from providers.contracts import canonical_sha256
from providers.jiangsu_official_registry import JiangsuOfficialRegistryRequestV1
from providers.jiangsu_official_registry_authority import (
    build_jiangsu_official_registry_authority_v1,
)
from providers.jiangsu_official_registry_loader import (
    load_jiangsu_official_registry_v1,
)


@dataclass(frozen=True, slots=True)
class JiangsuOfficialRegistryPreflightV1:
    organization_id: UUID
    profile_attempt_id: UUID
    candidate_observation_id: UUID
    candidate_observation_hash: str
    profile_result_hash: str
    authority_ref: str
    authority_hash: str
    provider_id: str
    provider_version: str
    source_id: str
    jurisdiction: str
    receipt_key_id: str
    receipt_key_version: str
    state: str = "READY"
    network_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


@dataclass(frozen=True, slots=True)
class JiangsuOfficialRegistryReceiptPreflightV1:
    organization_id: UUID
    identifier_lookup_attempt_id: UUID
    identifier_result_hash: str
    identifier_document_hash: str
    related_target_discovery_attempt_id: UUID
    related_target_discovery_result_hash: str
    profile_attempt_id: UUID
    profile_result_hash: str
    candidate_observation_id: UUID
    candidate_observation_hash: str
    authority_ref: str
    authority_hash: str
    provider_id: str
    provider_version: str
    source_id: str
    jurisdiction: str
    receipt_key_id: str
    receipt_key_version: str
    preflight_hash: str
    state: str = "READY"
    network_request_count: int = 0
    database_write_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0


def _build_active_authority(*, loaded, checked_at):
    return build_jiangsu_official_registry_authority_v1(
        receipt_key_id=loaded.receipt_key_id,
        receipt_key_version=loaded.receipt_key_version,
        admitted_at=checked_at,
        expires_at=checked_at + timedelta(minutes=15),
    )


def preflight_jiangsu_official_registry_exact_operation_v1(
    *,
    organization_id: UUID | str,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
    registration_identifier_hint: str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuOfficialRegistryPreflightV1:
    """Validate lineage, query, Provider and durable key with zero writes/I/O."""

    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_id,
        profile_attempt_id=profile_attempt_id,
        candidate_observation_id=candidate_observation_id,
    )
    checked_at = _database_now()
    with load_jiangsu_official_registry_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(loaded=loaded, checked_at=checked_at)
        JiangsuOfficialRegistryRequestV1(
            registry_attempt_ref=str(UUID(int=0)),
            provider_binding_ref=authority.authority_ref,
            legal_name=profile.result.legal_name,
            registration_identifier=registration_identifier_hint,
            jurisdiction=profile.result.geographic_region,
            request_nonce=canonical_sha256(
                {
                    "schema_version": "showra.jiangsu-registry-preflight-nonce.v1",
                    "profile_result_hash": profile.profile_result_hash,
                    "candidate_observation_hash": profile.candidate_observation_hash,
                }
            ),
        )
    return JiangsuOfficialRegistryPreflightV1(
        organization_id=profile.organization_id,
        profile_attempt_id=profile.profile_attempt_id,
        candidate_observation_id=profile.candidate_observation_id,
        candidate_observation_hash=profile.candidate_observation_hash,
        profile_result_hash=profile.profile_result_hash,
        authority_ref=authority.authority_ref,
        authority_hash=authority.authority_hash,
        provider_id=authority.provider_id,
        provider_version=authority.provider_version,
        source_id=authority.source_id,
        jurisdiction=authority.jurisdiction,
        receipt_key_id=authority.receipt_key_id,
        receipt_key_version=authority.receipt_key_version,
    )


def run_jiangsu_official_registry_exact_operation_v1(
    *,
    organization_id: UUID | str,
    profile_attempt_id: UUID | str,
    candidate_observation_id: UUID | str,
    registration_identifier_hint: str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuOfficialRegistryExecutionV1:
    """Load secrets first, seal authority, then run the durable exact-op."""

    with load_jiangsu_official_registry_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(
            loaded=loaded,
            checked_at=_database_now(),
        )
        return execute_jiangsu_official_registry_exact_operation_v1(
            organization_id=organization_id,
            profile_attempt_id=profile_attempt_id,
            candidate_observation_id=candidate_observation_id,
            registration_identifier_hint=registration_identifier_hint,
            authority=authority,
            provider=loaded.provider,
        )


def preflight_jiangsu_official_registry_from_identifier_receipt_v1(
    *,
    organization_id: UUID | str,
    identifier_lookup_attempt_id: UUID | str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuOfficialRegistryReceiptPreflightV1:
    """Validate one committed name-only receipt with zero writes/network."""

    identifier = load_committed_jiangsu_registry_identifier_v1(
        organization_id=organization_id,
        identifier_lookup_attempt_id=identifier_lookup_attempt_id,
    )
    checked_at = _database_now()
    with load_jiangsu_official_registry_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(loaded=loaded, checked_at=checked_at)
        JiangsuOfficialRegistryRequestV1(
            registry_attempt_ref=str(UUID(int=0)),
            provider_binding_ref=authority.authority_ref,
            legal_name=identifier.result.legal_name,
            registration_identifier=identifier.result.registration_identifier,
            jurisdiction=identifier.result.jurisdiction,
            request_nonce=canonical_sha256(
                {
                    "schema_version": "showra.jiangsu-registry-receipt-preflight-nonce.v1",
                    "identifier_lookup_attempt_ref": str(identifier.identifier_lookup_attempt_id),
                    "identifier_result_hash": identifier.identifier_result_hash,
                    "authority_hash": authority.authority_hash,
                }
            ),
        )
    preflight_hash = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-registry-receipt-preflight.v1",
            "identifier_lookup_attempt_ref": str(identifier.identifier_lookup_attempt_id),
            "identifier_result_hash": identifier.identifier_result_hash,
            "identifier_document_hash": identifier.identifier_document_hash,
            "related_target_discovery_ref": str(identifier.related_target_discovery_attempt_id),
            "related_target_discovery_result_hash": (
                identifier.related_target_discovery_result_hash
            ),
            "target_candidate_observation_ref": str(identifier.target_candidate_observation_id),
            "target_candidate_observation_hash": (identifier.target_candidate_observation_hash),
            "target_profile_attempt_ref": str(identifier.target_profile_attempt_id),
            "target_profile_result_hash": identifier.target_profile_result_hash,
            "authority_hash": authority.authority_hash,
        }
    )
    return JiangsuOfficialRegistryReceiptPreflightV1(
        organization_id=identifier.organization_id,
        identifier_lookup_attempt_id=identifier.identifier_lookup_attempt_id,
        identifier_result_hash=identifier.identifier_result_hash,
        identifier_document_hash=identifier.identifier_document_hash,
        related_target_discovery_attempt_id=(identifier.related_target_discovery_attempt_id),
        related_target_discovery_result_hash=(identifier.related_target_discovery_result_hash),
        profile_attempt_id=identifier.target_profile_attempt_id,
        profile_result_hash=identifier.target_profile_result_hash,
        candidate_observation_id=identifier.target_candidate_observation_id,
        candidate_observation_hash=identifier.target_candidate_observation_hash,
        authority_ref=authority.authority_ref,
        authority_hash=authority.authority_hash,
        provider_id=authority.provider_id,
        provider_version=authority.provider_version,
        source_id=authority.source_id,
        jurisdiction=authority.jurisdiction,
        receipt_key_id=authority.receipt_key_id,
        receipt_key_version=authority.receipt_key_version,
        preflight_hash=preflight_hash,
    )


def run_jiangsu_official_registry_from_identifier_receipt_v1(
    *,
    organization_id: UUID | str,
    identifier_lookup_attempt_id: UUID | str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuOfficialRegistryExecutionV1:
    """Execute exact-pair verification without accepting a USCC argument."""

    with load_jiangsu_official_registry_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(
            loaded=loaded,
            checked_at=_database_now(),
        )
        return execute_jiangsu_official_registry_from_identifier_receipt_v1(
            organization_id=organization_id,
            identifier_lookup_attempt_id=identifier_lookup_attempt_id,
            authority=authority,
            provider=loaded.provider,
        )


__all__ = [
    "JiangsuOfficialRegistryPreflightV1",
    "JiangsuOfficialRegistryReceiptPreflightV1",
    "preflight_jiangsu_official_registry_from_identifier_receipt_v1",
    "preflight_jiangsu_official_registry_exact_operation_v1",
    "run_jiangsu_official_registry_exact_operation_v1",
    "run_jiangsu_official_registry_from_identifier_receipt_v1",
]
