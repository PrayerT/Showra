"""Django/PostgreSQL port for the Slice 2 OFFLINE_REPLAY TeamRun.

Temporal owns retries and orchestration.  This adapter owns the PostgreSQL
linearization points for admitting one already-scanned portfolio run and for
persisting the four immutable, ref-only Agent outputs.  It deliberately has no
Catalog client, Provider registry, hypothesis application, or budget writer.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone
from temporalio.client import Client
from temporalio.worker import Worker

from organizations.models import (
    Organization,
    OrganizationStatus,
    OrganizationType,
)
from portfolio.models import (
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    EpistemicClassification,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import (
    CompanyGrowthTeam,
    ExecutionMode,
    GrowthMandate,
    MandateStatus,
    TeamStatus,
)
from teams.roster import (
    COMPANY_GROWTH_ROSTER_VERSION_V1,
    PORTFOLIO_ROLE_BUNDLE_VERSION_V1,
)

from .portfolio_contracts import (
    PortfolioAgentRole,
    PortfolioArtifactRefV1,
    PortfolioArtifactType,
    PortfolioArtifactWriteV1,
    PortfolioCandidateRefV1,
    PortfolioRunAdmissionV1,
    PortfolioRunInputV1,
    PortfolioRunLimitsV1,
    PortfolioWorkItemRefsV1,
    canonical_payload_hash,
)
from .portfolio_names import (
    GROWTH_LEAD_OUTPUT_SCHEMA_V1,
    MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
    PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1,
    PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
    RISK_REVIEW_OUTPUT_SCHEMA_V1,
)

PORTFOLIO_RUNTIME_POLICY_VERSION_V1 = "portfolio-runtime-admission.v1"
PORTFOLIO_RUNTIME_ACCEPT_REASON_V1 = "PORTFOLIO_RUN_ADMITTED"


class PortfolioRuntimePersistenceConflict(RuntimeError):
    """A ref/hash or active-runtime fence no longer matches PostgreSQL."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class _RoleContract:
    artifact_type: PortfolioArtifactType
    schema_version: str
    epistemic_classification: str
    source_roles: tuple[PortfolioAgentRole, ...]


_ROLE_CONTRACTS = {
    PortfolioAgentRole.PORTFOLIO_STRATEGIST: _RoleContract(
        artifact_type=PortfolioArtifactType.HYPOTHESIS_PROPOSAL,
        schema_version=PORTFOLIO_STRATEGIST_OUTPUT_SCHEMA_V1,
        epistemic_classification=EpistemicClassification.HYPOTHESIS,
        source_roles=(),
    ),
    PortfolioAgentRole.MARKET_RESEARCHER: _RoleContract(
        artifact_type=PortfolioArtifactType.MARKET_RESEARCH,
        schema_version=MARKET_RESEARCH_OUTPUT_SCHEMA_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_roles=(PortfolioAgentRole.PORTFOLIO_STRATEGIST,),
    ),
    PortfolioAgentRole.RISK_REVIEWER: _RoleContract(
        artifact_type=PortfolioArtifactType.RISK_REVIEW,
        schema_version=RISK_REVIEW_OUTPUT_SCHEMA_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_roles=(
            PortfolioAgentRole.PORTFOLIO_STRATEGIST,
            PortfolioAgentRole.MARKET_RESEARCHER,
        ),
    ),
    PortfolioAgentRole.GROWTH_LEAD: _RoleContract(
        artifact_type=PortfolioArtifactType.NEXT_ACTION_PROPOSAL,
        schema_version=GROWTH_LEAD_OUTPUT_SCHEMA_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
        source_roles=(
            PortfolioAgentRole.PORTFOLIO_STRATEGIST,
            PortfolioAgentRole.MARKET_RESEARCHER,
            PortfolioAgentRole.RISK_REVIEWER,
        ),
    ),
}


def _reject(reason_code: str, message: str) -> None:
    raise PortfolioRuntimePersistenceConflict(reason_code, message)


