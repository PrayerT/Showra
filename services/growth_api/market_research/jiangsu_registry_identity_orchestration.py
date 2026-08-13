"""Receipt-only orchestration for the Jiangsu canonical identity application.

Operators provide only durable ledger references.  All facts and expected
hashes are reloaded from committed exact-operation receipts; legal names,
registration identifiers, source text, and URLs are never accepted as input.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NoReturn
from uuid import UUID

from django.db import transaction

from market_research.cninfo_issuer_profile_exact_operation import (
    load_committed_cninfo_issuer_profile_evidence_v1,
)
from market_research.jiangsu_official_registry_exact_operation import (
    load_committed_jiangsu_official_registry_evidence_v1,
)
from market_research.jiangsu_registry_identity_application import (
    AppliedJiangsuRegistryIdentityEvidenceV1,
    JiangsuRegistryIdentityApplicationConflict,
    apply_jiangsu_registry_identity_evidence_v1,
)
from market_research.models import (
    JiangsuOfficialRegistryAttempt,
    LegalEntityIdentityEvidenceBundle,
)
from providers.contracts import canonical_sha256

IDENTITY_APPLICATION_PLAN_SCHEMA_V1 = "showra.jiangsu-registry-identity-application-plan.v1"


@dataclass(frozen=True, slots=True)
class JiangsuRegistryIdentityApplicationPlanV1:
    organization_id: UUID
    registry_attempt_id: UUID
    registry_result_hash: str
    registry_document_hash: str
    registry_authority_hash: str
    profile_attempt_id: UUID
    profile_result_hash: str
    profile_allowlist_hash: str
    candidate_observation_id: UUID
    candidate_observation_hash: str
    application_plan_hash: str
    schema_version: Literal["showra.jiangsu-registry-identity-application-plan.v1"] = (
        IDENTITY_APPLICATION_PLAN_SCHEMA_V1
    )
    receipt_lineage_kind: Literal["JIANGSU_OFFICIAL_REGISTRY"] = "JIANGSU_OFFICIAL_REGISTRY"
    provider_call_count: int = 0
    network_call_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0

    def hash_document(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "organization_ref": str(self.organization_id),
            "registry_attempt_ref": str(self.registry_attempt_id),
            "registry_result_hash": self.registry_result_hash,
            "registry_document_hash": self.registry_document_hash,
            "registry_authority_hash": self.registry_authority_hash,
            "profile_attempt_ref": str(self.profile_attempt_id),
            "profile_result_hash": self.profile_result_hash,
            "profile_allowlist_hash": self.profile_allowlist_hash,
            "candidate_observation_ref": str(self.candidate_observation_id),
            "candidate_observation_hash": self.candidate_observation_hash,
            "receipt_lineage_kind": self.receipt_lineage_kind,
            "provider_call_count": self.provider_call_count,
            "network_call_count": self.network_call_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "external_write_count": self.external_write_count,
        }

    def as_document(self) -> dict[str, object]:
        return {**self.hash_document(), "application_plan_hash": self.application_plan_hash}


@dataclass(frozen=True, slots=True)
class JiangsuRegistryIdentityApplicationExecutionV1:
    state: Literal["APPLIED", "REPLAYED"]
    plan: JiangsuRegistryIdentityApplicationPlanV1
    applied: AppliedJiangsuRegistryIdentityEvidenceV1
    canonical_application_created: bool
    provider_call_count: int = 0
    network_call_count: int = 0
    customer_side_effect_count: int = 0
    external_write_count: int = 0

    def as_document(self) -> dict[str, object]:
        return {
            "schema_version": "showra.jiangsu-registry-identity-application-execution.v1",
            "state": self.state,
            "application_plan_hash": self.plan.application_plan_hash,
            "registry_attempt_ref": str(self.applied.registry_attempt_id),
            "registry_result_hash": self.applied.registry_result_hash,
            "registry_snapshot_ref": str(self.applied.registry_snapshot_id),
            "registry_snapshot_hash": self.applied.registry_snapshot_hash,
            "legal_entity_ref": str(self.applied.legal_entity_id),
            "legal_entity_hash": self.applied.legal_entity_hash,
            "identity_bundle_ref": str(self.applied.identity_bundle_id),
            "identity_bundle_hash": self.applied.identity_bundle_hash,
            "receipt_lineage_kind": self.applied.receipt_lineage_kind,
            "canonical_application_created": self.canonical_application_created,
            "provider_call_count": self.provider_call_count,
            "network_call_count": self.network_call_count,
            "customer_side_effect_count": self.customer_side_effect_count,
            "external_write_count": self.external_write_count,
        }


def _fail(code: str) -> NoReturn:
    raise JiangsuRegistryIdentityApplicationConflict(code)


def _uuid(value: UUID | str, *, code: str) -> UUID:
    try:
        return value if isinstance(value, UUID) else UUID(str(value))
    except (AttributeError, TypeError, ValueError):
        _fail(code)


@transaction.atomic
def build_jiangsu_registry_identity_application_plan_v1(
    *,
    organization_id: UUID | str,
    registry_attempt_id: UUID | str,
) -> JiangsuRegistryIdentityApplicationPlanV1:
    """Build one read-only, hash-closed plan from committed receipts."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTITY_ORCHESTRATION_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        registry_attempt_id,
        code="JIANGSU_IDENTITY_ORCHESTRATION_ATTEMPT_INVALID",
    )
    registry = load_committed_jiangsu_official_registry_evidence_v1(
        organization_id=organization_uuid,
        registry_attempt_id=attempt_uuid,
    )
    profile = load_committed_cninfo_issuer_profile_evidence_v1(
        organization_id=organization_uuid,
        profile_attempt_id=registry.profile_attempt_id,
        candidate_observation_id=registry.candidate_observation_id,
    )
    if (
        profile.profile_result_hash != registry.profile_result_hash
        or profile.candidate_observation_hash != registry.candidate_observation_hash
    ):
        _fail("JIANGSU_IDENTITY_ORCHESTRATION_RECEIPT_MISMATCH")
    values = {
        "organization_id": organization_uuid,
        "registry_attempt_id": registry.registry_attempt_id,
        "registry_result_hash": registry.registry_result_hash,
        "registry_document_hash": registry.registry_document_hash,
        "registry_authority_hash": registry.authority_hash,
        "profile_attempt_id": registry.profile_attempt_id,
        "profile_result_hash": registry.profile_result_hash,
        "profile_allowlist_hash": profile.result.allowlisted_profile_hash,
        "candidate_observation_id": registry.candidate_observation_id,
        "candidate_observation_hash": registry.candidate_observation_hash,
    }
    provisional = JiangsuRegistryIdentityApplicationPlanV1(
        **values,
        application_plan_hash="",
    )
    return JiangsuRegistryIdentityApplicationPlanV1(
        **values,
        application_plan_hash=canonical_sha256(provisional.hash_document()),
    )


