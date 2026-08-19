"""Deterministic application of an Agent Mandate scope proposal.

An Agent never changes a Mandate directly.  It produces a bounded proposal
artifact; this service validates that proposal shape and then delegates to the
deterministic auto-expand service, which either auto-activates a new Mandate
version inside the user-approved meta-boundary or leaves a DRAFT for
ORG_ADMIN activation.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any, Literal

from django.db import transaction
from pydantic import BaseModel, ConfigDict, Field, model_validator

from organizations.models import Organization
from providers.contracts import canonical_sha256
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
)

from .mandate_auto_expand import AUTO_EXPAND_POLICY_SCHEMA_V1
from .models import GrowthMandate, MandateStatus
from .services import MandateAutoExpandResult, propose_mandate_auto_expand

MANDATE_SCOPE_PROPOSAL_SCHEMA_V1 = "showra.growth.mandate-scope-proposal.v1"

_EXPANDABLE_FIELDS = {
    "allowed_regions",
    "blocked_regions",
    "blocked_industries",
    "allowed_account_types",
    "allowed_channels",
    "allowed_product_ids",
    "daily_delivery_limit",
    "max_followups",
    "total_budget",
    "experiment_budget_cap",
    "program_budget_cap",
    "max_active_experiments",
    "max_active_programs",
}


class MandateScopeProposalV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.mandate-scope-proposal.v1"] = (
        MANDATE_SCOPE_PROPOSAL_SCHEMA_V1
    )
    proposal_ref: str = Field(min_length=1, max_length=256)
    mandate_ref: str = Field(min_length=1, max_length=256)
    overrides: dict[str, Any]
    reason_codes: tuple[str, ...] = Field(default=())

    @model_validator(mode="after")
    def overrides_are_supported(self) -> MandateScopeProposalV1:
        unknown = set(self.overrides) - _EXPANDABLE_FIELDS
        if unknown:
            raise ValueError(f"unsupported override fields: {sorted(unknown)}")
        if not self.overrides:
            raise ValueError("overrides must not be empty")
        return self


def apply_mandate_scope_proposal(
    *,
    organization: Organization,
    mandate_id: uuid.UUID | str,
    proposal: MandateScopeProposalV1 | Mapping[str, Any],
    actor=None,
    idempotency_key: str = "",
    request_id: str = "",
) -> MandateAutoExpandResult:
    """Apply a validated Agent scope proposal deterministically."""

    if isinstance(proposal, MandateScopeProposalV1):
        parsed = proposal
    else:
        parsed = MandateScopeProposalV1.model_validate(dict(proposal))

    if parsed.schema_version != MANDATE_SCOPE_PROPOSAL_SCHEMA_V1:
        raise ValueError("unsupported mandate scope proposal schema")

    return propose_mandate_auto_expand(
        organization=organization,
        mandate_id=mandate_id,
        actor=actor,
        overrides=parsed.overrides,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )


MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE = "MANDATE_SCOPE_PROPOSAL"
MANDATE_SCOPE_APPLICATION_TYPE = "MANDATE_SCOPE_PROPOSAL"
MANDATE_SCOPE_TARGET_ENTITY = "GrowthMandate"
MANDATE_SCOPE_APPLICATION_SERVICE_VERSION = "mandate-scope-application-v1"
MANDATE_SCOPE_POLICY_VERSION = "mandate-auto-expand-policy-v1"


@transaction.atomic
def apply_mandate_scope_proposal_artifact(
    *,
    organization_id: uuid.UUID | str,
    artifact_id: uuid.UUID | str,
    mandate_id: uuid.UUID | str,
    actor=None,
    idempotency_key: str = "",
    request_id: str = "",
) -> tuple[MandateAutoExpandResult, ArtifactApplication]:
    """Apply one ACCEPTED Agent Artifact as a Mandate scope proposal.

    This is the deterministic application-service entry point for an existing
    ``MANDATE_SCOPE_PROPOSAL`` Artifact.  It does not run the Agent, call
    Temporal, or create any customer-side effect; it only materializes the
    Mandate version and records the ArtifactApplication receipt.
    """

    artifact = (
        AgentArtifact.objects.select_for_update()
        .select_related("team_run", "work_item")
        .get(pk=artifact_id, organization_id=organization_id)
    )
    if artifact.status != AgentArtifactStatus.ACCEPTED:
        raise ValueError("MANDATE_SCOPE_ARTIFACT_NOT_ACCEPTED")
    if artifact.artifact_type != MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE:
        raise ValueError("MANDATE_SCOPE_ARTIFACT_TYPE_INVALID")
    if not isinstance(artifact.structured_payload, dict):
        raise ValueError("MANDATE_SCOPE_ARTIFACT_PAYLOAD_INVALID")

    proposal = MandateScopeProposalV1.model_validate(artifact.structured_payload)
    if proposal.mandate_ref != f"mandate:{mandate_id}":
        raise ValueError("MANDATE_SCOPE_PROPOSAL_MANDATE_REF_MISMATCH")
    if canonical_sha256(artifact.structured_payload) != artifact.content_hash:
        raise ValueError("MANDATE_SCOPE_ARTIFACT_HASH_MISMATCH")
    if artifact.producer_role != AgentRole.GROWTH_LEAD:
        raise ValueError("MANDATE_SCOPE_PRODUCER_ROLE_INVALID")
    work_item = artifact.work_item
    if work_item.work_type != MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE:
        raise ValueError("MANDATE_SCOPE_WORK_ITEM_TYPE_INVALID")
    required_schema = work_item.required_artifact_schema or {}
    if required_schema.get("schema_version") != MANDATE_SCOPE_PROPOSAL_SCHEMA_V1:
        raise ValueError("MANDATE_SCOPE_WORK_ITEM_SCHEMA_INVALID")

    source = GrowthMandate.objects.select_for_update().get(
        pk=mandate_id,
        organization_id=organization_id,
    )
    if source.status not in {MandateStatus.ACTIVE, MandateStatus.PAUSED}:
        raise ValueError("MANDATE_SCOPE_SOURCE_STATE_INVALID")
    stable_key = idempotency_key or (
        "mandate-scope-artifact:"
        f"{artifact.id}:{source.id}:{source.version}:"
        f"{MANDATE_SCOPE_APPLICATION_SERVICE_VERSION}"
    )

    result = apply_mandate_scope_proposal(
        organization=artifact.organization,
        mandate_id=mandate_id,
        proposal=proposal,
        actor=actor,
        idempotency_key=stable_key,
        request_id=request_id,
    )
    application = _persist_mandate_scope_application(
        artifact=artifact,
        mandate=result.mandate,
    )
    return result, application


def _persist_mandate_scope_application(
    *,
    artifact: AgentArtifact,
    mandate,
) -> ArtifactApplication:
    lookup = {
        "artifact": artifact,
        "application_type": MANDATE_SCOPE_APPLICATION_TYPE,
        "target_entity_type": MANDATE_SCOPE_TARGET_ENTITY,
        "target_entity_id": mandate.id,
        "target_version": mandate.version,
    }
    existing = ArtifactApplication.objects.filter(**lookup).first()
    if existing is not None:
        if (
            existing.organization_id != mandate.organization_id
            or existing.execution_mode != mandate.execution_mode
            or existing.application_service_version != MANDATE_SCOPE_APPLICATION_SERVICE_VERSION
            or existing.policy_version != MANDATE_SCOPE_POLICY_VERSION
        ):
            raise ValueError("MANDATE_SCOPE_ARTIFACT_APPLICATION_CONFLICT")
        return existing
    application = ArtifactApplication(
        organization=mandate.organization,
        execution_mode=mandate.execution_mode,
        correlation_id=mandate.correlation_id,
        simulation=False,
        scenario_id=None,
        application_service_version=MANDATE_SCOPE_APPLICATION_SERVICE_VERSION,
        policy_version=MANDATE_SCOPE_POLICY_VERSION,
        **lookup,
    )
    application.full_clean()
    application.save()
    return application


__all__ = [
    "AUTO_EXPAND_POLICY_SCHEMA_V1",
    "MANDATE_SCOPE_APPLICATION_SERVICE_VERSION",
    "MANDATE_SCOPE_APPLICATION_TYPE",
    "MANDATE_SCOPE_PROPOSAL_ARTIFACT_TYPE",
    "MANDATE_SCOPE_PROPOSAL_SCHEMA_V1",
    "MANDATE_SCOPE_POLICY_VERSION",
    "MANDATE_SCOPE_TARGET_ENTITY",
    "MandateScopeProposalV1",
    "apply_mandate_scope_proposal",
    "apply_mandate_scope_proposal_artifact",
]
