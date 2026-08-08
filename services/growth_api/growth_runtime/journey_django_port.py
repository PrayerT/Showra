"""Django/PostgreSQL port for the Slice 3 Journey OFFLINE_REPLAY TeamRun.

Temporal owns orchestration and retries.  This adapter owns the PostgreSQL
linearization points for admission, immutable AgentArtifact persistence, and
application of the four frozen SINTERA Journey stages.  Stage application is
deliberately split into a locked preflight, an idempotent application-service
call, and a locked receipt commit so no Provider call is made while runtime
fences are locked.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperiment,
    MarketExperimentStatus,
)
from journeys.models import (
    AutomationStopLatch,
    BudgetReservation,
    ChannelEndpoint,
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    EvidenceObject,
    FollowupSchedule,
    FrequencyReservation,
    GateResult,
    Handoff,
    HandoffType,
    MessageVersion,
    PersonalizedPageVersion,
    PolicyDecisionRecord,
    ProspectJourney,
    ScoreComponent,
    SuppressionEntry,
    SuppressionStatus,
)
from journeys.policies import POLICY_RULE_VERSION, READINESS_RULE_VERSION
from journeys.preparation_services import CLAIM_AUDIT_VERSION, PREPARATION_SCHEMA_VERSION
from journeys.slice3_scenario import (
    SINTERA_SLICE3_POLICY_VERSION,
    SINTERA_SLICE3_SCENARIO_ID,
    SINTERA_SLICE3_SEND_ACCOUNT_KEYS,
    Slice3DeliveryStageResult,
    Slice3DiscoveryStageResult,
    Slice3EngagementStageResult,
    Slice3FollowupScheduleStageResult,
    Slice3ProviderBundle,
    apply_events_and_followup_sintera_slice3,
    build_sintera_slice3_provider_bundle,
    discover_and_screen_sintera_slice3,
    prepare_and_deliver_sintera_slice3,
    schedule_sintera_slice3_followups,
)
from organizations.models import Organization, OrganizationStatus, OrganizationType
from portfolio.models import (
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductSnapshot,
    SimulationScenario,
    SimulationScenarioStatus,
)
from providers.simulation import (
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_SEARCH_PROVIDER_ID,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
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
    JOURNEY_ROLE_BUNDLE_VERSION_V1,
)

from .company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from .journey_contracts import (
    JourneyAgentProposalV1,
    JourneyAgentRole,
    JourneyArtifactRefV1,
    JourneyArtifactType,
    JourneyArtifactWriteV1,
    JourneyRunAdmissionV1,
    JourneyRunInputV1,
    JourneyRunLimitsV1,
    JourneyStage,
    JourneyStageReceiptV1,
    JourneyStageRequestV1,
    JourneyWorkItemRefsV1,
    canonical_payload_hash,
)
from .journey_names import (
    ACCOUNT_RESEARCHER_AGENT_V1,
    CONTENT_SPECIALIST_AGENT_V1,
    ENGAGEMENT_AGENT_V1,
    EXPERIMENT_MANAGER_AGENT_V1,
)
from .simulation_provider_pool import (
    SimulationProviderPoolError,
    TenantScenarioProviderPool,
)

JOURNEY_RUNTIME_POLICY_VERSION_V1 = "journey-runtime-admission.v1"
JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V1 = "journey-stage-application.v1"
JOURNEY_ARTIFACT_SCHEMA_VERSION_V1 = "showra.growth.journey-agent-proposal.v1"
JOURNEY_AGENT_ROSTER_BUNDLE_V1 = JOURNEY_ROLE_BUNDLE_VERSION_V1
JOURNEY_PROMPT_BUNDLE_V1 = "journey-prompts-v1"
JOURNEY_MODEL_BUNDLE_V1 = "offline-local-models-v1"
JOURNEY_TOOLSET_V1 = "no-tools-v1"
JOURNEY_ADMISSION_USAGE_KEY = "journey_runtime_admission"
JOURNEY_STAGE_RECEIPTS_USAGE_KEY = "journey_stage_receipts"
JOURNEY_ADMISSION_SCHEMA_V1 = "showra.growth.journey-runtime-admission-ledger.v1"
JOURNEY_STAGE_LEDGER_SCHEMA_V1 = "showra.growth.journey-stage-receipts.v1"
JOURNEY_RUN_ADMITTED_REASON_V1 = "JOURNEY_RUN_ADMITTED"


class JourneyRuntimePersistenceConflict(RuntimeError):
    """A runtime fence, immutable ref/hash, or replay ledger no longer matches."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class _RoleContract:
    artifact_type: JourneyArtifactType
    stage: JourneyStage
    source_roles: tuple[JourneyAgentRole, ...]
    work_type: str
    agent_definition_version: str
    epistemic_classification: str


_ROLE_CONTRACTS = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: _RoleContract(
        artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        stage=JourneyStage.DISCOVER_AND_SCREEN,
        source_roles=(),
        work_type="DISCOVER_AND_SCREEN_ACCOUNTS",
        agent_definition_version=ACCOUNT_RESEARCHER_AGENT_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
    ),
    JourneyAgentRole.CONTENT_SPECIALIST: _RoleContract(
        artifact_type=JourneyArtifactType.CONTENT_PLAN,
        stage=JourneyStage.PREPARE_AND_DELIVER,
        source_roles=(JourneyAgentRole.ACCOUNT_RESEARCHER,),
        work_type="PREPARE_PAGE_MESSAGE_AND_DELIVERY",
        agent_definition_version=CONTENT_SPECIALIST_AGENT_V1,
        epistemic_classification=EpistemicClassification.HYPOTHESIS,
    ),
    JourneyAgentRole.EXPERIMENT_MANAGER: _RoleContract(
        artifact_type=JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
        stage=JourneyStage.SCHEDULE_FOLLOWUP,
        source_roles=(
            JourneyAgentRole.ACCOUNT_RESEARCHER,
            JourneyAgentRole.CONTENT_SPECIALIST,
        ),
        work_type="SCHEDULE_BOUNDED_FOLLOWUP",
        agent_definition_version=EXPERIMENT_MANAGER_AGENT_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
    ),
    JourneyAgentRole.ENGAGEMENT_AGENT: _RoleContract(
        artifact_type=JourneyArtifactType.ENGAGEMENT_PLAN,
        stage=JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
        source_roles=(
            JourneyAgentRole.ACCOUNT_RESEARCHER,
            JourneyAgentRole.CONTENT_SPECIALIST,
            JourneyAgentRole.EXPERIMENT_MANAGER,
        ),
        work_type="APPLY_EVENTS_AND_FOLLOWUP",
        agent_definition_version=ENGAGEMENT_AGENT_V1,
        epistemic_classification=EpistemicClassification.SUPPORTED_INFERENCE,
    ),
}
_STAGE_ROLES = {contract.stage: role for role, contract in _ROLE_CONTRACTS.items()}
_SALES_HANDOFF_TYPES = (
    HandoffType.REPLY,
    HandoffType.INQUIRY,
    HandoffType.SAMPLE_REQUEST,
    HandoffType.SALES_OPPORTUNITY,
)
_RECEIPT_COUNTER_FIELDS = (
    "journey_count",
    "eligible_count",
    "excluded_count",
    "review_count",
    "delivery_count",
    "followup_count",
    "handoff_count",
    "suppression_count",
)
_EXPECTED_STAGE_COUNTERS = {
    JourneyStage.DISCOVER_AND_SCREEN: (8, 6, 1, 1, 0, 0, 0, 0),
    JourneyStage.PREPARE_AND_DELIVER: (8, 6, 1, 1, 6, 0, 0, 0),
    JourneyStage.SCHEDULE_FOLLOWUP: (8, 6, 1, 1, 6, 0, 0, 0),
    JourneyStage.APPLY_EVENTS_AND_FOLLOWUP: (8, 6, 1, 1, 6, 1, 2, 1),
}


@dataclass(frozen=True, slots=True)
class _JourneyGraph:
    organization: Organization
    team: CompanyGrowthTeam
    mandate: GrowthMandate
    binding: TeamRuntimeBinding
    team_run: TeamRun
    scenario: SimulationScenario
    experiment: MarketExperiment
    campaign: AutopilotCampaign
    hypothesis: ProductMarketHypothesis
    product_snapshot: ProductSnapshot


def _reject(reason_code: str, message: str) -> None:
    raise JourneyRuntimePersistenceConflict(reason_code, message)


