from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from portfolio.contracts import canonical_sha256

GROWTH_PROGRAM_PARENT_FINGERPRINT_SCHEMA_VERSION = "growth-program-parent-fingerprint.v1"
PROGRAM_CAMPAIGN_REQUEST_FINGERPRINT_SCHEMA_VERSION = "dry-run-growth-program-campaign-request.v1"


def _utc_text(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class GrowthProgramParentFingerprintInput:
    organization_id: str
    team_id: str
    execution_mode: str
    simulation: bool
    scenario_id: str
    scenario_version: int
    scenario_content_hash: str
    correlation_id: str
    growth_program_id: str
    growth_program_version: int
    mandate_id: str
    mandate_version: int
    source_experiment_id: str
    source_experiment_version: int
    source_experiment_request_fingerprint: str
    graduation_decision_id: str
    graduation_decision_version: int
    graduation_policy_input_hash: str
    graduation_policy_output_hash: str
    hypothesis_id: str
    hypothesis_version: int
    hypothesis_content_hash: str
    product_snapshot_id: str
    product_snapshot_content_hash: str
    runtime_binding_id: str
    activation_epoch: int
    binding_generation: int
    validated_playbook_content_hash: str
    revalidation_rules_content_hash: str
    program_budget_cap: Decimal
    daily_delivery_limit: int
    max_active_campaigns: int
    started_at: datetime

    def payload(self) -> dict[str, Any]:
        """Return only immutable lineage/configuration.

        Program status, statistics and last_validated_at are intentionally absent.
        They are mutable admission facts and must be checked by the service instead
        of silently changing the identity of an already committed parent.
        """

        return {
            "schema_version": GROWTH_PROGRAM_PARENT_FINGERPRINT_SCHEMA_VERSION,
            "organization_id": self.organization_id,
            "team_id": self.team_id,
            "execution_mode": self.execution_mode,
            "simulation": self.simulation,
            "scenario_id": self.scenario_id,
            "scenario_version": self.scenario_version,
            "scenario_content_hash": self.scenario_content_hash,
            "correlation_id": self.correlation_id,
            "growth_program_id": self.growth_program_id,
            "growth_program_version": self.growth_program_version,
            "mandate_id": self.mandate_id,
            "mandate_version": self.mandate_version,
            "source_experiment_id": self.source_experiment_id,
            "source_experiment_version": self.source_experiment_version,
            "source_experiment_request_fingerprint": (self.source_experiment_request_fingerprint),
            "graduation_decision_id": self.graduation_decision_id,
            "graduation_decision_version": self.graduation_decision_version,
            "graduation_policy_input_hash": self.graduation_policy_input_hash,
            "graduation_policy_output_hash": self.graduation_policy_output_hash,
            "hypothesis_id": self.hypothesis_id,
            "hypothesis_version": self.hypothesis_version,
            "hypothesis_content_hash": self.hypothesis_content_hash,
            "product_snapshot_id": self.product_snapshot_id,
            "product_snapshot_content_hash": self.product_snapshot_content_hash,
            "runtime_binding_id": self.runtime_binding_id,
            "activation_epoch": self.activation_epoch,
            "binding_generation": self.binding_generation,
            "validated_playbook_content_hash": self.validated_playbook_content_hash,
            "revalidation_rules_content_hash": self.revalidation_rules_content_hash,
            "program_budget_cap": str(self.program_budget_cap),
            "daily_delivery_limit": self.daily_delivery_limit,
            "max_active_campaigns": self.max_active_campaigns,
            "started_at": _utc_text(self.started_at),
        }

    def fingerprint(self) -> str:
        return canonical_sha256(self.payload())


@dataclass(frozen=True, slots=True)
class ProgramCampaignRequestFingerprintInput:
    parent_fingerprint: str
    organization_id: str
    team_id: str
    runtime_binding_id: str
    activation_epoch: int
    binding_generation: int
    scenario_id: str
    scenario_version: int
    scenario_content_hash: str
    mandate_id: str
    mandate_version: int
    growth_program_id: str
    hypothesis_id: str
    product_snapshot_id: str
    program_memory_ref: str
    program_memory_content_hash: str
    program_memory_version: int
    program_memory_expires_at: datetime
    provider_scenario_ref: str
    account_batch_ref: str
    account_batch_hash: str
    operation_key: str
    campaign_version: int
    batch_ordinal: int
    execution_plan: Mapping[str, Any]
    target_count: int
    campaign_budget_cap: Decimal
    decision_at: datetime

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": PROGRAM_CAMPAIGN_REQUEST_FINGERPRINT_SCHEMA_VERSION,
            "parent_fingerprint": self.parent_fingerprint,
            "organization_id": self.organization_id,
            "team_id": self.team_id,
            "runtime_binding_id": self.runtime_binding_id,
            "activation_epoch": self.activation_epoch,
            "binding_generation": self.binding_generation,
            "scenario_id": self.scenario_id,
            "scenario_version": self.scenario_version,
            "scenario_content_hash": self.scenario_content_hash,
            "mandate_id": self.mandate_id,
            "mandate_version": self.mandate_version,
            "growth_program_id": self.growth_program_id,
            "hypothesis_id": self.hypothesis_id,
            "product_snapshot_id": self.product_snapshot_id,
            "program_memory_ref": self.program_memory_ref,
            "program_memory_content_hash": self.program_memory_content_hash,
            "program_memory_version": self.program_memory_version,
            "program_memory_expires_at": _utc_text(self.program_memory_expires_at),
            "provider_scenario_ref": self.provider_scenario_ref,
            "account_batch_ref": self.account_batch_ref,
            "account_batch_hash": self.account_batch_hash,
            "operation_key": self.operation_key,
            "campaign_version": self.campaign_version,
            "batch_ordinal": self.batch_ordinal,
            "execution_plan": dict(self.execution_plan),
            "target_count": self.target_count,
            "campaign_budget_cap": str(self.campaign_budget_cap),
            "decision_at": _utc_text(self.decision_at),
        }

    def fingerprint(self) -> str:
        return canonical_sha256(self.payload())