def _uuid(value: Any, *, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise PortfolioRuntimePersistenceConflict(
            "PORTFOLIO_REF_INVALID",
            f"{field} is not a UUID",
        ) from exc


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _reject("PORTFOLIO_REF_INVALID", f"{field} must use the {marker} ref namespace")
    return _uuid(value[len(marker) :], field=field)


def _raw_hash(value: str, *, field: str) -> str:
    raw = value.removeprefix("sha256:")
    if len(raw) != 64 or any(character not in "0123456789abcdef" for character in raw):
        _reject("PORTFOLIO_HASH_INVALID", f"{field} is not a canonical SHA-256 value")
    return raw


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    raise TypeError(f"unsupported canonical JSON value: {type(value)!r}")


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
        default=_json_default,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def team_work_item_ref(work_item_id: uuid.UUID) -> str:
    return f"team-work-item:{work_item_id}"


def agent_artifact_ref(artifact_id: uuid.UUID) -> str:
    return f"agent-artifact:{artifact_id}"


def portfolio_snapshot_ref(snapshot_id: uuid.UUID) -> str:
    return f"portfolio-snapshot:{snapshot_id}"


def product_snapshot_ref(snapshot_id: uuid.UUID) -> str:
    return f"growth-product-snapshot:{snapshot_id}"


def promotion_assessment_ref(assessment_id: uuid.UUID) -> str:
    return f"product-promotion-assessment:{assessment_id}"


def mandate_ref(mandate: GrowthMandate) -> str:
    return f"growth-mandate:{mandate.id}:v{mandate.version}"


def assessment_set_ref(snapshot_id: uuid.UUID) -> str:
    return f"product-promotion-assessment-set:{snapshot_id}"


def eligible_candidate_set_ref(snapshot_id: uuid.UUID) -> str:
    return f"eligible-product-candidate-set:{snapshot_id}"


def mandate_content_hash(mandate: GrowthMandate) -> str:
    """Hash the complete pinned Mandate boundary used by portfolio admission."""

    return _canonical_hash(
        {
            "id": str(mandate.id),
            "organization_id": str(mandate.organization_id),
            "team_id": str(mandate.company_growth_team_id),
            "execution_mode": mandate.execution_mode,
            "version": mandate.version,
            "portfolio_scope": mandate.portfolio_scope,
            "allowed_product_ids": mandate.allowed_product_ids,
            "excluded_product_ids": mandate.excluded_product_ids,
            "allowed_regions": mandate.allowed_regions,
            "blocked_regions": mandate.blocked_regions,
            "blocked_industries": mandate.blocked_industries,
            "allowed_account_types": mandate.allowed_account_types,
            "allowed_channels": mandate.allowed_channels,
            "daily_delivery_limit": mandate.daily_delivery_limit,
            "total_budget": str(mandate.total_budget),
            "budget_period": mandate.budget_period,
            "max_followups": mandate.max_followups,
            "allowed_claim_policy": mandate.allowed_claim_policy,
            "handoff_rules": mandate.handoff_rules,
            "allow_auto_create_experiment": mandate.allow_auto_create_experiment,
            "allow_auto_promote": mandate.allow_auto_promote,
            "max_active_experiments": mandate.max_active_experiments,
            "max_active_programs": mandate.max_active_programs,
            "experiment_budget_cap": str(mandate.experiment_budget_cap),
            "program_budget_cap": str(mandate.program_budget_cap),
            "effective_from": mandate.effective_from.isoformat(),
            "expires_at": mandate.expires_at.isoformat() if mandate.expires_at else None,
            "status": mandate.status,
        }
    )


def _assessment_set_document(
    assessments: list[ProductPromotionAssessment],
) -> list[dict[str, Any]]:
    return [
        {
            "assessment_ref": promotion_assessment_ref(assessment.id),
            "assessment_content_hash": _raw_hash(
                assessment.content_hash,
                field="assessment.content_hash",
            ),
            "catalog_product_id": str(assessment.catalog_product_id),
            "catalog_snapshot_id": str(assessment.catalog_snapshot_id),
            "catalog_snapshot_version": assessment.catalog_snapshot_version,
            "product_snapshot_ref": (
                product_snapshot_ref(assessment.product_snapshot_id)
                if assessment.product_snapshot_id
                else None
            ),
            "status": assessment.status,
        }
        for assessment in assessments
    ]


def assessment_set_content_hash(assessments: list[ProductPromotionAssessment]) -> str:
    return _canonical_hash(_assessment_set_document(assessments))


def ready_candidate_contracts(
    assessments: list[ProductPromotionAssessment],
) -> tuple[PortfolioCandidateRefV1, ...]:
    ready = [
        assessment
        for assessment in assessments
        if assessment.status == ProductPromotionStatus.READY
    ]
    candidates: list[PortfolioCandidateRefV1] = []
    for assessment in ready:
        if assessment.product_snapshot_id is None:
            _reject(
                "READY_PRODUCT_SNAPSHOT_MISSING",
                "a READY assessment has no ProductSnapshot",
            )
        candidates.append(
            PortfolioCandidateRefV1(
                catalog_product_ref=f"catalog-product:{assessment.catalog_product_id}",
                product_snapshot_ref=product_snapshot_ref(assessment.product_snapshot_id),
                product_snapshot_hash=_raw_hash(
                    assessment.product_snapshot.content_hash,
                    field="product_snapshot.content_hash",
                ),
                promotion_assessment_ref=promotion_assessment_ref(assessment.id),
                promotion_assessment_hash=_raw_hash(
                    assessment.content_hash,
                    field="assessment.content_hash",
                ),
            )
        )
    return tuple(candidates)


def eligible_candidate_set_content_hash(
    candidates: tuple[PortfolioCandidateRefV1, ...],
) -> str:
    return _canonical_hash([candidate.model_dump(mode="json") for candidate in candidates])


def market_brief_ref(*, scenario: SimulationScenario) -> str:
    return f"market-brief:{scenario.id}:v{scenario.version}"


def evidence_bundle_ref(*, snapshot: PortfolioSnapshot) -> str:
    return f"evidence-bundle:{snapshot.id}:ready-v1"


def policy_bundle_ref(*, mandate: GrowthMandate) -> str:
    return f"policy-bundle:{mandate.id}:v{mandate.version}:portfolio-v1"


def _ready_lineage_document(
    assessments: list[ProductPromotionAssessment],
) -> list[dict[str, Any]]:
    return [
        {
            "catalog_product_ref": f"catalog-product:{assessment.catalog_product_id}",
            "product_snapshot_ref": product_snapshot_ref(assessment.product_snapshot_id),
            "product_snapshot_hash": _raw_hash(
                assessment.product_snapshot.content_hash,
                field="product_snapshot.content_hash",
            ),
            "promotion_assessment_ref": promotion_assessment_ref(assessment.id),
            "promotion_assessment_hash": _raw_hash(
                assessment.content_hash,
                field="assessment.content_hash",
            ),
        }
        for assessment in assessments
        if assessment.status == ProductPromotionStatus.READY
        and assessment.product_snapshot_id is not None
    ]


def market_brief_content_hash(
    *,
    scenario: SimulationScenario,
    mandate: GrowthMandate,
    snapshot: PortfolioSnapshot,
    assessments: list[ProductPromotionAssessment],
) -> str:
    """Hash the bounded market scope visible to the four offline Agents."""

    return _canonical_hash(
        {
            "schema_version": "showra.growth.market-brief.v1",
            "scenario": {
                "id": str(scenario.id),
                "version": scenario.version,
                "content_hash": _raw_hash(
                    scenario.content_hash,
                    field="scenario.content_hash",
                ),
            },
            "mandate": {
                "ref": mandate_ref(mandate),
                "content_hash": mandate_content_hash(mandate),
                "allowed_regions": mandate.allowed_regions,
                "blocked_regions": mandate.blocked_regions,
                "blocked_industries": mandate.blocked_industries,
                "allowed_account_types": mandate.allowed_account_types,
                "allowed_channels": mandate.allowed_channels,
            },
            "portfolio_snapshot": {
                "ref": portfolio_snapshot_ref(snapshot.id),
                "content_hash": _raw_hash(
                    snapshot.content_hash,
                    field="portfolio_snapshot.content_hash",
                ),
            },
            "ready_products": _ready_lineage_document(assessments),
        }
    )


def evidence_bundle_content_hash(
    *,
    scenario: SimulationScenario,
    mandate: GrowthMandate,
    snapshot: PortfolioSnapshot,
    assessments: list[ProductPromotionAssessment],
) -> str:
    """Hash READY ProductSnapshot evidence refs without copying source documents."""

    evidence_products = []
    for assessment in assessments:
        if (
            assessment.status != ProductPromotionStatus.READY
            or assessment.product_snapshot_id is None
        ):
            continue
        evidence_products.append(
            {
                "lineage": {
                    "catalog_product_ref": f"catalog-product:{assessment.catalog_product_id}",
                    "product_snapshot_ref": product_snapshot_ref(assessment.product_snapshot_id),
                    "product_snapshot_hash": _raw_hash(
                        assessment.product_snapshot.content_hash,
                        field="product_snapshot.content_hash",
                    ),
                    "promotion_assessment_ref": promotion_assessment_ref(assessment.id),
                    "promotion_assessment_hash": _raw_hash(
                        assessment.content_hash,
                        field="assessment.content_hash",
                    ),
                },
                "evidence_refs": assessment.product_snapshot.evidence_refs,
            }
        )
    return _canonical_hash(
        {
            "schema_version": "showra.growth.ready-evidence-bundle.v1",
            "scenario_ref": f"simulation-scenario:{scenario.id}:v{scenario.version}",
            "scenario_content_hash": _raw_hash(
                scenario.content_hash,
                field="scenario.content_hash",
            ),
            "mandate_ref": mandate_ref(mandate),
            "mandate_content_hash": mandate_content_hash(mandate),
            "portfolio_snapshot_ref": portfolio_snapshot_ref(snapshot.id),
            "portfolio_snapshot_hash": _raw_hash(
                snapshot.content_hash,
                field="portfolio_snapshot.content_hash",
            ),
            "products": evidence_products,
        }
    )


def policy_bundle_content_hash(
    *,
    scenario: SimulationScenario,
    mandate: GrowthMandate,
    snapshot: PortfolioSnapshot,
    assessments: list[ProductPromotionAssessment],
) -> str:
    """Hash the deterministic no-provider policy supplied to RiskReviewer."""

    return _canonical_hash(
        {
            "schema_version": "showra.growth.portfolio-policy-bundle.v1",
            "scenario_ref": f"simulation-scenario:{scenario.id}:v{scenario.version}",
            "scenario_content_hash": _raw_hash(
                scenario.content_hash,
                field="scenario.content_hash",
            ),
            "mandate_ref": mandate_ref(mandate),
            "mandate_content_hash": mandate_content_hash(mandate),
            "portfolio_snapshot_ref": portfolio_snapshot_ref(snapshot.id),
            "portfolio_snapshot_hash": _raw_hash(
                snapshot.content_hash,
                field="portfolio_snapshot.content_hash",
            ),
            "allowed_claim_policy": mandate.allowed_claim_policy,
            "blocked_regions": mandate.blocked_regions,
            "blocked_industries": mandate.blocked_industries,
            "allowed_channels": mandate.allowed_channels,
            "rule_bundle_versions": sorted(
                {assessment.rule_bundle_version for assessment in assessments}
            ),
            "ready_products": _ready_lineage_document(assessments),
            "provider_names": [],
            "external_side_effect_count": 0,
            "hypothesis_application_enabled": False,
            "budget_mutation_enabled": False,
        }
    )


def _ordered_assessments(snapshot: PortfolioSnapshot) -> list[ProductPromotionAssessment]:
    return list(
        ProductPromotionAssessment.objects.select_related("product_snapshot")
        .filter(portfolio_snapshot=snapshot)
        .order_by("catalog_product_id")
    )


def _assert_active_runtime(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    team_run: TeamRun,
    scenario: SimulationScenario,
) -> None:
    now = timezone.now()
    if organization.status != OrganizationStatus.ACTIVE:
        _reject("ORGANIZATION_INACTIVE", "organization is not active")
    if organization.type != OrganizationType.SUPPLIER:
        _reject("ORGANIZATION_NOT_SUPPLIER", "portfolio runtime requires a supplier")
    if (
        team.organization_id != organization.id
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
    ):
        _reject("TEAM_RUNTIME_INACTIVE", "team does not point to the active runtime binding")
    if (
        mandate.organization_id != organization.id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != ExecutionMode.DRY_RUN
        or mandate.status != MandateStatus.ACTIVE
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _reject("MANDATE_NOT_ACTIVE", "pinned DRY_RUN mandate is not effective and ACTIVE")
    if (
        binding.organization_id != organization.id
        or binding.team_id != team.id
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id != scenario.id
        or binding.scenario_version != scenario.version
        or binding.scenario_content_hash != scenario.content_hash
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state
        not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
    ):
        _reject("RUNTIME_BINDING_FENCE_MISMATCH", "binding is paused, stopped, or out of scope")
    if (
        scenario.organization_id != organization.id
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or scenario.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.expected_product_count != 50
    ):
        _reject("SCENARIO_NOT_ACTIVE", "scenario is not the active 50-product OFFLINE_REPLAY")
    if (
        team_run.organization_id != organization.id
        or team_run.team_id != team.id
        or team_run.runtime_binding_id != binding.id
        or team_run.mandate_id != mandate.id
        or team_run.mandate_version != mandate.version
        or team_run.execution_mode != ExecutionMode.DRY_RUN
        or not team_run.simulation
        or team_run.scenario_id != scenario.id
        or team_run.correlation_id != binding.correlation_id
    ):
        _reject("TEAM_RUN_SCOPE_MISMATCH", "TeamRun crossed its pinned runtime scope")
    if team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        _reject("TEAM_RUN_TERMINAL", "terminal TeamRun cannot accept portfolio work")
    if team_run.deadline_at <= now:
        _reject("TEAM_RUN_DEADLINE_EXPIRED", "TeamRun deadline has expired")


def _required_schema_value(work_item: TeamWorkItem) -> str | None:
    value = work_item.required_artifact_schema
    if not isinstance(value, dict):
        return None
    schema_version = value.get("schema_version")
    return schema_version if isinstance(schema_version, str) else None


def _locked_work_items(
    *,
    team_run: TeamRun,
    run_input: PortfolioRunInputV1,
    portfolio_snapshot: PortfolioSnapshot,
) -> dict[PortfolioAgentRole, TeamWorkItem]:
    refs = {
        PortfolioAgentRole.PORTFOLIO_STRATEGIST: run_input.work_items.portfolio_strategist,
        PortfolioAgentRole.MARKET_RESEARCHER: run_input.work_items.market_researcher,
        PortfolioAgentRole.RISK_REVIEWER: run_input.work_items.risk_reviewer,
        PortfolioAgentRole.GROWTH_LEAD: run_input.work_items.growth_lead,
    }
    ids = {
        role: _uuid_ref(value, prefix="team-work-item", field=f"work_items.{role.value}")
        for role, value in refs.items()
    }
    items = list(
        TeamWorkItem.objects.select_for_update().filter(team_run=team_run).order_by("assigned_role")
    )
    if len(items) != 4 or {item.id for item in items} != set(ids.values()):
        _reject(
            "WORK_ITEM_SET_MISMATCH",
            "TeamRun must contain exactly the four explicitly referenced work items",
        )
    by_id = {item.id: item for item in items}
    result: dict[PortfolioAgentRole, TeamWorkItem] = {}
    for role, item_id in ids.items():
        item = by_id[item_id]
        contract = _ROLE_CONTRACTS[role]
        if (
            item.organization_id != team_run.organization_id
            or item.execution_mode != team_run.execution_mode
            or item.simulation != team_run.simulation
            or item.scenario_id != team_run.scenario_id
            or item.correlation_id != team_run.correlation_id
            or item.assigned_role != role.value
            or item.subject_type != "PORTFOLIO_SNAPSHOT"
            or item.subject_id != portfolio_snapshot.id
            or _required_schema_value(item) != contract.schema_version
            or item.prompt_version != run_input.prompt_bundle_version
            or item.toolset_version != run_input.toolset_version
            or item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
                TeamWorkItemStatus.SUCCEEDED,
            }
            or item.deadline_at <= timezone.now()
        ):
            _reject("WORK_ITEM_SCOPE_MISMATCH", f"{role.value} work item failed its scope fence")
        result[role] = item
    return result


def _assert_run_input(
    *,
    run_input: PortfolioRunInputV1,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    team_run: TeamRun,
    scenario: SimulationScenario,
    snapshot: PortfolioSnapshot,
    assessments: list[ProductPromotionAssessment],
    candidates: tuple[PortfolioCandidateRefV1, ...],
) -> None:
    if (
        run_input.organization_id != str(organization.id)
        or run_input.team_id != str(team.id)
        or run_input.runtime_binding_id != str(binding.id)
        or run_input.team_run_id != str(team_run.id)
        or run_input.activation_epoch != binding.activation_epoch
        or run_input.binding_generation != binding.generation
        or run_input.execution_mode != ExecutionMode.DRY_RUN
        or run_input.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or run_input.scenario_id != str(scenario.id)
        or run_input.scenario_version != scenario.version
        or run_input.scenario_content_hash
        != _raw_hash(scenario.content_hash, field="scenario.content_hash")
        or run_input.mandate_ref != mandate_ref(mandate)
        or run_input.mandate_version != mandate.version
        or run_input.mandate_content_hash != mandate_content_hash(mandate)
        or run_input.portfolio_snapshot_ref != portfolio_snapshot_ref(snapshot.id)
        or run_input.portfolio_snapshot_hash
        != _raw_hash(snapshot.content_hash, field="portfolio_snapshot.content_hash")
        or run_input.assessment_set_ref != assessment_set_ref(snapshot.id)
        or run_input.assessment_set_hash != assessment_set_content_hash(assessments)
        or run_input.assessed_product_count != 50
        or run_input.eligible_candidate_set_ref != eligible_candidate_set_ref(snapshot.id)
        or run_input.eligible_candidate_set_hash != eligible_candidate_set_content_hash(candidates)
        or run_input.eligible_candidates != candidates
        or run_input.market_brief_ref != market_brief_ref(scenario=scenario)
        or run_input.market_brief_hash
        != market_brief_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        )
        or run_input.evidence_bundle_ref != evidence_bundle_ref(snapshot=snapshot)
        or run_input.evidence_bundle_hash
        != evidence_bundle_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        )
        or run_input.policy_bundle_ref != policy_bundle_ref(mandate=mandate)
        or run_input.policy_bundle_hash
        != policy_bundle_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        )
        # The CompanyGrowthTeam owns the complete eight-role company roster,
        # while this persisted Workflow contract pins only its four-role
        # portfolio bundle.  Conflating the two would invalidate every
        # historical Slice 2 payload when the Journey roles are activated.
        or run_input.agent_roster_version != PORTFOLIO_ROLE_BUNDLE_VERSION_V1
        or team_run.limits != run_input.limits.model_dump(mode="json")
    ):
        _reject("PORTFOLIO_RUN_INPUT_MISMATCH", "run refs, hashes, or version fences drifted")

    item_ids = set(snapshot.items.values_list("catalog_product_id", flat=True))
    assessment_product_ids = {assessment.catalog_product_id for assessment in assessments}
    ready_count = sum(
        assessment.status == ProductPromotionStatus.READY for assessment in assessments
    )
    if (
        snapshot.organization_id != organization.id
        or snapshot.team_run_id != team_run.id
        or snapshot.execution_mode != ExecutionMode.DRY_RUN
        or not snapshot.simulation
        or snapshot.scenario_id != scenario.id
        or snapshot.correlation_id != team_run.correlation_id
        or snapshot.indexed_product_count != 50
        or snapshot.items.count() != 50
        or len(item_ids) != 50
        or len(assessments) != 50
        or len(assessment_product_ids) != 50
        or assessment_product_ids != item_ids
        or ready_count != 6
        or len(candidates) != 6
    ):
        _reject(
            "PORTFOLIO_ASSESSMENT_SET_INVALID",
            "admission requires 50 unique assessments and exactly six READY products",
        )