def _uuid(value: Any, *, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise JourneyRuntimePersistenceConflict(
            "JOURNEY_REF_INVALID",
            f"{field} is not a UUID",
        ) from exc


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _reject("JOURNEY_REF_INVALID", f"{field} must use the {marker} namespace")
    body = value.removeprefix(marker)
    if ":v" in body:
        body = body.rsplit(":v", 1)[0]
    return _uuid(body, field=field)


def _raw_hash(value: str, *, field: str) -> str:
    raw = value.removeprefix("sha256:")
    if len(raw) != 64 or any(character not in "0123456789abcdef" for character in raw):
        _reject("JOURNEY_HASH_INVALID", f"{field} is not a canonical SHA-256 value")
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


def mandate_ref(mandate: GrowthMandate) -> str:
    return f"growth-mandate:{mandate.id}:v{mandate.version}"


def experiment_ref(experiment: MarketExperiment) -> str:
    return f"market-experiment:{experiment.id}:v{experiment.version}"


def campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def hypothesis_ref(hypothesis: ProductMarketHypothesis) -> str:
    return f"product-market-hypothesis:{hypothesis.id}:v{hypothesis.version}"


def product_snapshot_ref(product_snapshot: ProductSnapshot) -> str:
    return f"growth-product-snapshot:{product_snapshot.id}"


def _mandate_content_hash(mandate: GrowthMandate) -> str:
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


def _experiment_campaign_request_fingerprints(graph: _JourneyGraph) -> tuple[str, str]:
    """Recompute current and legacy immutable creation fingerprints."""

    payload = {
        "organization_id": str(graph.organization.id),
        "team_id": str(graph.team.id),
        "runtime_binding_id": str(graph.binding.id),
        "activation_epoch": graph.binding.activation_epoch,
        "binding_generation": graph.binding.generation,
        "scenario_id": str(graph.binding.scenario_id),
        "mandate_id": str(graph.mandate.id),
        "mandate_version": graph.mandate.version,
        "hypothesis_id": str(graph.hypothesis.id),
        "product_snapshot_id": str(graph.product_snapshot.id),
        "operation_key": graph.experiment.operation_key,
        "experiment_version": graph.experiment.version,
        "campaign_version": graph.campaign.version,
        "experiment_budget": str(graph.experiment.experiment_budget),
        "campaign_budget_cap": str(graph.campaign.budget_cap),
        "target_sample_size": graph.experiment.target_sample_size,
        "daily_delivery_limit": graph.experiment.daily_delivery_limit,
        "target_count": graph.campaign.target_count,
        "success_criteria": graph.experiment.success_criteria,
        "stop_conditions": graph.experiment.stop_conditions,
        "evaluation_due_at": graph.experiment.evaluation_due_at.astimezone(UTC).isoformat(),
        "execution_plan": graph.campaign.execution_plan,
    }
    current = "sha256:" + _canonical_hash(
        {
            "schema_version": "dry-run-experiment-campaign.v2",
            **payload,
            "decision_at": graph.experiment.started_at.astimezone(UTC).isoformat(),
        }
    )
    legacy = "sha256:" + _canonical_hash(
        {
            "schema_version": "dry-run-experiment-campaign.v1",
            **payload,
        }
    )
    return current, legacy


def _approved_claims(product_snapshot: ProductSnapshot) -> tuple[dict[str, Any], ...]:
    values = tuple(
        sorted(
            (
                dict(value)
                for value in product_snapshot.approved_claims
                if isinstance(value, dict)
                and value.get("approval_scope") == "OUTBOUND"
                and value.get("claim_id")
            ),
            key=lambda value: (_canonical_hash(value), str(value.get("claim_id"))),
        )
    )
    if not values:
        _reject("APPROVED_CLAIM_SET_EMPTY", "Journey runtime requires outbound Claims")
    return values


def _account_batch_document(providers: Slice3ProviderBundle) -> dict[str, Any]:
    return {
        "schema_version": "showra.growth.sintera-account-batch.v1",
        "provider_scenario_ref": providers.fixture.scenario_id,
        "seed": providers.fixture.seed,
        "accounts": [item.model_dump(mode="json") for item in providers.fixture.accounts],
    }


def _approved_claim_set_document(graph: _JourneyGraph) -> dict[str, Any]:
    return {
        "schema_version": "showra.growth.approved-claim-set.v1",
        "product_snapshot_ref": product_snapshot_ref(graph.product_snapshot),
        "product_snapshot_content_hash": _raw_hash(
            graph.product_snapshot.content_hash,
            field="product_snapshot.content_hash",
        ),
        "claims": list(_approved_claims(graph.product_snapshot)),
    }


def _provider_registry_hash(providers: Slice3ProviderBundle) -> str:
    snapshot = providers.registry.snapshot()
    if (
        not snapshot.sealed
        or snapshot.execution_mode.value != ExecutionMode.DRY_RUN
        or snapshot.live_send_enabled
        or providers.external_side_effect_count != 0
    ):
        _reject(
            "PROVIDER_REGISTRY_NOT_ADMITTED",
            "Journey runtime requires a sealed zero-side-effect DRY_RUN registry",
        )
    expected_ids = {
        SIMULATION_SEARCH_PROVIDER_ID,
        SIMULATION_PAGE_PROVIDER_ID,
        SIMULATION_CHANNEL_PROVIDER_ID,
        SIMULATION_EVENT_PROVIDER_ID,
    }
    actual_ids = {item.provider_id for item in snapshot.registrations}
    if actual_ids != expected_ids or len(snapshot.registrations) != 4:
        _reject("PROVIDER_REGISTRY_MISMATCH", "Journey Provider registry is not the frozen set")
    return _raw_hash(snapshot.content_hash, field="provider_registry.content_hash")


def _policy_bundle_document(
    graph: _JourneyGraph,
    *,
    claim_set_hash: str,
    provider_registry_hash: str,
) -> dict[str, Any]:
    return {
        "schema_version": "showra.growth.journey-policy-bundle.v1",
        "team_roster_version": graph.team.agent_roster_version,
        "journey_roster_bundle": JOURNEY_AGENT_ROSTER_BUNDLE_V1,
        "mandate_ref": mandate_ref(graph.mandate),
        "mandate_content_hash": _mandate_content_hash(graph.mandate),
        "experiment_ref": experiment_ref(graph.experiment),
        "experiment_request_fingerprint": graph.experiment.request_fingerprint,
        "campaign_ref": campaign_ref(graph.campaign),
        "campaign_request_fingerprint": graph.campaign.request_fingerprint,
        "campaign_execution_plan": graph.campaign.execution_plan,
        "hypothesis_ref": hypothesis_ref(graph.hypothesis),
        "hypothesis_content_hash": _raw_hash(
            graph.hypothesis.content_hash,
            field="hypothesis.content_hash",
        ),
        "product_snapshot_ref": product_snapshot_ref(graph.product_snapshot),
        "product_snapshot_content_hash": _raw_hash(
            graph.product_snapshot.content_hash,
            field="product_snapshot.content_hash",
        ),
        "approved_claim_set_hash": claim_set_hash,
        "provider_registry_hash": provider_registry_hash,
        "rule_versions": {
            "delivery_readiness": READINESS_RULE_VERSION,
            "autopilot_policy": POLICY_RULE_VERSION,
            "claim_audit": CLAIM_AUDIT_VERSION,
            "preparation": PREPARATION_SCHEMA_VERSION,
            "followup": SINTERA_SLICE3_POLICY_VERSION,
        },
        "external_side_effect_count": 0,
    }


def _campaign_id_from_items(items: list[TeamWorkItem]) -> uuid.UUID:
    if len(items) != 4:
        _reject("WORK_ITEM_SET_MISMATCH", "Journey TeamRun requires exactly four WorkItems")
    subject_ids = {item.subject_id for item in items}
    if len(subject_ids) != 1 or any(item.subject_type != "AUTOPILOT_CAMPAIGN" for item in items):
        _reject("WORK_ITEM_SUBJECT_MISMATCH", "all Journey WorkItems must pin one Campaign")
    return next(iter(subject_ids))


def _load_graph_for_team_run(
    team_run_id: uuid.UUID,
    *,
    lock_runtime: bool,
) -> tuple[_JourneyGraph, list[TeamWorkItem]]:
    binding_query = (
        TeamRuntimeBinding.objects.select_for_update()
        if lock_runtime
        else TeamRuntimeBinding.objects
    )
    run_query = TeamRun.objects.select_for_update() if lock_runtime else TeamRun.objects
    item_query = TeamWorkItem.objects.select_for_update() if lock_runtime else TeamWorkItem.objects
    try:
        team_run = run_query.get(pk=team_run_id)
        binding = binding_query.get(pk=team_run.runtime_binding_id)
        items = list(item_query.filter(team_run=team_run).order_by("assigned_role"))
        campaign_id = _campaign_id_from_items(items)
        organization = Organization.objects.get(pk=team_run.organization_id)
        team = CompanyGrowthTeam.objects.get(pk=team_run.team_id)
        mandate = GrowthMandate.objects.get(pk=team_run.mandate_id)
        if team_run.scenario_id is None:
            _reject("JOURNEY_SCOPE_INCOMPLETE", "Journey TeamRun has no Scenario")
        scenario = SimulationScenario.objects.get(pk=team_run.scenario_id)
        campaign = AutopilotCampaign.objects.select_related(
            "experiment",
            "hypothesis",
            "product_snapshot__portfolio_snapshot",
        ).get(pk=campaign_id)
        if campaign.experiment_id is None:
            _reject("JOURNEY_EXPERIMENT_REQUIRED", "Slice 3 Campaign must belong to an Experiment")
        experiment = MarketExperiment.objects.get(pk=campaign.experiment_id)
        hypothesis = ProductMarketHypothesis.objects.get(pk=campaign.hypothesis_id)
        product_snapshot = ProductSnapshot.objects.get(pk=campaign.product_snapshot_id)
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        TeamRun.DoesNotExist,
        SimulationScenario.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        MarketExperiment.DoesNotExist,
        ProductMarketHypothesis.DoesNotExist,
        ProductSnapshot.DoesNotExist,
    ) as exc:
        raise JourneyRuntimePersistenceConflict(
            "JOURNEY_SCOPE_NOT_FOUND",
            "one or more Journey runtime refs were not found",
        ) from exc
    return (
        _JourneyGraph(
            organization=organization,
            team=team,
            mandate=mandate,
            binding=binding,
            team_run=team_run,
            scenario=scenario,
            experiment=experiment,
            campaign=campaign,
            hypothesis=hypothesis,
            product_snapshot=product_snapshot,
        ),
        items,
    )


def _assert_active_graph(
    graph: _JourneyGraph,
    *,
    allow_expired_deadline: bool = False,
) -> None:
    now = timezone.now()
    if (
        graph.organization.status != OrganizationStatus.ACTIVE
        or graph.organization.type != OrganizationType.SUPPLIER
    ):
        _reject("ORGANIZATION_NOT_ACTIVE_SUPPLIER", "Journey runtime requires an active supplier")
    if (
        graph.team.organization_id != graph.organization.id
        or graph.team.status != TeamStatus.ACTIVE
        or graph.team.active_runtime_binding_id != graph.binding.id
        or graph.team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V1
    ):
        _reject("TEAM_RUNTIME_INACTIVE", "team is not active on the pinned binding")
    if (
        graph.mandate.organization_id != graph.organization.id
        or graph.mandate.company_growth_team_id != graph.team.id
        or graph.mandate.execution_mode != ExecutionMode.DRY_RUN
        or graph.mandate.status != MandateStatus.ACTIVE
        or graph.mandate.effective_from > now
        or (graph.mandate.expires_at is not None and graph.mandate.expires_at <= now)
        or graph.mandate.max_followups < 1
        or not graph.mandate.allowed_claim_policy.get("approved_claims_only", False)
    ):
        _reject("MANDATE_NOT_ACTIVE", "pinned DRY_RUN Mandate is not active or safe")
    if (
        graph.binding.organization_id != graph.organization.id
        or graph.binding.team_id != graph.team.id
        or graph.binding.mandate_id != graph.mandate.id
        or graph.binding.mandate_version != graph.mandate.version
        or graph.binding.execution_mode != ExecutionMode.DRY_RUN
        or graph.binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not graph.binding.simulation
        or graph.binding.scenario_id != graph.scenario.id
        or graph.binding.scenario_version != graph.scenario.version
        or graph.binding.scenario_content_hash != graph.scenario.content_hash
        or graph.binding.task_queue != COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
        or graph.binding.desired_state != RuntimeDesiredState.RUNNING
        or graph.binding.observed_state
        not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
    ):
        _reject("RUNTIME_BINDING_FENCE_MISMATCH", "runtime binding is paused or drifted")
    if (
        graph.scenario.organization_id != graph.organization.id
        or graph.scenario.execution_mode != ExecutionMode.DRY_RUN
        or graph.scenario.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or graph.scenario.status != SimulationScenarioStatus.ACTIVE
        or graph.scenario.expected_product_count != 50
    ):
        _reject("SCENARIO_NOT_ACTIVE", "Scenario is not the active SINTERA OFFLINE_REPLAY")
    if (
        graph.team_run.organization_id != graph.organization.id
        or graph.team_run.team_id != graph.team.id
        or graph.team_run.runtime_binding_id != graph.binding.id
        or graph.team_run.mandate_id != graph.mandate.id
        or graph.team_run.mandate_version != graph.mandate.version
        or graph.team_run.execution_mode != ExecutionMode.DRY_RUN
        or not graph.team_run.simulation
        or graph.team_run.scenario_id != graph.scenario.id
        or graph.team_run.correlation_id != graph.binding.correlation_id
        or graph.team_run.portfolio_snapshot_id != graph.product_snapshot.portfolio_snapshot_id
        or graph.team_run.trigger_type != "SCHEDULED"
        or graph.team_run.child_workflow_id
        != (
            f"showra-growth-journey:{graph.team.id}:epoch-{graph.campaign.activation_epoch}:"
            f"campaign-{graph.campaign.id}:v1"
        )
    ):
        _reject("TEAM_RUN_SCOPE_MISMATCH", "Journey TeamRun crossed its runtime scope")
    if (
        graph.team_run.usage.get("schema_version") != "showra.growth.journey-team-run.v1"
        or graph.team_run.usage.get("campaign_id") != str(graph.campaign.id)
        or graph.team_run.usage.get("provider_scenario_ref") != SINTERA_SLICE3_SCENARIO_ID
    ):
        _reject("TEAM_RUN_USAGE_MISMATCH", "Journey TeamRun metadata was not prepared safely")
    if graph.team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        _reject("TEAM_RUN_TERMINAL", "terminal TeamRun cannot accept Journey work")
    if not allow_expired_deadline and graph.team_run.deadline_at <= now:
        _reject("TEAM_RUN_DEADLINE_EXPIRED", "Journey TeamRun deadline has expired")
    if (
        graph.campaign.organization_id != graph.organization.id
        or graph.campaign.team_id != graph.team.id
        or graph.campaign.mandate_id != graph.mandate.id
        or graph.campaign.mandate_version != graph.mandate.version
        or graph.campaign.runtime_binding_id != graph.binding.id
        or graph.campaign.activation_epoch != graph.binding.activation_epoch
        or graph.campaign.binding_generation != graph.binding.generation
        or graph.campaign.execution_mode != ExecutionMode.DRY_RUN
        or not graph.campaign.simulation
        or graph.campaign.scenario_id != graph.scenario.id
        or graph.campaign.correlation_id != graph.binding.correlation_id
        or graph.campaign.status != AutopilotCampaignStatus.RUNNING
        or graph.campaign.experiment_id != graph.experiment.id
        or graph.campaign.hypothesis_id != graph.hypothesis.id
        or graph.campaign.product_snapshot_id != graph.product_snapshot.id
        or graph.campaign.target_count < 8
        or graph.campaign.batch_ordinal != 1
        or graph.campaign.started_at is None
        or graph.campaign.started_at != graph.experiment.started_at
    ):
        _reject("CAMPAIGN_FENCE_MISMATCH", "Campaign is not the active Slice 3 execution")
    if (
        graph.experiment.organization_id != graph.organization.id
        or graph.experiment.team_id != graph.team.id
        or graph.experiment.mandate_id != graph.mandate.id
        or graph.experiment.mandate_version != graph.mandate.version
        or graph.experiment.runtime_binding_id != graph.binding.id
        or graph.experiment.activation_epoch != graph.binding.activation_epoch
        or graph.experiment.binding_generation != graph.binding.generation
        or graph.experiment.execution_mode != ExecutionMode.DRY_RUN
        or not graph.experiment.simulation
        or graph.experiment.scenario_id != graph.scenario.id
        or graph.experiment.correlation_id != graph.binding.correlation_id
        or graph.experiment.hypothesis_id != graph.hypothesis.id
        or graph.experiment.product_snapshot_id != graph.product_snapshot.id
        or graph.experiment.status != MarketExperimentStatus.RUNNING
        or graph.experiment.target_sample_size < 8
        or graph.experiment.daily_delivery_limit < 6
        or graph.experiment.started_at is None
        or graph.experiment.experiment_budget > graph.mandate.experiment_budget_cap
        or graph.experiment.experiment_budget > graph.mandate.total_budget
        or graph.experiment.daily_delivery_limit > graph.mandate.daily_delivery_limit
        or graph.campaign.budget_cap > graph.experiment.experiment_budget
    ):
        _reject("EXPERIMENT_FENCE_MISMATCH", "Experiment is not runnable for the fixed scenario")
    current_fingerprint, legacy_fingerprint = _experiment_campaign_request_fingerprints(graph)
    if (
        graph.experiment.request_fingerprint != graph.campaign.request_fingerprint
        or graph.experiment.request_fingerprint not in {current_fingerprint, legacy_fingerprint}
        or graph.campaign.operation_key != graph.experiment.operation_key
    ):
        _reject("EXPERIMENT_CAMPAIGN_HASH_MISMATCH", "creation fingerprint was not preserved")
    if (
        graph.hypothesis.organization_id != graph.organization.id
        or graph.hypothesis.team_id != graph.team.id
        or graph.hypothesis.mandate_id != graph.mandate.id
        or graph.hypothesis.mandate_version != graph.mandate.version
        or graph.hypothesis.product_snapshot_id != graph.product_snapshot.id
        or graph.hypothesis.status != ProductMarketHypothesisStatus.TESTING
        or graph.hypothesis.execution_mode != ExecutionMode.DRY_RUN
        or not graph.hypothesis.simulation
        or graph.hypothesis.scenario_id != graph.scenario.id
        or graph.hypothesis.correlation_id != graph.binding.correlation_id
        or graph.product_snapshot.organization_id != graph.organization.id
        or graph.product_snapshot.execution_mode != ExecutionMode.DRY_RUN
        or not graph.product_snapshot.simulation
        or graph.product_snapshot.scenario_id != graph.scenario.id
        or graph.product_snapshot.correlation_id != graph.binding.correlation_id
        or graph.product_snapshot.portfolio_snapshot.organization_id != graph.organization.id
        or graph.product_snapshot.portfolio_snapshot.execution_mode != ExecutionMode.DRY_RUN
        or not graph.product_snapshot.portfolio_snapshot.simulation
        or graph.product_snapshot.portfolio_snapshot.scenario_id != graph.scenario.id
        or graph.product_snapshot.portfolio_snapshot.correlation_id != graph.binding.correlation_id
    ):
        _reject("PRODUCT_MARKET_LINEAGE_MISMATCH", "Hypothesis/Product lineage drifted")