def _assert_applied_matches_plan(
    *,
    plan: JiangsuRegistryIdentityApplicationPlanV1,
    applied: AppliedJiangsuRegistryIdentityEvidenceV1,
) -> None:
    if (
        canonical_sha256(plan.hash_document()) != plan.application_plan_hash
        or applied.organization_id != plan.organization_id
        or applied.registry_attempt_id != plan.registry_attempt_id
        or applied.registry_result_hash != plan.registry_result_hash
        or applied.registry_document_hash != plan.registry_document_hash
        or applied.registry_authority_hash != plan.registry_authority_hash
        or applied.profile_attempt_id != plan.profile_attempt_id
        or applied.profile_result_hash != plan.profile_result_hash
        or applied.issuer_profile_allowlist_hash != plan.profile_allowlist_hash
        or applied.candidate_observation_id != plan.candidate_observation_id
        or applied.candidate_observation_hash != plan.candidate_observation_hash
        or applied.receipt_lineage_kind != plan.receipt_lineage_kind
    ):
        _fail("JIANGSU_IDENTITY_ORCHESTRATION_APPLICATION_MISMATCH")


@transaction.atomic
def apply_jiangsu_registry_identity_from_receipt_v1(
    *,
    organization_id: UUID | str,
    registry_attempt_id: UUID | str,
) -> JiangsuRegistryIdentityApplicationExecutionV1:
    """Apply one committed receipt without accepting caller-supplied facts."""

    organization_uuid = _uuid(
        organization_id,
        code="JIANGSU_IDENTITY_ORCHESTRATION_ORGANIZATION_INVALID",
    )
    attempt_uuid = _uuid(
        registry_attempt_id,
        code="JIANGSU_IDENTITY_ORCHESTRATION_ATTEMPT_INVALID",
    )
    try:
        JiangsuOfficialRegistryAttempt.objects.select_for_update(of=("self",)).get(
            id=attempt_uuid,
            organization_id=organization_uuid,
        )
    except JiangsuOfficialRegistryAttempt.DoesNotExist:
        _fail("JIANGSU_IDENTITY_ORCHESTRATION_ATTEMPT_NOT_FOUND")
    created = not LegalEntityIdentityEvidenceBundle.objects.filter(
        organization_id=organization_uuid,
        registry_attempt_id=attempt_uuid,
    ).exists()
    plan = build_jiangsu_registry_identity_application_plan_v1(
        organization_id=organization_uuid,
        registry_attempt_id=attempt_uuid,
    )
    applied = apply_jiangsu_registry_identity_evidence_v1(
        organization_id=plan.organization_id,
        registry_attempt_id=plan.registry_attempt_id,
        expected_registry_result_hash=plan.registry_result_hash,
        expected_registry_document_hash=plan.registry_document_hash,
        expected_registry_authority_hash=plan.registry_authority_hash,
        expected_profile_attempt_id=plan.profile_attempt_id,
        expected_profile_result_hash=plan.profile_result_hash,
        expected_profile_allowlist_hash=plan.profile_allowlist_hash,
        expected_candidate_observation_id=plan.candidate_observation_id,
        expected_candidate_observation_hash=plan.candidate_observation_hash,
    )
    _assert_applied_matches_plan(plan=plan, applied=applied)
    return JiangsuRegistryIdentityApplicationExecutionV1(
        state="APPLIED" if created else "REPLAYED",
        plan=plan,
        applied=applied,
        canonical_application_created=created,
    )


__all__ = [
    "JiangsuRegistryIdentityApplicationExecutionV1",
    "JiangsuRegistryIdentityApplicationPlanV1",
    "apply_jiangsu_registry_identity_from_receipt_v1",
    "build_jiangsu_registry_identity_application_plan_v1",
]