def _load_admission_graph(
    run_input: PortfolioRunInputV1,
) -> tuple[
    Organization,
    CompanyGrowthTeam,
    GrowthMandate,
    TeamRuntimeBinding,
    TeamRun,
    SimulationScenario,
    PortfolioSnapshot,
]:
    organization_id = _uuid(run_input.organization_id, field="organization_id")
    team_id = _uuid(run_input.team_id, field="team_id")
    # mandate refs carry a pinned ':vN' suffix, so parse that shape explicitly.
    mandate_prefix = "growth-mandate:"
    if not run_input.mandate_ref.startswith(mandate_prefix):
        _reject("PORTFOLIO_REF_INVALID", "mandate_ref has the wrong namespace")
    mandate_body = run_input.mandate_ref.removeprefix(mandate_prefix)
    if ":v" not in mandate_body:
        _reject("PORTFOLIO_REF_INVALID", "mandate_ref must contain its pinned version")
    mandate_id_text, mandate_version_text = mandate_body.rsplit(":v", 1)
    mandate_id = _uuid(mandate_id_text, field="mandate_ref")
    try:
        mandate_ref_version = int(mandate_version_text)
    except ValueError:
        _reject("PORTFOLIO_REF_INVALID", "mandate_ref version is invalid")
    if mandate_ref_version != run_input.mandate_version:
        _reject("PORTFOLIO_REF_INVALID", "mandate_ref version does not match input")

    try:
        # The dedicated mode Worker intentionally has no UPDATE privilege on
        # organization, team, mandate, scenario, or immutable portfolio rows.
        # Serialize admission on the mutable runtime fence instead of broadening
        # those grants merely to make SELECT FOR UPDATE legal.
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            pk=_uuid(run_input.runtime_binding_id, field="runtime_binding_id")
        )
        team_run = TeamRun.objects.select_for_update().get(
            pk=_uuid(run_input.team_run_id, field="team_run_id")
        )
        organization = Organization.objects.get(pk=organization_id)
        team = CompanyGrowthTeam.objects.get(pk=team_id)
        mandate = GrowthMandate.objects.get(pk=mandate_id)
        scenario = SimulationScenario.objects.get(
            pk=_uuid(run_input.scenario_id, field="scenario_id")
        )
        snapshot = PortfolioSnapshot.objects.get(
            pk=_uuid_ref(
                run_input.portfolio_snapshot_ref,
                prefix="portfolio-snapshot",
                field="portfolio_snapshot_ref",
            )
        )
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        TeamRun.DoesNotExist,
        SimulationScenario.DoesNotExist,
        PortfolioSnapshot.DoesNotExist,
    ) as exc:
        raise PortfolioRuntimePersistenceConflict(
            "PORTFOLIO_SCOPE_NOT_FOUND",
            "one or more fenced runtime refs were not found",
        ) from exc
    return organization, team, mandate, binding, team_run, scenario, snapshot