def _work_items_by_role(
    graph: _JourneyGraph,
    items: list[TeamWorkItem],
    *,
    run_input: JourneyRunInputV1 | None = None,
    allow_expired_deadline: bool = False,
) -> dict[JourneyAgentRole, TeamWorkItem]:
    by_role = {item.assigned_role: item for item in items}
    if len(items) != 4 or set(by_role) != {role.value for role in JourneyAgentRole}:
        _reject("WORK_ITEM_SET_MISMATCH", "Journey TeamRun must contain its four roles")
    refs = None
    if run_input is not None:
        refs = {
            JourneyAgentRole.ACCOUNT_RESEARCHER: run_input.work_items.account_researcher,
            JourneyAgentRole.CONTENT_SPECIALIST: run_input.work_items.content_specialist,
            JourneyAgentRole.EXPERIMENT_MANAGER: run_input.work_items.experiment_manager,
            JourneyAgentRole.ENGAGEMENT_AGENT: run_input.work_items.engagement_agent,
        }
    result: dict[JourneyAgentRole, TeamWorkItem] = {}
    previous_item_id = None
    for priority, role in enumerate(JourneyAgentRole, start=1):
        item = by_role[role.value]
        contract = _ROLE_CONTRACTS[role]
        expected_inputs = [
            campaign_ref(graph.campaign),
            experiment_ref(graph.experiment),
            hypothesis_ref(graph.hypothesis),
            product_snapshot_ref(graph.product_snapshot),
        ]
        expected_schema = {
            "schema_version": JOURNEY_ARTIFACT_SCHEMA_VERSION_V1,
            "artifact_type": contract.artifact_type.value,
        }
        if (
            item.organization_id != graph.organization.id
            or item.execution_mode != ExecutionMode.DRY_RUN
            or not item.simulation
            or item.scenario_id != graph.scenario.id
            or item.correlation_id != graph.team_run.correlation_id
            or item.team_run_id != graph.team_run.id
            or item.work_type != contract.work_type
            or item.subject_type != "AUTOPILOT_CAMPAIGN"
            or item.subject_id != graph.campaign.id
            or item.parent_work_item_id != previous_item_id
            or item.input_refs != expected_inputs
            or item.required_artifact_schema != expected_schema
            or item.idempotency_key
            != f"journey-work-item:{graph.team_run.id}:{role.value.lower()}:v1"
            or item.priority != priority
            or item.max_attempts != 3
            or item.agent_definition_version != contract.agent_definition_version
            or item.prompt_version != JOURNEY_PROMPT_BUNDLE_V1
            or item.model_snapshot != JOURNEY_MODEL_BUNDLE_V1
            or item.toolset_version != JOURNEY_TOOLSET_V1
            or item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
                TeamWorkItemStatus.SUCCEEDED,
            }
            or (not allow_expired_deadline and item.deadline_at <= timezone.now())
        ):
            _reject("WORK_ITEM_SCOPE_MISMATCH", f"{role.value} WorkItem failed its fence")
        if refs is not None and refs[role] != team_work_item_ref(item.id):
            _reject("WORK_ITEM_REF_MISMATCH", f"{role.value} WorkItem ref drifted")
        result[role] = item
        previous_item_id = item.id
    return result


def _build_expected_run_input(
    graph: _JourneyGraph,
    items: list[TeamWorkItem],
    *,
    providers: Slice3ProviderBundle,
    allow_expired_deadline: bool = False,
) -> JourneyRunInputV1:
    by_role = _work_items_by_role(
        graph,
        items,
        allow_expired_deadline=allow_expired_deadline,
    )
    try:
        limits = JourneyRunLimitsV1.model_validate(graph.team_run.limits)
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "TEAM_RUN_LIMITS_INVALID",
            "TeamRun does not pin the Journey limits",
        ) from exc
    registry_hash = _provider_registry_hash(providers)
    account_document = _account_batch_document(providers)
    claim_document = _approved_claim_set_document(graph)
    claim_hash = _canonical_hash(claim_document)
    policy_document = _policy_bundle_document(
        graph,
        claim_set_hash=claim_hash,
        provider_registry_hash=registry_hash,
    )
    return JourneyRunInputV1(
        organization_id=str(graph.organization.id),
        team_id=str(graph.team.id),
        runtime_binding_id=str(graph.binding.id),
        team_run_id=str(graph.team_run.id),
        activation_epoch=graph.binding.activation_epoch,
        binding_generation=graph.binding.generation,
        scenario_id=str(graph.scenario.id),
        provider_scenario_ref=SINTERA_SLICE3_SCENARIO_ID,
        scenario_version=graph.scenario.version,
        scenario_content_hash=_raw_hash(
            graph.scenario.content_hash,
            field="scenario.content_hash",
        ),
        mandate_ref=mandate_ref(graph.mandate),
        mandate_version=graph.mandate.version,
        mandate_content_hash=_mandate_content_hash(graph.mandate),
        experiment_ref=experiment_ref(graph.experiment),
        campaign_ref=campaign_ref(graph.campaign),
        hypothesis_ref=hypothesis_ref(graph.hypothesis),
        product_snapshot_ref=product_snapshot_ref(graph.product_snapshot),
        account_batch_ref=f"simulation-account-batch:{SINTERA_SLICE3_SCENARIO_ID}:v1",
        account_batch_hash=_canonical_hash(account_document),
        approved_claim_set_ref=(
            f"approved-claim-set:{graph.product_snapshot.id}:"
            f"v{graph.product_snapshot.catalog_snapshot_version}"
        ),
        approved_claim_set_hash=claim_hash,
        policy_bundle_ref=f"journey-policy-bundle:{graph.mandate.id}:v{graph.mandate.version}",
        policy_bundle_hash=_canonical_hash(policy_document),
        search_provider_ref=SIMULATION_SEARCH_PROVIDER_ID,
        page_provider_ref=SIMULATION_PAGE_PROVIDER_ID,
        channel_provider_ref=SIMULATION_CHANNEL_PROVIDER_ID,
        event_provider_ref=SIMULATION_EVENT_PROVIDER_ID,
        provider_registry_hash=registry_hash,
        followup_wall_microseconds=1_000_000,
        work_items=JourneyWorkItemRefsV1(
            account_researcher=team_work_item_ref(by_role[JourneyAgentRole.ACCOUNT_RESEARCHER].id),
            content_specialist=team_work_item_ref(by_role[JourneyAgentRole.CONTENT_SPECIALIST].id),
            experiment_manager=team_work_item_ref(by_role[JourneyAgentRole.EXPERIMENT_MANAGER].id),
            engagement_agent=team_work_item_ref(by_role[JourneyAgentRole.ENGAGEMENT_AGENT].id),
        ),
        agent_roster_version=JOURNEY_AGENT_ROSTER_BUNDLE_V1,
        prompt_bundle_version=JOURNEY_PROMPT_BUNDLE_V1,
        model_bundle_version=JOURNEY_MODEL_BUNDLE_V1,
        toolset_version=JOURNEY_TOOLSET_V1,
        limits=limits,
    )


def _assert_run_input(
    run_input: JourneyRunInputV1,
    graph: _JourneyGraph,
    items: list[TeamWorkItem],
    *,
    providers: Slice3ProviderBundle,
    allow_expired_deadline: bool = False,
) -> None:
    expected = _build_expected_run_input(
        graph,
        items,
        providers=providers,
        allow_expired_deadline=allow_expired_deadline,
    )
    if run_input != expected or graph.team_run.input_cursor != campaign_ref(graph.campaign):
        _reject("JOURNEY_RUN_INPUT_MISMATCH", "run refs, hashes, or version fences drifted")
    _work_items_by_role(
        graph,
        items,
        run_input=run_input,
        allow_expired_deadline=allow_expired_deadline,
    )


