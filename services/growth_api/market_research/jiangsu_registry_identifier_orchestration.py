"""Production-facing, ref-only Jiangsu identifier-discovery orchestration."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from market_research.jiangsu_registry_identifier_exact_operation import (
    JiangsuRegistryIdentifierExecutionV1,
    execute_jiangsu_registry_identifier_exact_operation_v1,
)
from market_research.related_target_discovery_exact_operation import (
    load_committed_related_target_discovery_v1,
)
from market_research.services import _database_now
from providers.contracts import canonical_sha256
from providers.jiangsu_registry_identifier_discovery import (
    JiangsuRegistryIdentifierDiscoveryRequestV1,
)
from providers.jiangsu_registry_identifier_discovery_authority import (
    build_jiangsu_registry_identifier_discovery_authority_v1,
)
from providers.jiangsu_registry_identifier_discovery_loader import (
    load_jiangsu_registry_identifier_discovery_v1,
)


@dataclass(frozen=True, slots=True)
class JiangsuRegistryIdentifierPreflightV1:
    organization_id: UUID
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
    return build_jiangsu_registry_identifier_discovery_authority_v1(
        receipt_key_id=loaded.receipt_key_id,
        receipt_key_version=loaded.receipt_key_version,
        admitted_at=checked_at,
        expires_at=checked_at + timedelta(minutes=15),
    )


def preflight_jiangsu_registry_identifier_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuRegistryIdentifierPreflightV1:
    """Rebuild target authority and key metadata with zero writes/network."""

    discovery = load_committed_related_target_discovery_v1(
        organization_id=organization_id,
        related_target_discovery_attempt_id=related_target_discovery_attempt_id,
        target_candidate_observation_id=target_candidate_observation_id,
    )
    checked_at = _database_now()
    with load_jiangsu_registry_identifier_discovery_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(loaded=loaded, checked_at=checked_at)
        request_nonce = canonical_sha256(
            {
                "schema_version": "showra.jiangsu-identifier-preflight-nonce.v1",
                "related_target_discovery_result_hash": discovery.result_hash,
                "target_candidate_observation_hash": (discovery.target_candidate_observation_hash),
                "target_profile_result_hash": discovery.target_profile_result_hash,
                "authority_hash": authority.authority_hash,
            }
        )
        JiangsuRegistryIdentifierDiscoveryRequestV1(
            identifier_lookup_attempt_ref=str(UUID(int=0)),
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
    preflight_hash = canonical_sha256(
        {
            "schema_version": "showra.jiangsu-identifier-preflight.v1",
            "related_target_discovery_ref": str(discovery.related_target_discovery_attempt_id),
            "related_target_discovery_result_hash": discovery.result_hash,
            "target_candidate_observation_ref": str(discovery.target_candidate_observation_id),
            "target_candidate_observation_hash": (discovery.target_candidate_observation_hash),
            "target_profile_attempt_ref": str(discovery.target_profile_attempt_id),
            "target_profile_result_hash": discovery.target_profile_result_hash,
            "authority_hash": authority.authority_hash,
        }
    )
    return JiangsuRegistryIdentifierPreflightV1(
        organization_id=discovery.organization_id,
        related_target_discovery_attempt_id=(discovery.related_target_discovery_attempt_id),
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
        target_candidate_observation_hash=(discovery.target_candidate_observation_hash),
        target_profile_attempt_id=discovery.target_profile_attempt_id,
        target_profile_result_hash=discovery.target_profile_result_hash,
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


def run_jiangsu_registry_identifier_discovery_v1(
    *,
    organization_id: UUID | str,
    related_target_discovery_attempt_id: UUID | str,
    target_candidate_observation_id: UUID | str,
    environment: Mapping[str, str] | None = None,
    transport: Any = None,
    now: Callable[[], datetime] | None = None,
) -> JiangsuRegistryIdentifierExecutionV1:
    """Load the distinct key, seal authority, and execute the name-only read."""

    with load_jiangsu_registry_identifier_discovery_v1(
        environment=environment,
        transport=transport,
        now=now or _database_now,
    ) as loaded:
        authority = _build_active_authority(
            loaded=loaded,
            checked_at=_database_now(),
        )
        return execute_jiangsu_registry_identifier_exact_operation_v1(
            organization_id=organization_id,
            related_target_discovery_attempt_id=related_target_discovery_attempt_id,
            target_candidate_observation_id=target_candidate_observation_id,
            authority=authority,
            provider=loaded.provider,
        )


__all__ = [
    "JiangsuRegistryIdentifierPreflightV1",
    "preflight_jiangsu_registry_identifier_discovery_v1",
    "run_jiangsu_registry_identifier_discovery_v1",
]