@transaction.atomic
def build_portfolio_run_input(
    *,
    team_run_id: uuid.UUID | str,
) -> PortfolioRunInputV1:
    """Build the only admissible ref/hash input for one persisted Slice 2 run.

    Dispatchers must use this function instead of accepting bundle refs or hashes
    from API clients.  Every bundle is deterministically derived from the pinned
    Scenario, Mandate, PortfolioSnapshot, and six READY ProductSnapshots.
    """

    resolved_run_id = _uuid(team_run_id, field="team_run_id")
    try:
        organization_id = TeamRun.objects.values_list("organization_id", flat=True).get(
            pk=resolved_run_id
        )
        organization = Organization.objects.select_for_update().get(pk=organization_id)
        team_run = TeamRun.objects.select_for_update().get(pk=resolved_run_id)
        team = CompanyGrowthTeam.objects.select_for_update().get(pk=team_run.team_id)
        mandate = GrowthMandate.objects.select_for_update().get(pk=team_run.mandate_id)
        binding = TeamRuntimeBinding.objects.select_for_update().get(pk=team_run.runtime_binding_id)
        if team_run.scenario_id is None or team_run.portfolio_snapshot_id is None:
            _reject(
                "PORTFOLIO_RUN_INPUT_INCOMPLETE",
                "TeamRun has no pinned Scenario or PortfolioSnapshot",
            )
        scenario = SimulationScenario.objects.select_for_update().get(pk=team_run.scenario_id)
        snapshot = PortfolioSnapshot.objects.select_for_update().get(
            pk=team_run.portfolio_snapshot_id
        )
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        TeamRun.DoesNotExist,
        SimulationScenario.DoesNotExist,
        PortfolioSnapshot.DoesNotExist,
    ) as exc:
        raise PortfolioRuntimePersistenceConflict(
            "PORTFOLIO_SCOPE_NOT_FOUND",
            "one or more TeamRun refs were not found",
        ) from exc

    _assert_active_runtime(
        organization=organization,
        team=team,
        mandate=mandate,
        binding=binding,
        team_run=team_run,
        scenario=scenario,
    )
    assessments = _ordered_assessments(snapshot)
    candidates = ready_candidate_contracts(assessments)
    items = list(
        TeamWorkItem.objects.select_for_update().filter(team_run=team_run).order_by("assigned_role")
    )
    by_role = {item.assigned_role: item for item in items}
    if len(items) != 4 or set(by_role) != {role.value for role in PortfolioAgentRole}:
        _reject(
            "WORK_ITEM_SET_MISMATCH",
            "TeamRun must contain one explicit work item for each portfolio role",
        )
    if team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V1:
        _reject("AGENT_ROSTER_MISMATCH", "team does not pin company-growth-roster-v1")
    try:
        limits = PortfolioRunLimitsV1.model_validate(team_run.limits)
    except ValueError as exc:
        raise PortfolioRuntimePersistenceConflict(
            "TEAM_RUN_LIMITS_INVALID",
            "TeamRun does not pin the bounded portfolio limits",
        ) from exc

    run_input = PortfolioRunInputV1(
        organization_id=str(organization.id),
        team_id=str(team.id),
        runtime_binding_id=str(binding.id),
        team_run_id=str(team_run.id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        scenario_id=str(scenario.id),
        scenario_version=scenario.version,
        scenario_content_hash=_raw_hash(
            scenario.content_hash,
            field="scenario.content_hash",
        ),
        mandate_ref=mandate_ref(mandate),
        mandate_version=mandate.version,
        mandate_content_hash=mandate_content_hash(mandate),
        portfolio_snapshot_ref=portfolio_snapshot_ref(snapshot.id),
        portfolio_snapshot_hash=_raw_hash(
            snapshot.content_hash,
            field="portfolio_snapshot.content_hash",
        ),
        assessment_set_ref=assessment_set_ref(snapshot.id),
        assessment_set_hash=assessment_set_content_hash(assessments),
        eligible_candidate_set_ref=eligible_candidate_set_ref(snapshot.id),
        eligible_candidate_set_hash=eligible_candidate_set_content_hash(candidates),
        eligible_candidates=candidates,
        market_brief_ref=market_brief_ref(scenario=scenario),
        market_brief_hash=market_brief_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        ),
        evidence_bundle_ref=evidence_bundle_ref(snapshot=snapshot),
        evidence_bundle_hash=evidence_bundle_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        ),
        policy_bundle_ref=policy_bundle_ref(mandate=mandate),
        policy_bundle_hash=policy_bundle_content_hash(
            scenario=scenario,
            mandate=mandate,
            snapshot=snapshot,
            assessments=assessments,
        ),
        work_items=PortfolioWorkItemRefsV1(
            portfolio_strategist=team_work_item_ref(
                by_role[PortfolioAgentRole.PORTFOLIO_STRATEGIST.value].id
            ),
            market_researcher=team_work_item_ref(
                by_role[PortfolioAgentRole.MARKET_RESEARCHER.value].id
            ),
            risk_reviewer=team_work_item_ref(by_role[PortfolioAgentRole.RISK_REVIEWER.value].id),
            growth_lead=team_work_item_ref(by_role[PortfolioAgentRole.GROWTH_LEAD.value].id),
        ),
        limits=limits,
    )
    _assert_run_input(
        run_input=run_input,
        organization=organization,
        team=team,
        mandate=mandate,
        binding=binding,
        team_run=team_run,
        scenario=scenario,
        snapshot=snapshot,
        assessments=assessments,
        candidates=candidates,
    )
    _locked_work_items(
        team_run=team_run,
        run_input=run_input,
        portfolio_snapshot=snapshot,
    )
    return run_input