@transaction.atomic
def build_journey_run_input(*, team_run_id: uuid.UUID | str) -> JourneyRunInputV1:
    """Build the sole admissible ref/hash input for one persisted Journey TeamRun."""

    graph, items = _load_graph_for_team_run(
        _uuid(team_run_id, field="team_run_id"),
        lock_runtime=True,
    )
    _assert_active_graph(graph)
    providers = build_sintera_slice3_provider_bundle()
    run_input = _build_expected_run_input(graph, items, providers=providers)
    _assert_run_input(run_input, graph, items, providers=providers)
    return run_input


def _admission_record(run_input: JourneyRunInputV1) -> dict[str, Any]:
    payload = run_input.model_dump(mode="json")
    return {
        "schema_version": JOURNEY_ADMISSION_SCHEMA_V1,
        "run_input": payload,
        "content_hash": canonical_payload_hash(payload),
    }


def _admitted_run_input(team_run: TeamRun) -> JourneyRunInputV1:
    record = team_run.usage.get(JOURNEY_ADMISSION_USAGE_KEY)
    if not isinstance(record, dict) or record.get("schema_version") != JOURNEY_ADMISSION_SCHEMA_V1:
        _reject("JOURNEY_RUN_NOT_ADMITTED", "TeamRun has no persisted Journey admission")
    payload = record.get("run_input")
    if not isinstance(payload, dict) or record.get("content_hash") != canonical_payload_hash(
        payload
    ):
        _reject("JOURNEY_ADMISSION_LEDGER_INVALID", "persisted admission hash is invalid")
    try:
        return JourneyRunInputV1.model_validate(payload)
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "JOURNEY_ADMISSION_LEDGER_INVALID",
            "persisted admission input is invalid",
        ) from exc


def _stage_ledger(team_run: TeamRun) -> dict[str, Any]:
    ledger = team_run.usage.get(JOURNEY_STAGE_RECEIPTS_USAGE_KEY)
    if ledger is None:
        return {"schema_version": JOURNEY_STAGE_LEDGER_SCHEMA_V1, "entries": []}
    if (
        not isinstance(ledger, dict)
        or ledger.get("schema_version") != JOURNEY_STAGE_LEDGER_SCHEMA_V1
        or not isinstance(ledger.get("entries"), list)
    ):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage receipt ledger is malformed")
    entries = ledger["entries"]
    if len(entries) > len(JourneyStage):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage receipt ledger is too large")
    idempotency_keys: set[str] = set()
    for index, entry in enumerate(entries):
        expected_stage = tuple(JourneyStage)[index].value
        if (
            not isinstance(entry, dict)
            or entry.get("stage") != expected_stage
            or not isinstance(entry.get("idempotency_key"), str)
            or not entry["idempotency_key"]
            or entry["idempotency_key"] in idempotency_keys
        ):
            _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage receipt order or key drifted")
        idempotency_keys.add(entry["idempotency_key"])
    return ledger


def _application_type(stage: JourneyStage) -> str:
    return f"JOURNEY_STAGE_{stage.value}"


def _validated_stage_application(
    *,
    graph: _JourneyGraph,
    artifact: AgentArtifact,
    stage: JourneyStage,
) -> ArtifactApplication | None:
    applications = list(
        ArtifactApplication.objects.filter(
            artifact=artifact,
            application_type=_application_type(stage),
        )
    )
    if not applications:
        return None
    if len(applications) != 1:
        _reject("JOURNEY_STAGE_APPLICATION_DRIFTED", "stage application is not unique")
    application = applications[0]
    if (
        application.organization_id != graph.organization.id
        or application.execution_mode != ExecutionMode.DRY_RUN
        or not application.simulation
        or application.scenario_id != graph.scenario.id
        or application.correlation_id != graph.team_run.correlation_id
        or application.target_entity_type != "AUTOPILOT_CAMPAIGN"
        or application.target_entity_id != graph.campaign.id
        or application.target_version != graph.campaign.version
        or application.application_service_version != JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V1
        or application.policy_version != JOURNEY_RUNTIME_POLICY_VERSION_V1
    ):
        _reject("JOURNEY_STAGE_APPLICATION_DRIFTED", "stage application crossed its scope")
    return application


def _validated_persisted_proposal(
    *,
    graph: _JourneyGraph,
    artifact: AgentArtifact,
    expected_role: JourneyAgentRole,
) -> JourneyAgentProposalV1:
    contract = _ROLE_CONTRACTS[expected_role]
    try:
        proposal = JourneyAgentProposalV1.model_validate(artifact.structured_payload)
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "JOURNEY_ARTIFACT_PERSISTED_PAYLOAD_INVALID",
            "persisted Artifact proposal is invalid",
        ) from exc
    source_refs = artifact.source_refs
    if not isinstance(source_refs, list):
        _reject("JOURNEY_ARTIFACT_PERSISTED_SCOPE_MISMATCH", "source refs are malformed")
    source_count = len(contract.source_roles)
    expected_prefix = [
        f"runtime-binding:{graph.binding.id}",
        f"team-run:{graph.team_run.id}",
        team_work_item_ref(artifact.work_item_id),
    ]
    if (
        artifact.organization_id != graph.organization.id
        or artifact.team_run_id != graph.team_run.id
        or artifact.work_item.team_run_id != graph.team_run.id
        or artifact.work_item.assigned_role != expected_role.value
        or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
        or artifact.work_item.output_artifact_ids != [str(artifact.id)]
        or artifact.execution_mode != ExecutionMode.DRY_RUN
        or not artifact.simulation
        or artifact.scenario_id != graph.scenario.id
        or artifact.correlation_id != graph.team_run.correlation_id
        or artifact.producer_role != expected_role.value
        or artifact.artifact_type != contract.artifact_type.value
        or artifact.schema_version != JOURNEY_ARTIFACT_SCHEMA_VERSION_V1
        or artifact.epistemic_classification != contract.epistemic_classification
        or artifact.model_snapshot != artifact.work_item.model_snapshot
        or artifact.prompt_version != artifact.work_item.prompt_version
        or artifact.toolset_version != artifact.work_item.toolset_version
        or artifact.policy_version != JOURNEY_RUNTIME_POLICY_VERSION_V1
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.reason_codes != list(proposal.reason_codes)
        or artifact.evidence_refs != []
        or canonical_payload_hash(proposal) != artifact.content_hash
        or proposal.role is not expected_role
        or proposal.artifact_type is not contract.artifact_type
        or proposal.proposed_action is not contract.stage
        or len(source_refs) != 4 + source_count
        or source_refs[:3] != expected_prefix
        or source_refs[-1] != proposal.artifact_payload_ref
    ):
        _reject(
            "JOURNEY_ARTIFACT_PERSISTED_SCOPE_MISMATCH",
            "persisted Artifact refs, payload, or version fields drifted",
        )
    source_artifact_refs = source_refs[3 : 3 + source_count]
    source_ids = [
        _uuid_ref(value, prefix="agent-artifact", field="persisted_source_artifact_refs")
        for value in source_artifact_refs
    ]
    sources = {
        item.id: item
        for item in AgentArtifact.objects.select_related("work_item").filter(id__in=source_ids)
    }
    if len(sources) != source_count:
        _reject("JOURNEY_ARTIFACT_SOURCE_MISSING", "persisted source Artifact is absent")
    ordered_sources = [sources[source_id] for source_id in source_ids]
    if tuple(item.producer_role for item in ordered_sources) != tuple(
        role.value for role in contract.source_roles
    ):
        _reject("JOURNEY_ARTIFACT_SOURCE_ORDER_MISMATCH", "persisted source order drifted")
    for source, source_role in zip(ordered_sources, contract.source_roles, strict=True):
        source_contract = _ROLE_CONTRACTS[source_role]
        if (
            source.organization_id != graph.organization.id
            or source.team_run_id != graph.team_run.id
            or source.status != AgentArtifactStatus.ACCEPTED
            or source.artifact_type != source_contract.artifact_type.value
            or source.schema_version != JOURNEY_ARTIFACT_SCHEMA_VERSION_V1
            or source.work_item.status != TeamWorkItemStatus.SUCCEEDED
            or source.work_item.output_artifact_ids != [str(source.id)]
            or canonical_payload_hash(source.structured_payload) != source.content_hash
            or _validated_stage_application(
                graph=graph,
                artifact=source,
                stage=source_contract.stage,
            )
            is None
        ):
            _reject("JOURNEY_ARTIFACT_SOURCE_SCOPE_MISMATCH", "persisted source drifted")
    return proposal


def _persisted_stage_receipt(
    *,
    graph: _JourneyGraph,
    artifact: AgentArtifact,
    request: JourneyStageRequestV1,
) -> JourneyStageReceiptV1 | None:
    ledger = _stage_ledger(graph.team_run)
    request_payload = request.model_dump(mode="json")
    request_hash = canonical_payload_hash(request_payload)
    application = _validated_stage_application(
        graph=graph,
        artifact=artifact,
        stage=request.stage,
    )
    matches = [
        entry
        for entry in ledger["entries"]
        if isinstance(entry, dict) and entry.get("idempotency_key") == request.idempotency_key
    ]
    if not matches:
        if application is not None:
            _reject("JOURNEY_STAGE_LEDGER_INCOMPLETE", "application exists without its receipt")
        return None
    if len(matches) != 1:
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage idempotency key is duplicated")
    entry = matches[0]
    if entry.get("request_hash") != request_hash or entry.get("request") != request_payload:
        _reject("JOURNEY_STAGE_IDEMPOTENCY_CONFLICT", "stage key was reused with new input")
    result_document = entry.get("result_document")
    if not isinstance(result_document, dict):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage result document is missing")
    try:
        receipt = JourneyStageReceiptV1.model_validate(entry.get("receipt"))
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "JOURNEY_STAGE_LEDGER_INVALID",
            "persisted stage receipt is invalid",
        ) from exc
    if receipt.result_set_hash != _canonical_hash(result_document):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage result hash does not match its document")
    counters = result_document.get("counters")
    expected_digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
    if (
        application is None
        or result_document.get("schema_version") != "showra.growth.journey-stage-result.v1"
        or result_document.get("campaign_ref") != campaign_ref(graph.campaign)
        or result_document.get("stage") != request.stage.value
        or not isinstance(counters, dict)
        or set(counters) != set(_RECEIPT_COUNTER_FIELDS)
        or receipt.organization_id != request.organization_id
        or receipt.team_run_id != request.team_run_id
        or receipt.scenario_id != request.scenario_id
        or receipt.campaign_ref != request.campaign_ref
        or receipt.stage is not request.stage
        or receipt.receipt_ref
        != f"journey-stage-receipt:{request.stage.value.lower()}:{expected_digest}"
        or receipt.result_set_ref
        != f"journey-stage-result:{request.stage.value.lower()}:{expected_digest}"
        or receipt.reason_codes != (f"{request.stage.value}_APPLIED",)
        or receipt.external_side_effect_count != 0
        or any(getattr(receipt, key) != counters[key] for key in _RECEIPT_COUNTER_FIELDS)
    ):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage receipt scope or counters drifted")
    _validate_replayed_result_document(
        graph=graph,
        stage=request.stage,
        result_document=result_document,
    )
    return receipt


def _assert_recovery_domain_projection(
    *,
    graph: _JourneyGraph,
    applied_stage_count: int,
    pending_stage: JourneyStage | None,
) -> None:
    """Validate the committed projection plus a narrowly recoverable next stage."""

    if pending_stage is JourneyStage.PREPARE_AND_DELIVER:
        _assert_pending_delivery_projection(graph=graph)
        return
    if pending_stage is JourneyStage.SCHEDULE_FOLLOWUP:
        _assert_pending_schedule_projection(graph=graph)
        return

    expected_by_stage_count = (
        # journeys, evidence, gates, scores, channels, pages, messages,
        # policies, attempts, budgets, frequencies, schedules, events,
        # latches, handoffs, suppressions
        (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0),
        (8, 24, 48, 40, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0),
        (8, 24, 48, 40, 6, 6, 6, 6, 6, 6, 6, 0, 0, 0, 1, 0),
        (8, 24, 48, 40, 6, 6, 6, 6, 6, 6, 6, 6, 0, 0, 1, 0),
        (8, 24, 48, 40, 6, 6, 7, 7, 7, 7, 7, 6, 6, 3, 3, 1),
    )
    journeys = ProspectJourney.objects.filter(campaign=graph.campaign)
    actual = (
        journeys.count(),
        EvidenceObject.objects.filter(journey__campaign=graph.campaign).count(),
        GateResult.objects.filter(journey__campaign=graph.campaign).count(),
        ScoreComponent.objects.filter(journey__campaign=graph.campaign).count(),
        ChannelEndpoint.objects.filter(journey__campaign=graph.campaign).count(),
        PersonalizedPageVersion.objects.filter(journey__campaign=graph.campaign).count(),
        MessageVersion.objects.filter(journey__campaign=graph.campaign).count(),
        PolicyDecisionRecord.objects.filter(journey__campaign=graph.campaign).count(),
        DeliveryAttempt.objects.filter(journey__campaign=graph.campaign).count(),
        BudgetReservation.objects.filter(journey__campaign=graph.campaign).count(),
        FrequencyReservation.objects.filter(journey__campaign=graph.campaign).count(),
        FollowupSchedule.objects.filter(journey__campaign=graph.campaign).count(),
        EngagementEvent.objects.filter(journey__campaign=graph.campaign).count(),
        AutomationStopLatch.objects.filter(journey__campaign=graph.campaign).count(),
        Handoff.objects.filter(journey__campaign=graph.campaign).count(),
        SuppressionEntry.objects.filter(
            organization_id=graph.campaign.organization_id,
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=graph.campaign.scenario_id,
        ).count(),
    )
    if actual != expected_by_stage_count[applied_stage_count]:
        _reject(
            "JOURNEY_RECOVERY_DOMAIN_PROJECTION_MISMATCH",
            "domain rows are ahead of, behind, or outside the committed Stage prefix",
        )
    counters = _stage_counters(graph.campaign)
    expected_counters = (
        (0,) * len(_RECEIPT_COUNTER_FIELDS)
        if applied_stage_count == 0
        else _EXPECTED_STAGE_COUNTERS[tuple(JourneyStage)[applied_stage_count - 1]]
    )
    if tuple(counters[field] for field in _RECEIPT_COUNTER_FIELDS) != expected_counters:
        _reject(
            "JOURNEY_RECOVERY_COUNTER_PROJECTION_MISMATCH",
            "domain counters differ from the last committed Stage receipt",
        )


def _assert_discovery_projection(graph: _JourneyGraph) -> None:
    journeys = ProspectJourney.objects.filter(campaign=graph.campaign)
    if (
        journeys.count() != 8
        or EvidenceObject.objects.filter(journey__campaign=graph.campaign).count() != 24
        or GateResult.objects.filter(journey__campaign=graph.campaign).count() != 48
        or ScoreComponent.objects.filter(journey__campaign=graph.campaign).count() != 40
        or Handoff.objects.filter(journey__campaign=graph.campaign).count() != 1
        or journeys.filter(account_gate_status="PASS").count() != 6
        or journeys.filter(account_gate_status="FAIL").count() != 1
        or journeys.filter(account_gate_status="UNKNOWN").count() != 1
    ):
        _reject(
            "JOURNEY_RECOVERY_DISCOVERY_PROJECTION_MISMATCH",
            "the committed discovery projection is incomplete or drifted",
        )


def _assert_pending_delivery_projection(*, graph: _JourneyGraph) -> None:
    """Admit only the fixed sequential, idempotent delivery crash windows."""

    _assert_discovery_projection(graph)
    journeys = {
        item.normalized_account_key: item
        for item in ProspectJourney.objects.filter(campaign=graph.campaign)
    }
    send_keys = tuple(SINTERA_SLICE3_SEND_ACCOUNT_KEYS)
    if set(send_keys) - set(journeys):
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "one or more fixed delivery Journeys are absent",
        )

    endpoint_rows = list(ChannelEndpoint.objects.filter(journey__campaign=graph.campaign))
    page_rows = list(PersonalizedPageVersion.objects.filter(journey__campaign=graph.campaign))
    message_rows = list(MessageVersion.objects.filter(journey__campaign=graph.campaign))
    policy_rows = list(PolicyDecisionRecord.objects.filter(journey__campaign=graph.campaign))
    attempt_rows = list(DeliveryAttempt.objects.filter(journey__campaign=graph.campaign))

    def _one_per_journey(rows: list[Any], *, label: str) -> dict[uuid.UUID, Any]:
        values = {row.journey_id: row for row in rows}
        if len(values) != len(rows):
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                f"pending delivery has duplicate {label} rows",
            )
        return values

    endpoint_by_journey = _one_per_journey(endpoint_rows, label="endpoint")
    page_by_journey = _one_per_journey(page_rows, label="page")
    message_by_journey = _one_per_journey(message_rows, label="message")
    policy_by_journey = _one_per_journey(policy_rows, label="policy")
    attempt_by_journey = _one_per_journey(attempt_rows, label="attempt")
    prepared_sets = (
        set(endpoint_by_journey),
        set(page_by_journey),
        set(message_by_journey),
        set(policy_by_journey),
    )
    if len(set(map(frozenset, prepared_sets))) != 1:
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "endpoint/page/message/policy rows do not share one prepared prefix",
        )
    prepared_ids = prepared_sets[0]
    prepared_keys = tuple(key for key in send_keys if journeys[key].id in prepared_ids)
    if (
        prepared_ids != {journeys[key].id for key in prepared_keys}
        or prepared_keys != send_keys[: len(prepared_keys)]
        or len(attempt_by_journey) > len(prepared_keys)
        or len(prepared_keys) - len(attempt_by_journey) > 1
    ):
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "delivery preparation is not a contiguous fixed-account prefix",
        )
    attempt_keys = tuple(key for key in send_keys if journeys[key].id in attempt_by_journey)
    if (
        set(attempt_by_journey) != {journeys[key].id for key in attempt_keys}
        or attempt_keys != send_keys[: len(attempt_keys)]
    ):
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "delivery attempts are not a contiguous fixed-account prefix",
        )

    claimed_count = 0
    delivered_count = 0
    for index, key in enumerate(prepared_keys):
        journey = journeys[key]
        endpoint = endpoint_by_journey[journey.id]
        page = page_by_journey[journey.id]
        message = message_by_journey[journey.id]
        policy = policy_by_journey[journey.id]
        attempt = attempt_by_journey.get(journey.id)
        if (
            endpoint.status != "VALID"
            or endpoint.provider_scenario_ref != SINTERA_SLICE3_SCENARIO_ID
            or page.status != "READY"
            or page.public_access
            or message.status != "READY"
            or message.message_type != "INITIAL_OUTREACH"
            or message.page_version_id != page.id
            or policy.decision != "ALLOW"
            or policy.status != "ACTIVE"
            or journey.personalized_page_version_id != page.id
            or journey.latest_policy_decision_id != policy.id
            or journey.delivery_readiness != "READY"
        ):
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                "prepared delivery rows failed their immutable readiness fence",
            )
        if attempt is None:
            if index != len(prepared_keys) - 1 or journey.status != "DELIVERY_READY":
                _reject(
                    "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                    "only the final prepared account may lack its attempt",
                )
            continue
        if (
            attempt.channel_endpoint_id != endpoint.id
            or attempt.message_version_id != message.id
            or attempt.policy_decision_id != policy.id
            or attempt.action_version != 1
        ):
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                "attempt lineage differs from its prepared delivery",
            )
        is_last_attempt = index == len(attempt_keys) - 1
        if not is_last_attempt and attempt.status != DeliveryAttemptStatus.DELIVERED:
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                "only the last attempt may be unfinished",
            )
        if attempt.status == DeliveryAttemptStatus.PREPARED:
            if (
                not is_last_attempt
                or attempt.attempt_count != 0
                or attempt.authorization_fence
                or attempt.provider_delivery_ref
                or attempt.provider_receipt_ref
                or journey.status != "DELIVERY_READY"
            ):
                _reject(
                    "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                    "PREPARED attempt contains submitted or delivered evidence",
                )
        elif attempt.status in {
            DeliveryAttemptStatus.SUBMITTED,
            DeliveryAttemptStatus.UNKNOWN,
        }:
            claimed_count += 1
            if (
                not is_last_attempt
                or attempt.attempt_count < 1
                or not attempt.authorization_fence
                or journey.latest_delivery_attempt_id != attempt.id
                or journey.status != "DELIVERY_READY"
            ):
                _reject(
                    "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                    "submitted recovery attempt failed its authorization fence",
                )
        elif attempt.status == DeliveryAttemptStatus.DELIVERED:
            claimed_count += 1
            delivered_count += 1
            if (
                attempt.attempt_count < 1
                or not attempt.authorization_fence
                or not attempt.provider_delivery_ref
                or not attempt.provider_receipt_ref
                or journey.latest_delivery_attempt_id != attempt.id
                or journey.status != "SENT"
            ):
                _reject(
                    "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                    "delivered prefix attempt lacks its durable Provider receipt",
                )
        else:
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                "pending delivery contains a non-recoverable attempt status",
            )

    for key in send_keys[len(prepared_keys) :]:
        if journeys[key].status != "ELIGIBLE":
            _reject(
                "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
                "an unprepared delivery Journey advanced out of ELIGIBLE",
            )
    budgets = BudgetReservation.objects.filter(journey__campaign=graph.campaign)
    frequencies = FrequencyReservation.objects.filter(journey__campaign=graph.campaign)
    if (
        budgets.count() != claimed_count
        or frequencies.count() != claimed_count
        or budgets.exclude(status__in=["RESERVED", "COMMITTED"]).exists()
        or frequencies.exclude(status__in=["RESERVED", "COMMITTED"]).exists()
        or FollowupSchedule.objects.filter(journey__campaign=graph.campaign).exists()
        or EngagementEvent.objects.filter(journey__campaign=graph.campaign).exists()
        or AutomationStopLatch.objects.filter(journey__campaign=graph.campaign).exists()
        or SuppressionEntry.objects.filter(
            organization_id=graph.campaign.organization_id,
            scenario_id=graph.campaign.scenario_id,
        ).exists()
    ):
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "pending delivery contains later-stage or reservation drift",
        )
    expected_counters = (8, 6, 1, 1, delivered_count, 0, 0, 0)
    counters = _stage_counters(graph.campaign)
    if tuple(counters[field] for field in _RECEIPT_COUNTER_FIELDS) != expected_counters:
        _reject(
            "JOURNEY_RECOVERY_PENDING_DELIVERY_MISMATCH",
            "pending delivery counters do not match its durable attempt prefix",
        )