class DjangoPortfolioRuntimePortV1:
    """Production Django implementation of ``PortfolioRuntimePortV1``."""

    async def admit_run(self, run_input: PortfolioRunInputV1) -> PortfolioRunAdmissionV1:
        try:
            return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)
        except PortfolioRuntimePersistenceConflict as exc:
            return PortfolioRunAdmissionV1(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                scenario_id=run_input.scenario_id,
                admitted=False,
                reason_codes=(exc.reason_code,),
            )

    @staticmethod
    @transaction.atomic
    def _admit_run(run_input: PortfolioRunInputV1) -> PortfolioRunAdmissionV1:
        (
            organization,
            team,
            mandate,
            binding,
            team_run,
            scenario,
            snapshot,
        ) = _load_admission_graph(run_input)
        _assert_active_runtime(
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            team_run=team_run,
            scenario=scenario,
        )
        assessments = _ordered_assessments(snapshot)
        candidates = ready_candidate_contracts(assessments)
        _assert_run_input(
            run_input=run_input,
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            team_run=team_run,
            scenario=scenario,
            snapshot=snapshot,
            assessments=assessments,
            candidates=candidates,
        )
        _locked_work_items(
            team_run=team_run,
            run_input=run_input,
            portfolio_snapshot=snapshot,
        )
        if team_run.status == TeamRunStatus.QUEUED:
            team_run.status = TeamRunStatus.RUNNING
            team_run.started_at = timezone.now()
            team_run.save(update_fields=["status", "started_at", "updated_at"])
        return PortfolioRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            admitted=True,
            reason_codes=(PORTFOLIO_RUNTIME_ACCEPT_REASON_V1,),
        )

    async def persist_artifact(
        self,
        artifact: PortfolioArtifactWriteV1,
    ) -> PortfolioArtifactRefV1:
        return await sync_to_async(self._persist_artifact, thread_sensitive=True)(artifact)

    @staticmethod
    @transaction.atomic
    def _persist_artifact(artifact: PortfolioArtifactWriteV1) -> PortfolioArtifactRefV1:
        organization_id = _uuid(artifact.organization_id, field="organization_id")
        team_id = _uuid(artifact.team_id, field="team_id")
        team_run_id = _uuid(artifact.team_run_id, field="team_run_id")
        scenario_id = _uuid(artifact.scenario_id, field="scenario_id")
        work_item_id = _uuid_ref(
            artifact.work_item_ref,
            prefix="team-work-item",
            field="work_item_ref",
        )
        try:
            # Binding and TeamRun are the mutable runtime fences; WorkItem is the
            # per-role idempotency lock.  All other rows are read-only to the mode
            # Worker and are revalidated while these locks are held.
            binding_id = TeamRun.objects.values_list("runtime_binding_id", flat=True).get(
                pk=team_run_id
            )
            binding = TeamRuntimeBinding.objects.select_for_update().get(pk=binding_id)
            team_run = TeamRun.objects.select_for_update().get(pk=team_run_id)
            work_item = TeamWorkItem.objects.select_for_update().get(
                pk=work_item_id,
                team_run=team_run,
            )
            organization = Organization.objects.get(pk=organization_id)
            team = CompanyGrowthTeam.objects.get(pk=team_id)
            mandate = GrowthMandate.objects.get(pk=team_run.mandate_id)
            scenario = SimulationScenario.objects.get(pk=scenario_id)
        except (
            Organization.DoesNotExist,
            CompanyGrowthTeam.DoesNotExist,
            TeamRun.DoesNotExist,
            TeamRuntimeBinding.DoesNotExist,
            GrowthMandate.DoesNotExist,
            SimulationScenario.DoesNotExist,
            TeamWorkItem.DoesNotExist,
        ) as exc:
            raise PortfolioRuntimePersistenceConflict(
                "PORTFOLIO_ARTIFACT_SCOPE_NOT_FOUND",
                "artifact runtime scope was not found",
            ) from exc

        _assert_active_runtime(
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            team_run=team_run,
            scenario=scenario,
        )
        if team_run.status != TeamRunStatus.RUNNING:
            _reject("TEAM_RUN_NOT_RUNNING", "artifact persistence requires admitted RUNNING run")
        if (
            artifact.organization_id != str(organization.id)
            or artifact.team_id != str(team.id)
            or artifact.team_run_id != str(team_run.id)
            or artifact.scenario_id != str(scenario.id)
            or work_item.organization_id != organization.id
            or work_item.execution_mode != ExecutionMode.DRY_RUN
            or not work_item.simulation
            or work_item.scenario_id != scenario.id
            or work_item.correlation_id != team_run.correlation_id
            or work_item.assigned_role != artifact.producer_role.value
            or work_item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
                TeamWorkItemStatus.SUCCEEDED,
            }
        ):
            _reject("ARTIFACT_SCOPE_MISMATCH", "artifact crossed run/work-item scope")

        contract = _ROLE_CONTRACTS[artifact.producer_role]
        if (
            artifact.artifact_type != contract.artifact_type
            or artifact.payload_schema_version != contract.schema_version
            or _required_schema_value(work_item) != contract.schema_version
            or canonical_payload_hash(artifact.structured_output) != artifact.content_hash
            or artifact.payload_ref != artifact.structured_output.artifact_payload_ref
            or artifact.payload_content_hash != artifact.structured_output.artifact_payload_hash
            or any(
                getattr(artifact, counter) != 0
                for counter in (
                    "hypothesis_write_count",
                    "state_transition_count",
                    "budget_mutation_count",
                    "provider_call_count",
                    "external_side_effect_count",
                )
            )
        ):
            _reject("ARTIFACT_CONTRACT_MISMATCH", "artifact role/schema/hash boundary failed")

        expected_idempotency = (
            "portfolio-artifact:"
            + hashlib.sha256(
                f"{artifact.team_run_id}:{artifact.producer_role.value}:{artifact.content_hash}".encode()
            ).hexdigest()[:32]
        )
        if artifact.idempotency_key != expected_idempotency:
            _reject("ARTIFACT_IDEMPOTENCY_KEY_INVALID", "artifact idempotency key drifted")

        source_ids = [
            _uuid_ref(value, prefix="agent-artifact", field="source_artifact_refs")
            for value in artifact.source_artifact_refs
        ]
        sources = list(AgentArtifact.objects.filter(id__in=source_ids))
        sources_by_id = {source.id: source for source in sources}
        if len(sources) != len(source_ids):
            _reject("ARTIFACT_SOURCE_MISSING", "one or more source Artifact refs are missing")
        ordered_sources = [sources_by_id[source_id] for source_id in source_ids]
        if tuple(source.producer_role for source in ordered_sources) != tuple(
            role.value for role in contract.source_roles
        ):
            _reject("ARTIFACT_SOURCE_ORDER_MISMATCH", "source role lineage is incomplete")
        for source in ordered_sources:
            try:
                source_role = PortfolioAgentRole(source.producer_role)
            except ValueError:
                _reject("ARTIFACT_SOURCE_SCOPE_MISMATCH", "source role is invalid")
            source_contract = _ROLE_CONTRACTS[source_role]
            if (
                source.organization_id != organization.id
                or source.team_run_id != team_run.id
                or source.execution_mode != team_run.execution_mode
                or source.simulation != team_run.simulation
                or source.scenario_id != team_run.scenario_id
                or source.correlation_id != team_run.correlation_id
                or source.status != AgentArtifactStatus.ACCEPTED
                or agent_artifact_ref(source.id) not in artifact.source_artifact_refs
                or source.artifact_type != source_contract.artifact_type.value
                or source.schema_version != source_contract.schema_version
                or source.work_item.assigned_role != source.producer_role
                or source.work_item.status != TeamWorkItemStatus.SUCCEEDED
                or source.work_item.output_artifact_ids != [str(source.id)]
                or canonical_payload_hash(source.structured_payload) != source.content_hash
            ):
                _reject("ARTIFACT_SOURCE_SCOPE_MISMATCH", "source Artifact crossed scope")

        existing_items = list(AgentArtifact.objects.filter(work_item=work_item))
        existing = next(
            (
                item
                for item in existing_items
                if item.artifact_type == artifact.artifact_type.value
                and item.content_hash == artifact.content_hash
            ),
            None,
        )
        if existing_items and existing is None:
            _reject(
                "ARTIFACT_IDEMPOTENCY_CONFLICT",
                "one work item cannot persist a different artifact on retry",
            )

        structured_payload = artifact.structured_output.model_dump(mode="json")
        expected_source_refs = [
            f"runtime-binding:{binding.id}",
            f"team-run:{team_run.id}",
            artifact.work_item_ref,
            *artifact.source_artifact_refs,
            artifact.payload_ref,
        ]
        if existing is None:
            existing = AgentArtifact(
                organization=organization,
                execution_mode=team_run.execution_mode,
                correlation_id=team_run.correlation_id,
                simulation=team_run.simulation,
                scenario_id=team_run.scenario_id,
                team_run=team_run,
                work_item=work_item,
                producer_role=artifact.producer_role.value,
                artifact_type=artifact.artifact_type.value,
                schema_version=artifact.payload_schema_version,
                structured_payload=structured_payload,
                source_refs=expected_source_refs,
                evidence_refs=[],
                epistemic_classification=contract.epistemic_classification,
                model_snapshot=work_item.model_snapshot,
                prompt_version=work_item.prompt_version,
                toolset_version=work_item.toolset_version,
                policy_version=PORTFOLIO_RUNTIME_POLICY_VERSION_V1,
                status=AgentArtifactStatus.ACCEPTED,
                reason_codes=list(artifact.structured_output.reason_codes),
                content_hash=artifact.content_hash,
            )
            existing.full_clean()
            existing.save()
        elif (
            existing.organization_id != organization.id
            or existing.team_run_id != team_run.id
            or existing.work_item_id != work_item.id
            or existing.producer_role != artifact.producer_role.value
            or existing.schema_version != artifact.payload_schema_version
            or existing.structured_payload != structured_payload
            or existing.source_refs != expected_source_refs
            or existing.status != AgentArtifactStatus.ACCEPTED
        ):
            _reject("ARTIFACT_IDEMPOTENCY_CONFLICT", "persisted Artifact drifted on retry")

        artifact_id = str(existing.id)
        if work_item.status == TeamWorkItemStatus.SUCCEEDED:
            if work_item.output_artifact_ids != [artifact_id]:
                _reject("WORK_ITEM_RESULT_CONFLICT", "completed work item points elsewhere")
        else:
            work_item.status = TeamWorkItemStatus.SUCCEEDED
            work_item.attempt_count = max(1, work_item.attempt_count)
            work_item.output_artifact_ids = [artifact_id]
            work_item.error_code = ""
            work_item.save(
                update_fields=[
                    "status",
                    "attempt_count",
                    "output_artifact_ids",
                    "error_code",
                    "updated_at",
                ]
            )

        return PortfolioArtifactRefV1(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            artifact_ref=agent_artifact_ref(existing.id),
            producer_role=artifact.producer_role,
            artifact_type=artifact.artifact_type,
            source_artifact_refs=artifact.source_artifact_refs,
            payload_ref=artifact.payload_ref,
            payload_content_hash=artifact.payload_content_hash,
            content_hash=artifact.content_hash,
        )


def build_django_portfolio_offline_replay_worker(
    client: Client,
    *,
    task_queue: str = PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1,
) -> Worker:
    """Construct the real Slice 2 Worker with the PostgreSQL Activity port."""

    from .portfolio_runtime import build_portfolio_offline_replay_worker

    return build_portfolio_offline_replay_worker(
        client,
        port=DjangoPortfolioRuntimePortV1(),
        task_queue=task_queue,
    )