def _assert_pending_schedule_projection(*, graph: _JourneyGraph) -> None:
    """Admit a contiguous prefix of the six idempotent follow-up schedules."""

    schedules = list(
        FollowupSchedule.objects.filter(journey__campaign=graph.campaign).select_related("journey")
    )
    keys = tuple(sorted(schedule.journey.normalized_account_key for schedule in schedules))
    expected_prefix = tuple(SINTERA_SLICE3_SEND_ACCOUNT_KEYS)[: len(keys)]
    if not schedules:
        _assert_recovery_domain_projection(
            graph=graph,
            applied_stage_count=2,
            pending_stage=None,
        )
        return
    if schedules:
        # Compare every non-schedule projection to the fully committed delivery stage.
        if (
            keys != expected_prefix
            or len(keys) != len(set(keys))
            or any(
                schedule.status != "SCHEDULED"
                or schedule.completed_followups != 0
                or schedule.max_followups != 1
                for schedule in schedules
            )
        ):
            _reject(
                "JOURNEY_RECOVERY_PENDING_SCHEDULE_MISMATCH",
                "follow-up schedules are not a canonical contiguous prefix",
            )
        # Temporarily exclude schedules from the fixed projection comparison.
        expected_counts = {
            "channels": 6,
            "pages": 6,
            "messages": 6,
            "policies": 6,
            "attempts": 6,
            "events": 0,
            "latches": 0,
            "handoffs": 1,
        }
        actual_counts = {
            "channels": ChannelEndpoint.objects.filter(journey__campaign=graph.campaign).count(),
            "pages": PersonalizedPageVersion.objects.filter(
                journey__campaign=graph.campaign
            ).count(),
            "messages": MessageVersion.objects.filter(journey__campaign=graph.campaign).count(),
            "policies": PolicyDecisionRecord.objects.filter(
                journey__campaign=graph.campaign
            ).count(),
            "attempts": DeliveryAttempt.objects.filter(journey__campaign=graph.campaign).count(),
            "events": EngagementEvent.objects.filter(journey__campaign=graph.campaign).count(),
            "latches": AutomationStopLatch.objects.filter(journey__campaign=graph.campaign).count(),
            "handoffs": Handoff.objects.filter(journey__campaign=graph.campaign).count(),
        }
        if actual_counts != expected_counts:
            _reject(
                "JOURNEY_RECOVERY_PENDING_SCHEDULE_MISMATCH",
                "pending schedule projection drifted outside its bounded prefix",
            )
        counters = _stage_counters(graph.campaign)
        if tuple(counters[field] for field in _RECEIPT_COUNTER_FIELDS) != (
            8,
            6,
            1,
            1,
            6,
            0,
            0,
            0,
        ):
            _reject(
                "JOURNEY_RECOVERY_PENDING_SCHEDULE_MISMATCH",
                "pending schedule counters differ from the delivery receipt",
            )


@transaction.atomic
def validate_journey_recovery_prefix(*, team_run_id: uuid.UUID | str) -> int:
    """Validate the sole resumable Artifact -> Application -> Receipt prefix.

    The TeamRun deadline may already be expired, but every other runtime fence,
    immutable input hash, Artifact chain, application record, receipt lineage,
    and domain projection must still be current.  One additional accepted
    Artifact is allowed only for the immediately following, not-yet-applied
    stage.  The caller may renew the deadline only after this function returns.
    """

    graph, items = _load_graph_for_team_run(
        _uuid(team_run_id, field="team_run_id"),
        lock_runtime=True,
    )
    _assert_active_graph(graph, allow_expired_deadline=True)
    if (
        graph.team_run.deadline_at > timezone.now()
        or graph.team_run.outcome
        or graph.team_run.completed_at is not None
        or graph.team_run.result_refs
    ):
        _reject(
            "JOURNEY_RECOVERY_RUN_STATE_MISMATCH",
            "only an expired non-terminal TeamRun without final results is recoverable",
        )

    providers = build_sintera_slice3_provider_bundle()
    by_role = _work_items_by_role(
        graph,
        items,
        allow_expired_deadline=True,
    )
    raw_ledger = graph.team_run.usage.get(JOURNEY_STAGE_RECEIPTS_USAGE_KEY)
    ledger = (
        {"schema_version": JOURNEY_STAGE_LEDGER_SCHEMA_V1, "entries": []}
        if raw_ledger in (None, {})
        else _stage_ledger(graph.team_run)
    )
    entries = ledger["entries"]
    applied_stage_count = len(entries)
    if applied_stage_count < len(JourneyStage) and graph.team_run.child_workflow_run_id:
        _reject(
            "JOURNEY_RECOVERY_TEMPORAL_RUN_AHEAD",
            "Temporal run identity cannot precede the complete four-Stage prefix",
        )

    artifacts = list(
        AgentArtifact.objects.select_for_update()
        .select_related("work_item")
        .filter(team_run=graph.team_run)
        .order_by("work_item__priority", "created_at", "id")
    )
    applications = list(
        ArtifactApplication.objects.select_for_update().filter(artifact__team_run=graph.team_run)
    )
    if len(artifacts) not in {
        applied_stage_count,
        min(applied_stage_count + 1, len(JourneyAgentRole)),
    }:
        _reject(
            "JOURNEY_RECOVERY_ARTIFACT_PREFIX_MISMATCH",
            "Artifacts are not the committed prefix plus at most one next proposal",
        )
    if len(applications) != applied_stage_count:
        _reject(
            "JOURNEY_RECOVERY_APPLICATION_PREFIX_MISMATCH",
            "applications do not exactly match the committed Stage prefix",
        )

    admission_record = graph.team_run.usage.get(JOURNEY_ADMISSION_USAGE_KEY)
    admitted: JourneyRunInputV1 | None = None
    if admission_record is not None:
        admitted = _admitted_run_input(graph.team_run)
        _assert_run_input(
            admitted,
            graph,
            items,
            providers=providers,
            allow_expired_deadline=True,
        )
    elif artifacts or applications or entries:
        _reject(
            "JOURNEY_RECOVERY_ADMISSION_MISSING",
            "durable Journey evidence exists without its admission ledger",
        )

    role_order = tuple(JourneyAgentRole)
    stage_order = tuple(JourneyStage)
    artifact_by_role = {artifact.producer_role: artifact for artifact in artifacts}
    if len(artifact_by_role) != len(artifacts):
        _reject(
            "JOURNEY_RECOVERY_ARTIFACT_PREFIX_MISMATCH",
            "more than one Artifact was persisted for a Journey role",
        )
    for index, role in enumerate(role_order):
        item = by_role[role]
        artifact = artifact_by_role.get(role.value)
        if index < len(artifacts):
            if (
                artifact is None
                or artifact is not artifacts[index]
                or artifact.work_item_id != item.id
                or item.status != TeamWorkItemStatus.SUCCEEDED
                or item.attempt_count != 1
                or item.output_artifact_ids != [str(artifact.id)]
            ):
                _reject(
                    "JOURNEY_RECOVERY_ARTIFACT_PREFIX_MISMATCH",
                    "the persisted Artifact prefix is not canonical",
                )
            _validated_persisted_proposal(
                graph=graph,
                artifact=artifact,
                expected_role=role,
            )
        elif applied_stage_count == 0 and not artifacts:
            if (
                item.status not in {TeamWorkItemStatus.QUEUED, TeamWorkItemStatus.RUNNING}
                or item.attempt_count > 1
                or item.output_artifact_ids
            ):
                _reject(
                    "JOURNEY_RECOVERY_WORK_ITEM_PREFIX_MISMATCH",
                    "pre-admission WorkItems contain non-replayable evidence",
                )
        elif (
            item.status != TeamWorkItemStatus.QUEUED
            or item.attempt_count != 0
            or item.output_artifact_ids
        ):
            _reject(
                "JOURNEY_RECOVERY_WORK_ITEM_PREFIX_MISMATCH",
                "WorkItems after the Artifact prefix are not pristine",
            )

    previous_receipt_ref: str | None = None
    applied_artifact_ids: set[uuid.UUID] = set()
    for index, entry in enumerate(entries):
        stage = stage_order[index]
        role = role_order[index]
        artifact = artifacts[index]
        try:
            request = JourneyStageRequestV1.model_validate(entry.get("request"))
        except (AttributeError, ValueError) as exc:
            raise JourneyRuntimePersistenceConflict(
                "JOURNEY_STAGE_LEDGER_INVALID",
                "persisted Stage request is invalid",
            ) from exc
        if admitted is None:
            _reject(
                "JOURNEY_RECOVERY_ADMISSION_MISSING",
                "a committed Stage requires a persisted admission",
            )
        if (
            request.stage is not stage
            or artifact.producer_role != role.value
            or request.previous_receipt_ref != previous_receipt_ref
        ):
            _reject(
                "JOURNEY_RECOVERY_RECEIPT_LINEAGE_MISMATCH",
                "Stage request order or previous receipt lineage drifted",
            )
        _assert_stage_request(
            graph=graph,
            admitted=admitted,
            artifact=artifact,
            request=request,
        )
        receipt = _persisted_stage_receipt(
            graph=graph,
            artifact=artifact,
            request=request,
        )
        if receipt is None:
            _reject(
                "JOURNEY_RECOVERY_RECEIPT_PREFIX_INCOMPLETE",
                "committed Stage is missing its receipt",
            )
        previous_receipt_ref = receipt.receipt_ref
        applied_artifact_ids.add(artifact.id)

    if {application.artifact_id for application in applications} != applied_artifact_ids:
        _reject(
            "JOURNEY_RECOVERY_APPLICATION_PREFIX_MISMATCH",
            "applications point outside the committed Artifact prefix",
        )
    _assert_recovery_domain_projection(
        graph=graph,
        applied_stage_count=applied_stage_count,
        pending_stage=(
            stage_order[applied_stage_count]
            if len(artifacts) == applied_stage_count + 1 and applied_stage_count < len(stage_order)
            else None
        ),
    )
    return applied_stage_count


def _assert_stage_request(
    *,
    graph: _JourneyGraph,
    admitted: JourneyRunInputV1,
    artifact: AgentArtifact,
    request: JourneyStageRequestV1,
) -> None:
    expected_role = _STAGE_ROLES[request.stage]
    contract = _ROLE_CONTRACTS[expected_role]
    _validated_persisted_proposal(
        graph=graph,
        artifact=artifact,
        expected_role=expected_role,
    )
    expected_key = (
        "journey-stage:"
        + hashlib.sha256(
            f"{request.team_run_id}:{request.stage.value}:{artifact.content_hash}".encode()
        ).hexdigest()[:32]
    )
    if (
        request.organization_id != admitted.organization_id
        or request.team_id != admitted.team_id
        or request.runtime_binding_id != admitted.runtime_binding_id
        or request.team_run_id != admitted.team_run_id
        or request.activation_epoch != admitted.activation_epoch
        or request.binding_generation != admitted.binding_generation
        or request.scenario_id != admitted.scenario_id
        or request.campaign_ref != admitted.campaign_ref
        or request.artifact_ref != agent_artifact_ref(artifact.id)
        or request.artifact_content_hash != artifact.content_hash
        or request.idempotency_key != expected_key
        or artifact.organization_id != graph.organization.id
        or artifact.team_run_id != graph.team_run.id
        or artifact.producer_role != expected_role.value
        or artifact.artifact_type != contract.artifact_type.value
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
        or artifact.work_item.output_artifact_ids != [str(artifact.id)]
    ):
        _reject("JOURNEY_STAGE_REQUEST_MISMATCH", "stage request crossed its Artifact/run scope")
    ledger = _stage_ledger(graph.team_run)
    stage_order = tuple(JourneyStage)
    current_index = stage_order.index(request.stage)
    entries = ledger["entries"]
    existing_stage = [entry for entry in entries if entry.get("stage") == request.stage.value]
    if existing_stage:
        return
    if len(entries) != current_index:
        _reject("JOURNEY_STAGE_ORDER_MISMATCH", "stage execution order is incomplete")
    expected_previous = None if not entries else entries[-1].get("receipt", {}).get("receipt_ref")
    if request.previous_receipt_ref != expected_previous:
        _reject("JOURNEY_STAGE_RECEIPT_LINEAGE_MISMATCH", "previous receipt ref is incorrect")


def _stage_counters(campaign: AutopilotCampaign) -> dict[str, int]:
    journeys = ProspectJourney.objects.filter(campaign=campaign)
    initial_deliveries = DeliveryAttempt.objects.filter(
        journey__campaign=campaign,
        message_version__message_type="INITIAL_OUTREACH",
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    followup_deliveries = DeliveryAttempt.objects.filter(
        journey__campaign=campaign,
        message_version__message_type="FOLLOWUP_VALUE_POINT",
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    return {
        "journey_count": journeys.count(),
        "eligible_count": journeys.filter(account_gate_status="PASS").count(),
        "excluded_count": journeys.filter(account_gate_status="FAIL").count(),
        "review_count": journeys.filter(account_gate_status="UNKNOWN").count(),
        "delivery_count": initial_deliveries,
        "followup_count": followup_deliveries,
        "handoff_count": Handoff.objects.filter(
            journey__campaign=campaign,
            handoff_type__in=_SALES_HANDOFF_TYPES,
        ).count(),
        "suppression_count": SuppressionEntry.objects.filter(
            organization_id=campaign.organization_id,
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=campaign.scenario_id,
            status=SuppressionStatus.ACTIVE,
        ).count(),
    }


def _validate_replayed_result_document(
    *,
    graph: _JourneyGraph,
    stage: JourneyStage,
    result_document: dict[str, Any],
) -> None:
    counters = result_document.get("counters")
    values = result_document.get("values")
    expected_counters = dict(
        zip(_RECEIPT_COUNTER_FIELDS, _EXPECTED_STAGE_COUNTERS[stage], strict=True)
    )
    if counters != expected_counters or not isinstance(values, dict):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "persisted Stage projection drifted")
    if stage is JourneyStage.DISCOVER_AND_SCREEN:
        ids = values.get("journey_ids")
        model = ProspectJourney
        filters = {"campaign": graph.campaign}
        expected_count = 8
    elif stage is JourneyStage.PREPARE_AND_DELIVER:
        ids = values.get("initial_delivery_attempt_ids")
        model = DeliveryAttempt
        filters = {
            "journey__campaign": graph.campaign,
            "message_version__message_type": "INITIAL_OUTREACH",
            "status": DeliveryAttemptStatus.DELIVERED,
        }
        expected_count = 6
    elif stage is JourneyStage.SCHEDULE_FOLLOWUP:
        ids = values.get("followup_schedule_ids")
        model = FollowupSchedule
        filters = {"journey__campaign": graph.campaign}
        expected_count = 6
        if values.get("scheduled_count") != 6:
            _reject("JOURNEY_STAGE_LEDGER_INVALID", "follow-up schedule receipt drifted")
    else:
        ids = values.get("engagement_event_ids")
        model = EngagementEvent
        filters = {"journey__campaign": graph.campaign}
        expected_count = 6
        followup_id = _uuid(
            values.get("followup_delivery_attempt_id"),
            field="followup_delivery_attempt_id",
        )
        if (
            not DeliveryAttempt.objects.filter(
                id=followup_id,
                journey__campaign=graph.campaign,
                message_version__message_type="FOLLOWUP_VALUE_POINT",
                status=DeliveryAttemptStatus.DELIVERED,
            ).exists()
            or not isinstance(values.get("followup_decisions"), list)
            or len(values["followup_decisions"]) != 6
        ):
            _reject("JOURNEY_STAGE_LEDGER_INVALID", "engagement receipt drifted")
    if not isinstance(ids, list) or len(ids) != expected_count:
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "Stage result refs are malformed")
    typed_ids = [_uuid(value, field="stage_result_id") for value in ids]
    if (
        len(set(typed_ids)) != expected_count
        or model.objects.filter(
            id__in=typed_ids,
            **filters,
        ).count()
        != expected_count
    ):
        _reject("JOURNEY_STAGE_LEDGER_INVALID", "Stage result refs do not match PostgreSQL")


def _stage_result_document(
    *,
    graph: _JourneyGraph,
    stage: JourneyStage,
    result: (
        Slice3DiscoveryStageResult
        | Slice3DeliveryStageResult
        | Slice3FollowupScheduleStageResult
        | Slice3EngagementStageResult
    ),
) -> tuple[dict[str, Any], dict[str, int]]:
    counters = _stage_counters(graph.campaign)
    values: dict[str, Any]
    if stage is JourneyStage.DISCOVER_AND_SCREEN:
        if not isinstance(result, Slice3DiscoveryStageResult):
            _reject("JOURNEY_STAGE_RESULT_INVALID", "discovery returned the wrong result type")
        ids = tuple(str(value) for value in result.journey_ids)
        if (
            len(ids) != 8
            or (
                result.journey_count,
                result.eligible_count,
                result.excluded_count,
                result.review_count,
            )
            != (8, 6, 1, 1)
            or ProspectJourney.objects.filter(
                campaign=graph.campaign,
                id__in=result.journey_ids,
            ).count()
            != 8
            or counters
            != {
                "journey_count": 8,
                "eligible_count": 6,
                "excluded_count": 1,
                "review_count": 1,
                "delivery_count": 0,
                "followup_count": 0,
                "handoff_count": 0,
                "suppression_count": 0,
            }
        ):
            _reject("JOURNEY_DISCOVERY_RESULT_MISMATCH", "discovery DB result is not 8/6/1/1")
        values = {"journey_ids": ids}
    elif stage is JourneyStage.PREPARE_AND_DELIVER:
        if not isinstance(result, Slice3DeliveryStageResult):
            _reject("JOURNEY_STAGE_RESULT_INVALID", "delivery returned the wrong result type")
        ids = tuple(str(value) for value in result.initial_delivery_attempt_ids)
        if (
            len(ids) != 6
            or result.delivered_count != 6
            or DeliveryAttempt.objects.filter(
                journey__campaign=graph.campaign,
                id__in=result.initial_delivery_attempt_ids,
                message_version__message_type="INITIAL_OUTREACH",
                status=DeliveryAttemptStatus.DELIVERED,
            ).count()
            != 6
            or counters["delivery_count"] != 6
            or counters["followup_count"] != 0
        ):
            _reject("JOURNEY_DELIVERY_RESULT_MISMATCH", "delivery DB result is not six")
        values = {"initial_delivery_attempt_ids": ids}
    elif stage is JourneyStage.SCHEDULE_FOLLOWUP:
        if not isinstance(result, Slice3FollowupScheduleStageResult):
            _reject("JOURNEY_STAGE_RESULT_INVALID", "scheduling returned the wrong result type")
        ids = tuple(str(value) for value in result.followup_schedule_ids)
        if (
            len(ids) != 6
            or result.scheduled_count != 6
            or FollowupSchedule.objects.filter(
                journey__campaign=graph.campaign,
                id__in=result.followup_schedule_ids,
            ).count()
            != 6
            or counters["delivery_count"] != 6
            or counters["followup_count"] != 0
        ):
            _reject("JOURNEY_FOLLOWUP_SCHEDULE_MISMATCH", "six schedules are required")
        values = {"followup_schedule_ids": ids, "scheduled_count": result.scheduled_count}
    else:
        if not isinstance(result, Slice3EngagementStageResult):
            _reject("JOURNEY_STAGE_RESULT_INVALID", "engagement returned the wrong result type")
        event_ids = tuple(str(value) for value in result.engagement_event_ids)
        if (
            len(event_ids) != 6
            or EngagementEvent.objects.filter(
                journey__campaign=graph.campaign,
                id__in=result.engagement_event_ids,
            ).count()
            != 6
            or not DeliveryAttempt.objects.filter(
                journey__campaign=graph.campaign,
                id=result.followup_delivery_attempt_id,
                message_version__message_type="FOLLOWUP_VALUE_POINT",
                status=DeliveryAttemptStatus.DELIVERED,
            ).exists()
            or result.followup_delivery_count != 1
            or result.sales_handoff_count != 2
            or result.suppression_count != 1
            or counters["delivery_count"] != 6
            or counters["followup_count"] != 1
            or counters["handoff_count"] != 2
            or counters["suppression_count"] != 1
        ):
            _reject("JOURNEY_ENGAGEMENT_RESULT_MISMATCH", "engagement DB result is incomplete")
        values = {
            "engagement_event_ids": event_ids,
            "followup_delivery_attempt_id": str(result.followup_delivery_attempt_id),
            "followup_decisions": result.followup_decisions,
        }
    return (
        {
            "schema_version": "showra.growth.journey-stage-result.v1",
            "campaign_ref": campaign_ref(graph.campaign),
            "stage": stage.value,
            "values": values,
            "counters": counters,
        },
        counters,
    )


class DjangoJourneyRuntimePortV1:
    """Production Django implementation of the Journey runtime port."""

    def __init__(self, providers: Slice3ProviderBundle | None = None) -> None:
        self.providers = providers or build_sintera_slice3_provider_bundle()
        _provider_registry_hash(self.providers)
        self._provider_pool = TenantScenarioProviderPool[Slice3ProviderBundle](
            provider_scenario_ref=SINTERA_SLICE3_SCENARIO_ID,
            factory=lambda organization_id, scenario_id: build_sintera_slice3_provider_bundle(
                organization_id=organization_id,
                runtime_scenario_id=scenario_id,
            ),
            fixed_bundle=providers,
        )

    def _providers_for(
        self,
        *,
        organization_id: str,
        scenario_id: str,
        provider_scenario_ref: str,
    ) -> Slice3ProviderBundle:
        try:
            return self._provider_pool.resolve(
                organization_id=organization_id,
                scenario_id=scenario_id,
                provider_scenario_ref=provider_scenario_ref,
            )
        except SimulationProviderPoolError as exc:
            _reject(exc.code, str(exc))

    async def admit_run(self, run_input: JourneyRunInputV1) -> JourneyRunAdmissionV1:
        try:
            return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)
        except JourneyRuntimePersistenceConflict as exc:
            return JourneyRunAdmissionV1(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                scenario_id=run_input.scenario_id,
                campaign_ref=run_input.campaign_ref,
                admitted=False,
                reason_codes=(exc.reason_code,),
                provider_registry_hash=run_input.provider_registry_hash,
            )

    @transaction.atomic
    def _admit_run(self, run_input: JourneyRunInputV1) -> JourneyRunAdmissionV1:
        graph, items = _load_graph_for_team_run(
            _uuid(run_input.team_run_id, field="team_run_id"),
            lock_runtime=True,
        )
        _assert_active_graph(graph)
        _assert_run_input(run_input, graph, items, providers=self.providers)
        record = _admission_record(run_input)
        existing = graph.team_run.usage.get(JOURNEY_ADMISSION_USAGE_KEY)
        if existing is not None and existing != record:
            _reject("JOURNEY_ADMISSION_IDEMPOTENCY_CONFLICT", "TeamRun admission input drifted")
        usage = dict(graph.team_run.usage)
        usage[JOURNEY_ADMISSION_USAGE_KEY] = record
        existing_ledger = usage.get(JOURNEY_STAGE_RECEIPTS_USAGE_KEY)
        if existing_ledger in (None, {}):
            usage[JOURNEY_STAGE_RECEIPTS_USAGE_KEY] = {
                "schema_version": JOURNEY_STAGE_LEDGER_SCHEMA_V1,
                "entries": [],
            }
        elif (
            not isinstance(existing_ledger, dict)
            or existing_ledger.get("schema_version") != JOURNEY_STAGE_LEDGER_SCHEMA_V1
            or not isinstance(existing_ledger.get("entries"), list)
        ):
            _reject("JOURNEY_STAGE_LEDGER_INVALID", "stage receipt ledger is malformed")
        update_fields = ["usage", "updated_at"]
        graph.team_run.usage = usage
        if graph.team_run.status == TeamRunStatus.QUEUED:
            graph.team_run.status = TeamRunStatus.RUNNING
            graph.team_run.started_at = timezone.now()
            update_fields.extend(["status", "started_at"])
        graph.team_run.save(update_fields=update_fields)
        return JourneyRunAdmissionV1(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            admitted=True,
            reason_codes=(JOURNEY_RUN_ADMITTED_REASON_V1,),
            provider_registry_hash=run_input.provider_registry_hash,
        )

    async def persist_artifact(
        self,
        artifact: JourneyArtifactWriteV1,
    ) -> JourneyArtifactRefV1:
        return await sync_to_async(self._persist_artifact, thread_sensitive=True)(artifact)

    @transaction.atomic
    def _persist_artifact(self, artifact: JourneyArtifactWriteV1) -> JourneyArtifactRefV1:
        graph, items = _load_graph_for_team_run(
            _uuid(artifact.team_run_id, field="team_run_id"),
            lock_runtime=True,
        )
        _assert_active_graph(graph)
        admitted = _admitted_run_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        by_role = _work_items_by_role(graph, items, run_input=admitted)
        work_item_id = _uuid_ref(
            artifact.work_item_ref,
            prefix="team-work-item",
            field="work_item_ref",
        )
        work_item = by_role[artifact.producer_role]
        contract = _ROLE_CONTRACTS[artifact.producer_role]
        if (
            work_item.id != work_item_id
            or artifact.organization_id != admitted.organization_id
            or artifact.team_id != admitted.team_id
            or artifact.team_run_id != admitted.team_run_id
            or artifact.scenario_id != admitted.scenario_id
            or artifact.artifact_type is not contract.artifact_type
            or artifact.structured_output.proposed_action is not contract.stage
            or canonical_payload_hash(artifact.structured_output) != artifact.content_hash
            or artifact.structured_output.domain_write_count != 0
            or artifact.structured_output.provider_send_count != 0
            or artifact.structured_output.external_side_effect_count != 0
        ):
            _reject("JOURNEY_ARTIFACT_CONTRACT_MISMATCH", "Artifact role/hash boundary failed")
        expected_key = (
            "journey-artifact:"
            + hashlib.sha256(
                f"{artifact.team_run_id}:{artifact.producer_role.value}:{artifact.content_hash}".encode()
            ).hexdigest()[:32]
        )
        if artifact.idempotency_key != expected_key:
            _reject("JOURNEY_ARTIFACT_IDEMPOTENCY_INVALID", "Artifact key drifted")

        source_ids = [
            _uuid_ref(value, prefix="agent-artifact", field="source_artifact_refs")
            for value in artifact.source_artifact_refs
        ]
        if len(source_ids) != len(set(source_ids)):
            _reject("JOURNEY_ARTIFACT_SOURCE_DUPLICATE", "source Artifact refs are duplicated")
        sources = list(AgentArtifact.objects.select_related("work_item").filter(id__in=source_ids))
        sources_by_id = {source.id: source for source in sources}
        if len(sources_by_id) != len(source_ids):
            _reject("JOURNEY_ARTIFACT_SOURCE_MISSING", "one or more source Artifacts are absent")
        ordered_sources = [sources_by_id[source_id] for source_id in source_ids]
        if tuple(source.producer_role for source in ordered_sources) != tuple(
            role.value for role in contract.source_roles
        ):
            _reject("JOURNEY_ARTIFACT_SOURCE_ORDER_MISMATCH", "source role order is incomplete")
        for source, source_role in zip(ordered_sources, contract.source_roles, strict=True):
            source_contract = _ROLE_CONTRACTS[source_role]
            _validated_persisted_proposal(
                graph=graph,
                artifact=source,
                expected_role=source_role,
            )
            if (
                _validated_stage_application(
                    graph=graph,
                    artifact=source,
                    stage=source_contract.stage,
                )
                is None
            ):
                _reject("JOURNEY_ARTIFACT_SOURCE_SCOPE_MISMATCH", "source Artifact drifted")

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
                "JOURNEY_ARTIFACT_IDEMPOTENCY_CONFLICT",
                "one WorkItem cannot persist a different Artifact",
            )
        structured_payload = artifact.structured_output.model_dump(mode="json")
        expected_source_refs = [
            f"runtime-binding:{graph.binding.id}",
            f"team-run:{graph.team_run.id}",
            artifact.work_item_ref,
            *artifact.source_artifact_refs,
            artifact.structured_output.artifact_payload_ref,
        ]
        if existing is None:
            existing = AgentArtifact(
                organization=graph.organization,
                execution_mode=ExecutionMode.DRY_RUN,
                correlation_id=graph.team_run.correlation_id,
                simulation=True,
                scenario_id=graph.scenario.id,
                team_run=graph.team_run,
                work_item=work_item,
                producer_role=artifact.producer_role.value,
                artifact_type=artifact.artifact_type.value,
                schema_version=JOURNEY_ARTIFACT_SCHEMA_VERSION_V1,
                structured_payload=structured_payload,
                source_refs=expected_source_refs,
                evidence_refs=[],
                epistemic_classification=contract.epistemic_classification,
                model_snapshot=work_item.model_snapshot,
                prompt_version=work_item.prompt_version,
                toolset_version=work_item.toolset_version,
                policy_version=JOURNEY_RUNTIME_POLICY_VERSION_V1,
                status=AgentArtifactStatus.ACCEPTED,
                reason_codes=list(artifact.structured_output.reason_codes),
                content_hash=artifact.content_hash,
            )
            existing.full_clean()
            existing.save()
        elif (
            existing.organization_id != graph.organization.id
            or existing.team_run_id != graph.team_run.id
            or existing.work_item_id != work_item.id
            or existing.producer_role != artifact.producer_role.value
            or existing.schema_version != JOURNEY_ARTIFACT_SCHEMA_VERSION_V1
            or existing.structured_payload != structured_payload
            or existing.source_refs != expected_source_refs
            or existing.status != AgentArtifactStatus.ACCEPTED
        ):
            _reject("JOURNEY_ARTIFACT_IDEMPOTENCY_CONFLICT", "persisted Artifact drifted")
        artifact_id = str(existing.id)
        if work_item.status == TeamWorkItemStatus.SUCCEEDED:
            if work_item.output_artifact_ids != [artifact_id]:
                _reject("JOURNEY_WORK_ITEM_RESULT_CONFLICT", "WorkItem points elsewhere")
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
        _validated_persisted_proposal(
            graph=graph,
            artifact=existing,
            expected_role=artifact.producer_role,
        )
        return JourneyArtifactRefV1(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            artifact_ref=agent_artifact_ref(existing.id),
            producer_role=artifact.producer_role,
            artifact_type=artifact.artifact_type,
            source_artifact_refs=artifact.source_artifact_refs,
            content_hash=artifact.content_hash,
        )

    async def apply_stage(self, request: JourneyStageRequestV1) -> JourneyStageReceiptV1:
        existing = await sync_to_async(self._stage_preflight, thread_sensitive=True)(request)
        if existing is not None:
            return existing
        providers = self._providers_for(
            organization_id=request.organization_id,
            scenario_id=request.scenario_id,
            provider_scenario_ref=SINTERA_SLICE3_SCENARIO_ID,
        )
        before = providers.external_side_effect_count
        result = await sync_to_async(self._invoke_stage, thread_sensitive=True)(
            request,
            providers,
        )
        after = providers.external_side_effect_count
        if before != 0 or after != 0:
            _reject(
                "DRY_RUN_EXTERNAL_SIDE_EFFECT_DETECTED",
                "Journey Stage reported a customer-side effect",
            )
        return await sync_to_async(self._commit_stage, thread_sensitive=True)(request, result)

    @transaction.atomic
    def _stage_preflight(
        self,
        request: JourneyStageRequestV1,
    ) -> JourneyStageReceiptV1 | None:
        graph, items = _load_graph_for_team_run(
            _uuid(request.team_run_id, field="team_run_id"),
            lock_runtime=True,
        )
        _assert_active_graph(graph)
        admitted = _admitted_run_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        try:
            artifact = AgentArtifact.objects.select_related("work_item").get(
                pk=_uuid_ref(request.artifact_ref, prefix="agent-artifact", field="artifact_ref")
            )
        except AgentArtifact.DoesNotExist as exc:
            raise JourneyRuntimePersistenceConflict(
                "JOURNEY_STAGE_ARTIFACT_NOT_FOUND",
                "stage Artifact was not found",
            ) from exc
        _assert_stage_request(graph=graph, admitted=admitted, artifact=artifact, request=request)
        return _persisted_stage_receipt(
            graph=graph,
            artifact=artifact,
            request=request,
        )

    def _invoke_stage(
        self,
        request: JourneyStageRequestV1,
        providers: Slice3ProviderBundle,
    ) -> (
        Slice3DiscoveryStageResult
        | Slice3DeliveryStageResult
        | Slice3FollowupScheduleStageResult
        | Slice3EngagementStageResult
    ):
        organization_id = _uuid(request.organization_id, field="organization_id")
        campaign_id = _uuid_ref(request.campaign_ref, prefix="autopilot-campaign", field="campaign")
        kwargs = {
            "organization_id": organization_id,
            "campaign_id": campaign_id,
            "providers": providers,
        }
        if request.stage is JourneyStage.DISCOVER_AND_SCREEN:
            return discover_and_screen_sintera_slice3(**kwargs)
        if request.stage is JourneyStage.PREPARE_AND_DELIVER:
            return prepare_and_deliver_sintera_slice3(**kwargs)
        if request.stage is JourneyStage.SCHEDULE_FOLLOWUP:
            return schedule_sintera_slice3_followups(**kwargs)
        # The simulation provider deliberately keeps endpoint validation in
        # process memory.  A durable Temporal activity may resume on a fresh
        # Worker after the initial-delivery stage, so rebuild that provider
        # precondition from the frozen, already admitted fixture before the
        # follow-up application service prepares a new delivery.
        for fixture_account in providers.fixture.accounts:
            providers.channel.validate(fixture_account.endpoint)
        return apply_events_and_followup_sintera_slice3(**kwargs)

    @transaction.atomic
    def _commit_stage(
        self,
        request: JourneyStageRequestV1,
        result: (
            Slice3DiscoveryStageResult
            | Slice3DeliveryStageResult
            | Slice3FollowupScheduleStageResult
            | Slice3EngagementStageResult
        ),
    ) -> JourneyStageReceiptV1:
        graph, items = _load_graph_for_team_run(
            _uuid(request.team_run_id, field="team_run_id"),
            lock_runtime=True,
        )
        _assert_active_graph(graph)
        admitted = _admitted_run_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        try:
            artifact = AgentArtifact.objects.select_related("work_item").get(
                pk=_uuid_ref(request.artifact_ref, prefix="agent-artifact", field="artifact_ref")
            )
        except AgentArtifact.DoesNotExist as exc:
            raise JourneyRuntimePersistenceConflict(
                "JOURNEY_STAGE_ARTIFACT_NOT_FOUND",
                "stage Artifact was not found",
            ) from exc
        _assert_stage_request(graph=graph, admitted=admitted, artifact=artifact, request=request)
        existing = _persisted_stage_receipt(
            graph=graph,
            artifact=artifact,
            request=request,
        )
        if existing is not None:
            return existing
        result_document, counters = _stage_result_document(
            graph=graph,
            stage=request.stage,
            result=result,
        )
        request_payload = request.model_dump(mode="json")
        request_hash = canonical_payload_hash(request_payload)
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        receipt = JourneyStageReceiptV1(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            scenario_id=request.scenario_id,
            campaign_ref=request.campaign_ref,
            stage=request.stage,
            receipt_ref=f"journey-stage-receipt:{request.stage.value.lower()}:{digest}",
            result_set_ref=f"journey-stage-result:{request.stage.value.lower()}:{digest}",
            result_set_hash=_canonical_hash(result_document),
            reason_codes=(f"{request.stage.value}_APPLIED",),
            external_side_effect_count=0,
            **counters,
        )
        application = ArtifactApplication(
            organization=graph.organization,
            execution_mode=ExecutionMode.DRY_RUN,
            correlation_id=graph.team_run.correlation_id,
            simulation=True,
            scenario_id=graph.scenario.id,
            artifact=artifact,
            application_type=_application_type(request.stage),
            target_entity_type="AUTOPILOT_CAMPAIGN",
            target_entity_id=graph.campaign.id,
            target_version=graph.campaign.version,
            application_service_version=JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V1,
            policy_version=JOURNEY_RUNTIME_POLICY_VERSION_V1,
        )
        application.full_clean()
        application.save()
        ledger = _stage_ledger(graph.team_run)
        ledger["entries"].append(
            {
                "stage": request.stage.value,
                "idempotency_key": request.idempotency_key,
                "request_hash": request_hash,
                "request": request_payload,
                "result_document": result_document,
                "receipt": receipt.model_dump(mode="json"),
            }
        )
        usage = dict(graph.team_run.usage)
        usage[JOURNEY_STAGE_RECEIPTS_USAGE_KEY] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt
