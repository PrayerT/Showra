"""PostgreSQL adapter for GrowthProgram-owned Journey TeamRun contract v2."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from typing import Any

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GraduationDecision,
    GraduationDecisionType,
    GrowthProgram,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from experiments.program_campaign_fingerprints import (
    GrowthProgramParentFingerprintInput,
    ProgramCampaignRequestFingerprintInput,
)
from journeys.models import (
    DeliveryAttempt,
    DeliveryAttemptStatus,
    EngagementEvent,
    FollowupSchedule,
    Handoff,
    HandoffType,
    ProspectJourney,
    SuppressionEntry,
    SuppressionStatus,
)
from journeys.policies import POLICY_RULE_VERSION, READINESS_RULE_VERSION
from journeys.preparation_services import CLAIM_AUDIT_VERSION, PREPARATION_SCHEMA_VERSION
from journeys.slice3_scenario import (
    SINTERA_SLICE3_POLICY_VERSION,
    Slice3DeliveryStageResult,
    Slice3DiscoveryStageResult,
    Slice3EngagementStageResult,
    Slice3FollowupScheduleStageResult,
)
from journeys.slice4_program_scenario import (
    Slice4ProgramProviderBundle,
    apply_events_and_followup_sintera_slice4_program,
    build_sintera_slice4_program_provider_bundle,
    discover_and_screen_sintera_slice4_program,
    prepare_and_deliver_sintera_slice4_program,
    schedule_sintera_slice4_program_followups,
)
from organizations.models import OrganizationStatus, OrganizationType
from portfolio.contracts import canonical_sha256
from portfolio.models import (
    ProductMarketHypothesisStatus,
    SimulationScenarioStatus,
)
from providers.program_fixture_contract import (
    PROGRAM_ACCOUNT_BATCH_REF_V1,
    PROGRAM_PROVIDER_SCENARIO_REF_V1,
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
    MemoryRecord,
    MemoryRecordStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from team_runtime.program_journey_services import PROGRAM_JOURNEY_RUN_SCHEMA_VERSION_V2
from team_runtime.program_memory_services import (
    PROGRAM_MEMORY_SCOPE_TYPE,
    PROGRAM_PLAYBOOK_MEMORY_TYPE,
    ProgramMemoryError,
    verified_program_memory_hash,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1, JOURNEY_ROLE_BUNDLE_VERSION_V1

from .company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from .journey_contracts import (
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyRunLimitsV1,
    JourneyStage,
    JourneyWorkItemRefsV1,
    canonical_payload_hash,
)
from .journey_contracts_v2 import (
    ProgramJourneyArtifactRefV2,
    ProgramJourneyArtifactWriteV2,
    ProgramJourneyRunAdmissionV2,
    ProgramJourneyRunInputV2,
    ProgramJourneyStageReceiptV2,
    ProgramJourneyStageRequestV2,
)
from .journey_django_port import (
    JourneyRuntimePersistenceConflict,
    _account_batch_document,
    _canonical_hash,
    _mandate_content_hash,
    _provider_registry_hash,
    _raw_hash,
    agent_artifact_ref,
    campaign_ref,
    hypothesis_ref,
    product_snapshot_ref,
    team_work_item_ref,
)
from .journey_names import (
    PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    PROGRAM_ENGAGEMENT_AGENT_V2,
    PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
)
from .simulation_provider_pool import (
    SimulationProviderPoolError,
    TenantScenarioProviderPool,
)

PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2 = "program-journey-runtime-admission.v2"
PROGRAM_JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V2 = "program-journey-stage-application.v2"
PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2 = "program_journey_runtime_admission_v2"
PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2 = "program_journey_stage_receipts_v2"
PROGRAM_JOURNEY_ADMISSION_SCHEMA_V2 = "showra.growth.program-journey-admission-ledger.v2"
PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2 = "showra.growth.program-journey-stage-ledger.v2"
PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2 = "showra.growth.journey-agent-proposal.v1"
PROGRAM_JOURNEY_RUN_ADMITTED_REASON_V2 = "PROGRAM_JOURNEY_RUN_ADMITTED"
_PROGRAM_RECEIPT_COUNTER_FIELDS_V2 = (
    "journey_count",
    "eligible_count",
    "excluded_count",
    "review_count",
    "delivery_count",
    "followup_count",
    "handoff_count",
    "suppression_count",
)
_PROGRAM_EXPECTED_STAGE_COUNTERS_V2 = {
    JourneyStage.DISCOVER_AND_SCREEN: (8, 6, 1, 1, 0, 0, 0, 0),
    JourneyStage.PREPARE_AND_DELIVER: (8, 6, 1, 1, 6, 0, 0, 0),
    JourneyStage.SCHEDULE_FOLLOWUP: (8, 6, 1, 1, 6, 0, 0, 0),
    JourneyStage.APPLY_EVENTS_AND_FOLLOWUP: (8, 6, 1, 1, 6, 1, 2, 1),
}
_PROGRAM_SALES_HANDOFF_TYPES_V2 = (
    HandoffType.REPLY,
    HandoffType.INQUIRY,
    HandoffType.SAMPLE_REQUEST,
    HandoffType.SALES_OPPORTUNITY,
)


@dataclass(frozen=True, slots=True)
class _RoleContractV2:
    artifact_type: JourneyArtifactType
    stage: JourneyStage
    source_roles: tuple[JourneyAgentRole, ...]
    work_type: str
    agent_definition_version: str
    epistemic_classification: str


_ROLE_CONTRACTS_V2 = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: _RoleContractV2(
        JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        JourneyStage.DISCOVER_AND_SCREEN,
        (),
        "DISCOVER_AND_SCREEN_PROGRAM_ACCOUNTS",
        PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
        EpistemicClassification.SUPPORTED_INFERENCE,
    ),
    JourneyAgentRole.CONTENT_SPECIALIST: _RoleContractV2(
        JourneyArtifactType.CONTENT_PLAN,
        JourneyStage.PREPARE_AND_DELIVER,
        (JourneyAgentRole.ACCOUNT_RESEARCHER,),
        "PREPARE_PROGRAM_PAGE_MESSAGE_AND_DELIVERY",
        PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
        EpistemicClassification.HYPOTHESIS,
    ),
    JourneyAgentRole.EXPERIMENT_MANAGER: _RoleContractV2(
        JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
        JourneyStage.SCHEDULE_FOLLOWUP,
        (JourneyAgentRole.ACCOUNT_RESEARCHER, JourneyAgentRole.CONTENT_SPECIALIST),
        "SCHEDULE_PROGRAM_BOUNDED_FOLLOWUP",
        PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
        EpistemicClassification.SUPPORTED_INFERENCE,
    ),
    JourneyAgentRole.ENGAGEMENT_AGENT: _RoleContractV2(
        JourneyArtifactType.ENGAGEMENT_PLAN,
        JourneyStage.APPLY_EVENTS_AND_FOLLOWUP,
        (
            JourneyAgentRole.ACCOUNT_RESEARCHER,
            JourneyAgentRole.CONTENT_SPECIALIST,
            JourneyAgentRole.EXPERIMENT_MANAGER,
        ),
        "APPLY_PROGRAM_EVENTS_AND_FOLLOWUP",
        PROGRAM_ENGAGEMENT_AGENT_V2,
        EpistemicClassification.SUPPORTED_INFERENCE,
    ),
}
_STAGE_ROLES_V2 = {contract.stage: role for role, contract in _ROLE_CONTRACTS_V2.items()}


@dataclass(frozen=True, slots=True)
class _ProgramJourneyGraph:
    binding: TeamRuntimeBinding
    team_run: TeamRun
    campaign: AutopilotCampaign
    program: GrowthProgram
    decision: GraduationDecision
    memory: MemoryRecord

    @property
    def organization(self):
        return self.campaign.organization

    @property
    def team(self):
        return self.campaign.team

    @property
    def mandate(self):
        return self.campaign.mandate

    @property
    def scenario(self):
        return self.campaign.scenario


def _reject(reason_code: str, message: str) -> None:
    raise JourneyRuntimePersistenceConflict(reason_code, message)


def _uuid(value: Any, *, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (AttributeError, TypeError, ValueError) as exc:
        raise JourneyRuntimePersistenceConflict(
            "PROGRAM_JOURNEY_REF_INVALID",
            f"{field} is not a UUID",
        ) from exc


def _uuid_ref(value: str, *, prefix: str, field: str) -> uuid.UUID:
    marker = f"{prefix}:"
    if not value.startswith(marker):
        _reject("PROGRAM_JOURNEY_REF_INVALID", f"{field} must use {marker}")
    body = value.removeprefix(marker)
    if ":v" in body:
        body = body.rsplit(":v", 1)[0]
    return _uuid(body, field=field)


def growth_program_ref(program: GrowthProgram) -> str:
    return f"growth-program:{program.id}:v{program.version}"


def _workflow_id(graph: _ProgramJourneyGraph) -> str:
    return (
        f"showra-growth-program-journey:{graph.team.id}:"
        f"epoch-{graph.campaign.activation_epoch}:campaign-{graph.campaign.id}:v2"
    )


def _campaign_memory_id(campaign: AutopilotCampaign) -> uuid.UUID:
    value = campaign.statistics.get("program_memory_ref")
    if not isinstance(value, str):
        _reject("PROGRAM_JOURNEY_MEMORY_PIN_MISSING", "Campaign has no pinned Program memory")
    return _uuid_ref(value, prefix="memory-record", field="program_memory_ref")


def _assert_pinned_program_memory(graph: _ProgramJourneyGraph) -> str:
    memory = graph.memory
    campaign = graph.campaign
    program = graph.program
    statistics = campaign.statistics
    expected_ref = f"memory-record:{memory.id}:v{memory.version}"
    expected_expiry = memory.expires_at.isoformat() if memory.expires_at is not None else None
    try:
        verified_hash = verified_program_memory_hash(memory)
    except ProgramMemoryError as exc:
        _reject("PROGRAM_JOURNEY_MEMORY_HASH_MISMATCH", exc.reason_code)
    authority = memory.structured_value.get("authority_boundary")
    if (
        statistics.get("program_memory_ref") != expected_ref
        or statistics.get("program_memory_content_hash") != verified_hash
        or statistics.get("program_memory_version") != memory.version
        or statistics.get("program_memory_expires_at") != expected_expiry
        or statistics.get("program_memory_authority") != "CONTEXT_ONLY"
        or memory.status != MemoryRecordStatus.ACTIVE
        or memory.organization_id != program.organization_id
        or memory.team_id != program.team_id
        or memory.execution_mode != program.execution_mode
        or memory.simulation != program.simulation
        or memory.scenario_id != program.scenario_id
        or memory.correlation_id != program.correlation_id
        or memory.scope_type != PROGRAM_MEMORY_SCOPE_TYPE
        or memory.scope_id != program.id
        or memory.memory_type != PROGRAM_PLAYBOOK_MEMORY_TYPE
        or memory.expires_at is None
        or memory.valid_from > campaign.started_at
        or memory.expires_at <= campaign.started_at
        or authority
        != {
            "can_inform_strategy": True,
            "can_authorize_delivery": False,
            "can_override_suppression": False,
            "can_expand_budget_or_region": False,
        }
    ):
        _reject(
            "PROGRAM_JOURNEY_MEMORY_FENCE_MISMATCH",
            "Campaign-pinned context memory drifted or attempted to grant authority",
        )
    return verified_hash


def _graduation_decision_id(program: GrowthProgram) -> uuid.UUID:
    value = program.validated_playbook.get("graduation_decision_ref")
    return _uuid_ref(value, prefix="graduation-decision", field="graduation_decision_ref")


def _verify_hashed_document(value: Any, *, field: str) -> None:
    if not isinstance(value, dict) or not value:
        _reject("PROGRAM_JOURNEY_FINGERPRINT_MISMATCH", f"{field} is empty")
    payload = dict(value)
    declared = payload.pop("content_hash", None)
    if not isinstance(declared, str) or declared != canonical_sha256(payload):
        _reject("PROGRAM_JOURNEY_FINGERPRINT_MISMATCH", f"{field} hash drifted")


def _parent_fingerprint(graph: _ProgramJourneyGraph) -> str:
    program = graph.program
    source = program.source_experiment
    hypothesis = program.hypothesis
    scenario = graph.scenario
    if scenario is None:
        _reject("PROGRAM_JOURNEY_SCENARIO_MISSING", "Program has no Scenario")
    _verify_hashed_document(program.validated_playbook, field="validated_playbook")
    _verify_hashed_document(program.revalidation_rules, field="revalidation_rules")
    return GrowthProgramParentFingerprintInput(
        organization_id=str(program.organization_id),
        team_id=str(program.team_id),
        execution_mode=program.execution_mode,
        simulation=program.simulation,
        scenario_id=str(program.scenario_id),
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        correlation_id=str(program.correlation_id),
        growth_program_id=str(program.id),
        growth_program_version=program.version,
        mandate_id=str(program.mandate_id),
        mandate_version=program.mandate_version,
        source_experiment_id=str(source.id),
        source_experiment_version=source.version,
        source_experiment_request_fingerprint=source.request_fingerprint,
        graduation_decision_id=str(graph.decision.id),
        graduation_decision_version=graph.decision.decision_version,
        graduation_policy_input_hash=graph.decision.policy_input_hash,
        graduation_policy_output_hash=graph.decision.policy_output_hash,
        hypothesis_id=str(hypothesis.id),
        hypothesis_version=hypothesis.version,
        hypothesis_content_hash=hypothesis.content_hash,
        product_snapshot_id=str(program.product_snapshot_id),
        product_snapshot_content_hash=program.product_snapshot.content_hash,
        runtime_binding_id=str(program.runtime_binding_id),
        activation_epoch=program.activation_epoch,
        binding_generation=program.binding_generation,
        validated_playbook_content_hash=str(program.validated_playbook.get("content_hash")),
        revalidation_rules_content_hash=str(program.revalidation_rules.get("content_hash")),
        program_budget_cap=program.program_budget_cap,
        daily_delivery_limit=program.daily_delivery_limit,
        max_active_campaigns=program.max_active_campaigns,
        started_at=program.started_at,
    ).fingerprint()


def _campaign_fingerprint(graph: _ProgramJourneyGraph, parent_fingerprint: str) -> str:
    campaign = graph.campaign
    scenario = graph.scenario
    if scenario is None or campaign.started_at is None:
        _reject("PROGRAM_JOURNEY_CAMPAIGN_CLOCK_MISSING", "Campaign checkpoint is missing")
    return ProgramCampaignRequestFingerprintInput(
        parent_fingerprint=parent_fingerprint,
        organization_id=str(campaign.organization_id),
        team_id=str(campaign.team_id),
        runtime_binding_id=str(campaign.runtime_binding_id),
        activation_epoch=campaign.activation_epoch,
        binding_generation=campaign.binding_generation,
        scenario_id=str(campaign.scenario_id),
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        mandate_id=str(campaign.mandate_id),
        mandate_version=campaign.mandate_version,
        growth_program_id=str(campaign.growth_program_id),
        hypothesis_id=str(campaign.hypothesis_id),
        product_snapshot_id=str(campaign.product_snapshot_id),
        program_memory_ref=campaign.statistics["program_memory_ref"],
        program_memory_content_hash=campaign.statistics["program_memory_content_hash"],
        program_memory_version=campaign.statistics["program_memory_version"],
        program_memory_expires_at=graph.memory.expires_at,
        provider_scenario_ref=campaign.statistics["provider_scenario_ref"],
        account_batch_ref=campaign.statistics["account_batch_ref"],
        account_batch_hash=campaign.statistics["account_batch_hash"],
        operation_key=campaign.operation_key,
        campaign_version=campaign.version,
        batch_ordinal=campaign.batch_ordinal,
        execution_plan=campaign.execution_plan,
        target_count=campaign.target_count,
        campaign_budget_cap=campaign.budget_cap,
        decision_at=campaign.started_at,
    ).fingerprint()


def _load_graph(
    team_run_id: uuid.UUID, *, lock_runtime: bool
) -> tuple[_ProgramJourneyGraph, list[TeamWorkItem]]:
    try:
        initial_run = TeamRun.objects.only("runtime_binding_id").get(id=team_run_id)
        binding_query = (
            TeamRuntimeBinding.objects.select_for_update()
            if lock_runtime
            else TeamRuntimeBinding.objects
        )
        binding = binding_query.get(id=initial_run.runtime_binding_id)
        run_query = TeamRun.objects.select_for_update() if lock_runtime else TeamRun.objects
        team_run = run_query.get(id=team_run_id, runtime_binding_id=binding.id)
        item_query = (
            TeamWorkItem.objects.select_for_update() if lock_runtime else TeamWorkItem.objects
        )
        items = list(item_query.filter(team_run=team_run).order_by("priority"))
        campaign_ids = {item.subject_id for item in items}
        if len(items) != 4 or len(campaign_ids) != 1:
            _reject(
                "PROGRAM_JOURNEY_WORK_ITEM_SET_MISMATCH", "four WorkItems must pin one Campaign"
            )
        campaign_query = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            if lock_runtime
            else AutopilotCampaign.objects
        )
        campaign = campaign_query.select_related(
            "organization",
            "team",
            "mandate",
            "scenario",
        ).get(id=next(iter(campaign_ids)))
        if campaign.growth_program_id is None or campaign.experiment_id is not None:
            _reject("PROGRAM_JOURNEY_PARENT_MISMATCH", "Campaign is not Program-owned")
        program_query = (
            GrowthProgram.objects.select_for_update(of=("self",))
            if lock_runtime
            else GrowthProgram.objects
        )
        program = program_query.select_related(
            "source_experiment",
            "hypothesis",
            "product_snapshot__portfolio_snapshot",
        ).get(id=campaign.growth_program_id)
        decision = GraduationDecision.objects.get(
            id=_graduation_decision_id(program),
            experiment_id=program.source_experiment_id,
        )
        memory_query = (
            MemoryRecord.objects.select_for_update() if lock_runtime else MemoryRecord.objects
        )
        memory = memory_query.get(
            id=_campaign_memory_id(campaign),
            version=campaign.statistics.get("program_memory_version"),
        )
    except (
        TeamRun.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        AutopilotCampaign.DoesNotExist,
        GrowthProgram.DoesNotExist,
        GraduationDecision.DoesNotExist,
        MemoryRecord.DoesNotExist,
    ) as exc:
        raise JourneyRuntimePersistenceConflict(
            "PROGRAM_JOURNEY_SCOPE_NOT_FOUND",
            "one or more Program Journey refs were not found",
        ) from exc
    return _ProgramJourneyGraph(binding, team_run, campaign, program, decision, memory), items


def _assert_active_graph(
    graph: _ProgramJourneyGraph,
    *,
    allow_expired_deadline: bool = False,
) -> tuple[str, str]:
    now = timezone.now()
    campaign = graph.campaign
    program = graph.program
    source = program.source_experiment
    hypothesis = program.hypothesis
    product = program.product_snapshot
    scenario = graph.scenario
    if (
        graph.organization.status != OrganizationStatus.ACTIVE
        or graph.organization.type != OrganizationType.SUPPLIER
    ):
        _reject("ORGANIZATION_NOT_ACTIVE_SUPPLIER", "organization is not an active supplier")
    if (
        graph.team.status != TeamStatus.ACTIVE
        or graph.team.active_runtime_binding_id != graph.binding.id
        or graph.team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V1
    ):
        _reject("TEAM_RUNTIME_INACTIVE", "team does not own the current binding")
    if (
        graph.mandate.status != MandateStatus.ACTIVE
        or graph.mandate.version != campaign.mandate_version
        or graph.mandate.effective_from > now
        or (graph.mandate.expires_at is not None and graph.mandate.expires_at <= now)
    ):
        _reject("MANDATE_FENCE_MISMATCH", "Mandate is not current and ACTIVE")
    if (
        graph.binding.organization_id != campaign.organization_id
        or graph.binding.team_id != campaign.team_id
        or graph.binding.mandate_id != campaign.mandate_id
        or graph.binding.mandate_version != campaign.mandate_version
        or graph.binding.execution_mode != ExecutionMode.DRY_RUN
        or graph.binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not graph.binding.simulation
        or graph.binding.scenario_id != campaign.scenario_id
        or graph.binding.scenario_version != scenario.version
        or graph.binding.scenario_content_hash != scenario.content_hash
        or graph.binding.task_queue != COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
        or graph.binding.desired_state != RuntimeDesiredState.RUNNING
        or graph.binding.observed_state
        not in {RuntimeObservedState.STARTING, RuntimeObservedState.RUNNING}
    ):
        _reject("RUNTIME_BINDING_FENCE_MISMATCH", "binding is paused or drifted")
    if (
        scenario is None
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or scenario.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or scenario.expected_product_count != 50
    ):
        _reject("SCENARIO_NOT_ACTIVE", "Scenario is not active DRY_RUN")
    if (
        campaign.status != AutopilotCampaignStatus.RUNNING
        or campaign.execution_mode != ExecutionMode.DRY_RUN
        or not campaign.simulation
        or campaign.growth_program_id != program.id
        or campaign.experiment_id is not None
        or campaign.hypothesis_id != hypothesis.id
        or campaign.product_snapshot_id != product.id
        or campaign.runtime_binding_id != graph.binding.id
        or campaign.activation_epoch != graph.binding.activation_epoch
        or campaign.binding_generation != graph.binding.generation
        or campaign.started_at is None
        or campaign.started_at != program.started_at
        or campaign.target_count < 8
        or campaign.budget_cap > program.program_budget_cap
        or campaign.execution_plan.get("channel") != hypothesis.preferred_channel
    ):
        _reject("PROGRAM_CAMPAIGN_FENCE_MISMATCH", "Campaign is no longer runnable")
    _assert_pinned_program_memory(graph)
    if (
        program.status
        not in {
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        }
        or source.status != MarketExperimentStatus.PROMOTED
        or hypothesis.status != ProductMarketHypothesisStatus.VALIDATED
        or graph.decision.decision != GraduationDecisionType.PROMOTE
        or graph.decision.experiment_id != source.id
        or graph.decision.organization_id != program.organization_id
        or graph.decision.execution_mode != program.execution_mode
        or graph.decision.scenario_id != program.scenario_id
        or graph.decision.mandate_id != program.mandate_id
        or graph.decision.mandate_version != program.mandate_version
        or graph.decision.hypothesis_id != program.hypothesis_id
        or program.organization_id != campaign.organization_id
        or program.team_id != campaign.team_id
        or program.mandate_id != campaign.mandate_id
        or program.mandate_version != campaign.mandate_version
        or program.execution_mode != campaign.execution_mode
        or program.scenario_id != campaign.scenario_id
        or program.correlation_id != campaign.correlation_id
        or program.runtime_binding_id != campaign.runtime_binding_id
        or program.activation_epoch != campaign.activation_epoch
        or program.binding_generation != campaign.binding_generation
        or source.organization_id != program.organization_id
        or source.execution_mode != program.execution_mode
        or source.scenario_id != program.scenario_id
        or source.team_id != program.team_id
        or source.mandate_id != program.mandate_id
        or source.mandate_version != program.mandate_version
        or source.hypothesis_id != program.hypothesis_id
        or source.product_snapshot_id != program.product_snapshot_id
        or source.runtime_binding_id != program.runtime_binding_id
        or hypothesis.organization_id != program.organization_id
        or hypothesis.team_id != program.team_id
        or hypothesis.mandate_id != program.mandate_id
        or hypothesis.mandate_version != program.mandate_version
        or hypothesis.product_snapshot_id != program.product_snapshot_id
        or product.organization_id != program.organization_id
        or product.scenario_id != program.scenario_id
    ):
        _reject("GROWTH_PROGRAM_FENCE_MISMATCH", "Program lineage is no longer valid")
    expected_playbook = {
        "graduation_decision_ref": f"graduation-decision:{graph.decision.id}",
        "graduation_decision_version": graph.decision.decision_version,
        "graduation_policy_input_hash": graph.decision.policy_input_hash,
        "graduation_policy_output_hash": graph.decision.policy_output_hash,
        "mandate_ref": f"growth-mandate:{graph.mandate.id}:v{graph.mandate.version}",
        "hypothesis_ref": hypothesis_ref(hypothesis),
        "product_snapshot_content_hash": product.content_hash,
    }
    if any(
        program.validated_playbook.get(key) != value for key, value in expected_playbook.items()
    ):
        _reject("PROGRAM_JOURNEY_PLAYBOOK_MISMATCH", "validated playbook lineage drifted")
    parent_fingerprint = _parent_fingerprint(graph)
    campaign_fingerprint = _campaign_fingerprint(graph, parent_fingerprint)
    if (
        campaign.statistics.get("parent_ref") != growth_program_ref(program)
        or campaign.statistics.get("parent_fingerprint") != parent_fingerprint
        or campaign.request_fingerprint != campaign_fingerprint
    ):
        _reject("PROGRAM_JOURNEY_FINGERPRINT_MISMATCH", "parent or Campaign hash drifted")
    usage = graph.team_run.usage
    if (
        graph.team_run.organization_id != campaign.organization_id
        or graph.team_run.team_id != campaign.team_id
        or graph.team_run.runtime_binding_id != graph.binding.id
        or graph.team_run.mandate_id != campaign.mandate_id
        or graph.team_run.mandate_version != campaign.mandate_version
        or graph.team_run.execution_mode != ExecutionMode.DRY_RUN
        or not graph.team_run.simulation
        or graph.team_run.scenario_id != campaign.scenario_id
        or graph.team_run.correlation_id != campaign.correlation_id
        or graph.team_run.portfolio_snapshot_id != product.portfolio_snapshot_id
        or graph.team_run.input_cursor != campaign_ref(campaign)
        or graph.team_run.child_workflow_id != _workflow_id(graph)
        or graph.team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}
        or (not allow_expired_deadline and graph.team_run.deadline_at <= now)
        or usage.get("schema_version") != PROGRAM_JOURNEY_RUN_SCHEMA_VERSION_V2
        or usage.get("growth_program_id") != str(program.id)
        or usage.get("campaign_id") != str(campaign.id)
        or usage.get("parent_ref") != growth_program_ref(program)
        or usage.get("parent_fingerprint") != parent_fingerprint
        or usage.get("campaign_fingerprint") != campaign_fingerprint
        or usage.get("program_memory_ref") != campaign.statistics.get("program_memory_ref")
        or usage.get("program_memory_content_hash")
        != campaign.statistics.get("program_memory_content_hash")
        or usage.get("program_memory_version") != campaign.statistics.get("program_memory_version")
        or usage.get("program_memory_expires_at")
        != campaign.statistics.get("program_memory_expires_at")
    ):
        _reject("PROGRAM_JOURNEY_TEAM_RUN_FENCE_MISMATCH", "TeamRun lineage drifted")
    return parent_fingerprint, campaign_fingerprint


def _work_items_by_role(
    graph: _ProgramJourneyGraph,
    items: list[TeamWorkItem],
    *,
    run_input: ProgramJourneyRunInputV2 | None = None,
) -> dict[JourneyAgentRole, TeamWorkItem]:
    by_role = {item.assigned_role: item for item in items}
    if len(items) != 4 or set(by_role) != {role.value for role in JourneyAgentRole}:
        _reject("PROGRAM_JOURNEY_WORK_ITEM_SET_MISMATCH", "four roles are required")
    refs = None
    if run_input is not None:
        refs = {
            JourneyAgentRole.ACCOUNT_RESEARCHER: run_input.work_items.account_researcher,
            JourneyAgentRole.CONTENT_SPECIALIST: run_input.work_items.content_specialist,
            JourneyAgentRole.EXPERIMENT_MANAGER: run_input.work_items.experiment_manager,
            JourneyAgentRole.ENGAGEMENT_AGENT: run_input.work_items.engagement_agent,
        }
    result = {}
    previous_id = None
    for priority, role in enumerate(JourneyAgentRole, start=1):
        item = by_role[role.value]
        contract = _ROLE_CONTRACTS_V2[role]
        if (
            item.organization_id != graph.organization.id
            or item.team_run_id != graph.team_run.id
            or item.parent_work_item_id != previous_id
            or item.work_type != contract.work_type
            or item.subject_type != "AUTOPILOT_CAMPAIGN"
            or item.subject_id != graph.campaign.id
            or item.input_refs
            != [
                campaign_ref(graph.campaign),
                growth_program_ref(graph.program),
                hypothesis_ref(graph.program.hypothesis),
                product_snapshot_ref(graph.program.product_snapshot),
                graph.campaign.statistics["program_memory_ref"],
            ]
            or item.required_artifact_schema
            != {
                "schema_version": PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2,
                "artifact_type": contract.artifact_type.value,
            }
            or item.idempotency_key
            != f"program-journey-work-item:{graph.team_run.id}:{role.value.lower()}:v2"
            or item.priority != priority
            or item.agent_definition_version != contract.agent_definition_version
            or item.prompt_version != "journey-prompts-v1"
            or item.model_snapshot != "offline-local-models-v1"
            or item.toolset_version != "no-tools-v1"
            or item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
                TeamWorkItemStatus.SUCCEEDED,
            }
        ):
            _reject("PROGRAM_JOURNEY_WORK_ITEM_SCOPE_MISMATCH", f"{role.value} drifted")
        if refs is not None and refs[role] != team_work_item_ref(item.id):
            _reject("PROGRAM_JOURNEY_WORK_ITEM_REF_MISMATCH", f"{role.value} ref drifted")
        result[role] = item
        previous_id = item.id
    return result


def _claim_document(graph: _ProgramJourneyGraph) -> dict[str, Any]:
    claims = sorted(
        [
            dict(value)
            for value in graph.program.product_snapshot.approved_claims
            if isinstance(value, dict)
            and value.get("approval_scope") == "OUTBOUND"
            and value.get("claim_id")
        ],
        key=lambda item: str(item["claim_id"]),
    )
    if not claims:
        _reject("APPROVED_CLAIM_SET_EMPTY", "Program Journey needs outbound Claims")
    return {
        "schema_version": "showra.growth.approved-claim-set.v1",
        "product_snapshot_ref": product_snapshot_ref(graph.program.product_snapshot),
        "product_snapshot_content_hash": _raw_hash(
            graph.program.product_snapshot.content_hash,
            field="product_snapshot.content_hash",
        ),
        "claims": claims,
    }


def _build_expected_run_input(
    graph: _ProgramJourneyGraph,
    items: list[TeamWorkItem],
    *,
    providers: Slice4ProgramProviderBundle,
    allow_expired_deadline: bool = False,
) -> ProgramJourneyRunInputV2:
    parent_fingerprint, campaign_fingerprint = _assert_active_graph(
        graph,
        allow_expired_deadline=allow_expired_deadline,
    )
    by_role = _work_items_by_role(graph, items)
    try:
        limits = JourneyRunLimitsV1.model_validate(graph.team_run.limits)
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "PROGRAM_JOURNEY_LIMITS_INVALID",
            "TeamRun limits are invalid",
        ) from exc
    registry_hash = _provider_registry_hash(providers)
    account_document = _account_batch_document(providers)
    claim_document = _claim_document(graph)
    claim_hash = _canonical_hash(claim_document)
    policy_document = {
        "schema_version": "showra.growth.program-journey-policy-bundle.v2",
        "team_roster_version": graph.team.agent_roster_version,
        "journey_roster_bundle": JOURNEY_ROLE_BUNDLE_VERSION_V1,
        "mandate_ref": f"growth-mandate:{graph.mandate.id}:v{graph.mandate.version}",
        "mandate_content_hash": _mandate_content_hash(graph.mandate),
        "parent_ref": growth_program_ref(graph.program),
        "parent_fingerprint": parent_fingerprint,
        "campaign_ref": campaign_ref(graph.campaign),
        "campaign_fingerprint": campaign_fingerprint,
        "hypothesis_ref": hypothesis_ref(graph.program.hypothesis),
        "product_snapshot_ref": product_snapshot_ref(graph.program.product_snapshot),
        "approved_claim_set_hash": claim_hash,
        "provider_registry_hash": registry_hash,
        "rule_versions": {
            "delivery_readiness": READINESS_RULE_VERSION,
            "autopilot_policy": POLICY_RULE_VERSION,
            "claim_audit": CLAIM_AUDIT_VERSION,
            "preparation": PREPARATION_SCHEMA_VERSION,
            "followup": SINTERA_SLICE3_POLICY_VERSION,
        },
        "external_side_effect_count": 0,
    }
    provider_scenario_ref = providers.fixture.scenario_id
    account_batch_hash = _canonical_hash(account_document)
    if (
        provider_scenario_ref != PROGRAM_PROVIDER_SCENARIO_REF_V1
        or graph.campaign.statistics.get("provider_scenario_ref") != provider_scenario_ref
        or graph.campaign.statistics.get("account_batch_ref") != PROGRAM_ACCOUNT_BATCH_REF_V1
        or graph.campaign.statistics.get("account_batch_hash") != f"sha256:{account_batch_hash}"
        or graph.team_run.usage.get("provider_scenario_ref") != provider_scenario_ref
        or graph.team_run.usage.get("account_batch_ref")
        != graph.campaign.statistics.get("account_batch_ref")
        or graph.team_run.usage.get("account_batch_hash")
        != graph.campaign.statistics.get("account_batch_hash")
    ):
        _reject(
            "PROGRAM_JOURNEY_PROVIDER_FIXTURE_MISMATCH",
            "Campaign, TeamRun, and loaded Provider fixture do not match",
        )
    return ProgramJourneyRunInputV2(
        organization_id=str(graph.organization.id),
        team_id=str(graph.team.id),
        runtime_binding_id=str(graph.binding.id),
        team_run_id=str(graph.team_run.id),
        activation_epoch=graph.binding.activation_epoch,
        binding_generation=graph.binding.generation,
        scenario_id=str(graph.scenario.id),
        provider_scenario_ref=provider_scenario_ref,
        scenario_version=graph.scenario.version,
        scenario_content_hash=_raw_hash(graph.scenario.content_hash, field="scenario.content_hash"),
        mandate_ref=f"growth-mandate:{graph.mandate.id}:v{graph.mandate.version}",
        mandate_version=graph.mandate.version,
        mandate_content_hash=_mandate_content_hash(graph.mandate),
        program_memory_ref=graph.campaign.statistics["program_memory_ref"],
        program_memory_content_hash=graph.campaign.statistics["program_memory_content_hash"],
        program_memory_version=graph.campaign.statistics["program_memory_version"],
        program_memory_expires_at=graph.campaign.statistics["program_memory_expires_at"],
        parent_ref=growth_program_ref(graph.program),
        parent_fingerprint=parent_fingerprint,
        campaign_ref=campaign_ref(graph.campaign),
        campaign_fingerprint=campaign_fingerprint,
        hypothesis_ref=hypothesis_ref(graph.program.hypothesis),
        product_snapshot_ref=product_snapshot_ref(graph.program.product_snapshot),
        account_batch_ref=graph.campaign.statistics["account_batch_ref"],
        account_batch_hash=account_batch_hash,
        approved_claim_set_ref=(
            f"approved-claim-set:{graph.program.product_snapshot_id}:"
            f"v{graph.program.product_snapshot.catalog_snapshot_version}"
        ),
        approved_claim_set_hash=claim_hash,
        policy_bundle_ref=(
            f"program-journey-policy-bundle:{graph.program.id}:v{graph.program.version}"
        ),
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
        limits=limits,
    )


def _assert_run_input(
    run_input: ProgramJourneyRunInputV2,
    graph: _ProgramJourneyGraph,
    items: list[TeamWorkItem],
    *,
    providers: Slice4ProgramProviderBundle,
    allow_expired_deadline: bool = False,
) -> None:
    expected = _build_expected_run_input(
        graph,
        items,
        providers=providers,
        allow_expired_deadline=allow_expired_deadline,
    )
    if run_input != expected:
        _reject("PROGRAM_JOURNEY_RUN_INPUT_MISMATCH", "refs, hashes, or fences drifted")
    _work_items_by_role(graph, items, run_input=run_input)


def build_program_journey_run_input(
    *,
    team_run_id: uuid.UUID,
    providers: Slice4ProgramProviderBundle | None = None,
) -> ProgramJourneyRunInputV2:
    provider_bundle = providers or build_sintera_slice4_program_provider_bundle()
    graph, items = _load_graph(team_run_id, lock_runtime=False)
    return _build_expected_run_input(graph, items, providers=provider_bundle)


def _admission_record(run_input: ProgramJourneyRunInputV2) -> dict[str, Any]:
    return {
        "schema_version": PROGRAM_JOURNEY_ADMISSION_SCHEMA_V2,
        "input_hash": canonical_payload_hash(run_input),
        "input": run_input.model_dump(mode="json"),
    }


def _admitted_input(team_run: TeamRun) -> ProgramJourneyRunInputV2:
    record = team_run.usage.get(PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2)
    if (
        not isinstance(record, dict)
        or record.get("schema_version") != PROGRAM_JOURNEY_ADMISSION_SCHEMA_V2
    ):
        _reject("PROGRAM_JOURNEY_ADMISSION_MISSING", "TeamRun has no v2 admission")
    try:
        run_input = ProgramJourneyRunInputV2.model_validate(record.get("input"))
    except ValueError as exc:
        raise JourneyRuntimePersistenceConflict(
            "PROGRAM_JOURNEY_ADMISSION_INVALID",
            "persisted v2 admission is invalid",
        ) from exc
    if record.get("input_hash") != canonical_payload_hash(run_input):
        _reject("PROGRAM_JOURNEY_ADMISSION_INVALID", "admission hash drifted")
    return run_input


def _ledger(team_run: TeamRun) -> dict[str, Any]:
    value = team_run.usage.get(PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2)
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2
    ):
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage ledger is malformed")
    if not isinstance(value.get("entries"), list):
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage entries are malformed")
    return {"schema_version": value["schema_version"], "entries": list(value["entries"])}


def _validated_artifact(
    graph: _ProgramJourneyGraph,
    artifact: AgentArtifact,
    role: JourneyAgentRole,
) -> None:
    contract = _ROLE_CONTRACTS_V2[role]
    source_refs = artifact.source_refs
    if (
        artifact.organization_id != graph.organization.id
        or artifact.team_run_id != graph.team_run.id
        or artifact.producer_role != role.value
        or artifact.artifact_type != contract.artifact_type.value
        or artifact.schema_version != PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2
        or artifact.status != AgentArtifactStatus.ACCEPTED
        or artifact.work_item.status != TeamWorkItemStatus.SUCCEEDED
        or artifact.work_item.output_artifact_ids != [str(artifact.id)]
        or canonical_payload_hash(artifact.structured_payload) != artifact.content_hash
        or source_refs[:6]
        != [
            f"runtime-binding:{graph.binding.id}",
            f"team-run:{graph.team_run.id}",
            growth_program_ref(graph.program),
            campaign_ref(graph.campaign),
            team_work_item_ref(artifact.work_item_id),
            graph.campaign.statistics["program_memory_ref"],
        ]
    ):
        _reject("PROGRAM_JOURNEY_ARTIFACT_PERSISTED_MISMATCH", "Artifact drifted")


def _application_type(stage: JourneyStage) -> str:
    return f"PROGRAM_JOURNEY_STAGE_{stage.value}"


def _validated_application(
    graph: _ProgramJourneyGraph,
    artifact: AgentArtifact,
    stage: JourneyStage,
) -> ArtifactApplication | None:
    values = list(
        ArtifactApplication.objects.filter(
            artifact=artifact,
            application_type=_application_type(stage),
        )
    )
    if not values:
        return None
    if len(values) != 1:
        _reject("PROGRAM_JOURNEY_APPLICATION_DUPLICATE", "application is duplicated")
    value = values[0]
    if (
        value.organization_id != graph.organization.id
        or value.execution_mode != ExecutionMode.DRY_RUN
        or not value.simulation
        or value.scenario_id != graph.scenario.id
        or value.target_entity_type != "AUTOPILOT_CAMPAIGN"
        or value.target_entity_id != graph.campaign.id
        or value.target_version != graph.campaign.version
        or value.application_service_version != PROGRAM_JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V2
        or value.policy_version != PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2
    ):
        _reject("PROGRAM_JOURNEY_APPLICATION_MISMATCH", "application receipt drifted")
    return value


def _program_stage_counters(graph: _ProgramJourneyGraph) -> dict[str, int]:
    """Return counters attributable to this Program Campaign only.

    Suppression is account-global by design, so the v1 Scenario-wide count is
    not a valid per-batch receipt.  A Program receipt counts active suppression
    applicable to this Campaign's account set; the source event uses a derived
    UUID and therefore cannot be joined to the EngagementEvent primary key.
    """

    journeys = ProspectJourney.objects.filter(campaign=graph.campaign)
    initial_deliveries = DeliveryAttempt.objects.filter(
        journey__campaign=graph.campaign,
        message_version__message_type="INITIAL_OUTREACH",
        status=DeliveryAttemptStatus.DELIVERED,
    ).count()
    followup_deliveries = DeliveryAttempt.objects.filter(
        journey__campaign=graph.campaign,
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
            journey__campaign=graph.campaign,
            handoff_type__in=_PROGRAM_SALES_HANDOFF_TYPES_V2,
        ).count(),
        "suppression_count": SuppressionEntry.objects.filter(
            organization_id=graph.organization.id,
            execution_mode=ExecutionMode.DRY_RUN,
            scenario_id=graph.scenario.id,
            normalized_account_key__in=journeys.values("normalized_account_key"),
            status=SuppressionStatus.ACTIVE,
        ).count(),
    }


def _program_stage_result_document(
    *,
    graph: _ProgramJourneyGraph,
    stage: JourneyStage,
    result: (
        Slice3DiscoveryStageResult
        | Slice3DeliveryStageResult
        | Slice3FollowupScheduleStageResult
        | Slice3EngagementStageResult
    ),
) -> tuple[dict[str, Any], dict[str, int]]:
    counters = _program_stage_counters(graph)
    expected = dict(
        zip(
            _PROGRAM_RECEIPT_COUNTER_FIELDS_V2,
            _PROGRAM_EXPECTED_STAGE_COUNTERS_V2[stage],
            strict=True,
        )
    )
    if counters != expected:
        _reject(
            "PROGRAM_JOURNEY_STAGE_RESULT_MISMATCH",
            "Program Campaign counters do not match the bounded stage contract",
        )

    values: dict[str, Any]
    if stage is JourneyStage.DISCOVER_AND_SCREEN:
        if not isinstance(result, Slice3DiscoveryStageResult):
            _reject("PROGRAM_JOURNEY_STAGE_RESULT_INVALID", "discovery result type drifted")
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
        ):
            _reject("PROGRAM_JOURNEY_DISCOVERY_RESULT_MISMATCH", "discovery is not 8/6/1/1")
        values = {"journey_ids": ids}
    elif stage is JourneyStage.PREPARE_AND_DELIVER:
        if not isinstance(result, Slice3DeliveryStageResult):
            _reject("PROGRAM_JOURNEY_STAGE_RESULT_INVALID", "delivery result type drifted")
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
        ):
            _reject("PROGRAM_JOURNEY_DELIVERY_RESULT_MISMATCH", "delivery result is not six")
        values = {"initial_delivery_attempt_ids": ids}
    elif stage is JourneyStage.SCHEDULE_FOLLOWUP:
        if not isinstance(result, Slice3FollowupScheduleStageResult):
            _reject("PROGRAM_JOURNEY_STAGE_RESULT_INVALID", "schedule result type drifted")
        ids = tuple(str(value) for value in result.followup_schedule_ids)
        if (
            len(ids) != 6
            or result.scheduled_count != 6
            or FollowupSchedule.objects.filter(
                journey__campaign=graph.campaign,
                id__in=result.followup_schedule_ids,
            ).count()
            != 6
        ):
            _reject("PROGRAM_JOURNEY_FOLLOWUP_RESULT_MISMATCH", "schedule result is not six")
        values = {"followup_schedule_ids": ids, "scheduled_count": 6}
    else:
        if not isinstance(result, Slice3EngagementStageResult):
            _reject("PROGRAM_JOURNEY_STAGE_RESULT_INVALID", "engagement result type drifted")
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
            or len(result.followup_decisions) != 6
        ):
            _reject("PROGRAM_JOURNEY_ENGAGEMENT_RESULT_MISMATCH", "engagement result drifted")
        values = {
            "engagement_event_ids": event_ids,
            "followup_delivery_attempt_id": str(result.followup_delivery_attempt_id),
            "followup_decisions": result.followup_decisions,
        }
    return {"values": values, "counters": counters}, counters


def _validate_program_replayed_result_document(
    *,
    graph: _ProgramJourneyGraph,
    stage: JourneyStage,
    result_document: dict[str, Any],
) -> None:
    counters = result_document.get("counters")
    values = result_document.get("values")
    expected = dict(
        zip(
            _PROGRAM_RECEIPT_COUNTER_FIELDS_V2,
            _PROGRAM_EXPECTED_STAGE_COUNTERS_V2[stage],
            strict=True,
        )
    )
    if counters != expected:
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "persisted counters drifted")
    if not isinstance(values, dict):
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "persisted values are malformed")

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
            _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "schedule count drifted")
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
            _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "engagement refs drifted")
    if not isinstance(ids, list) or len(ids) != expected_count:
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage refs are malformed")
    typed_ids = [_uuid(value, field="stage_result_id") for value in ids]
    if (
        len(set(typed_ids)) != expected_count
        or model.objects.filter(id__in=typed_ids, **filters).count() != expected_count
    ):
        _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage refs drifted from PostgreSQL")


class DjangoProgramJourneyRuntimePortV2:
    """Django adapter that revalidates the complete Program fence per Activity."""

    def __init__(self, providers: Slice4ProgramProviderBundle | None = None) -> None:
        self.providers = providers or build_sintera_slice4_program_provider_bundle()
        _provider_registry_hash(self.providers)
        self._provider_pool = TenantScenarioProviderPool[Slice4ProgramProviderBundle](
            provider_scenario_ref=PROGRAM_PROVIDER_SCENARIO_REF_V1,
            factory=lambda organization_id, scenario_id: (
                build_sintera_slice4_program_provider_bundle(
                    organization_id=organization_id,
                    runtime_scenario_id=scenario_id,
                )
            ),
            fixed_bundle=providers,
        )

    def _providers_for(
        self,
        *,
        organization_id: str,
        scenario_id: str,
        provider_scenario_ref: str,
    ) -> Slice4ProgramProviderBundle:
        try:
            return self._provider_pool.resolve(
                organization_id=organization_id,
                scenario_id=scenario_id,
                provider_scenario_ref=provider_scenario_ref,
            )
        except SimulationProviderPoolError as exc:
            _reject(exc.code, str(exc))

    async def admit_run(
        self,
        run_input: ProgramJourneyRunInputV2,
    ) -> ProgramJourneyRunAdmissionV2:
        try:
            return await sync_to_async(self._admit_run, thread_sensitive=True)(run_input)
        except JourneyRuntimePersistenceConflict as exc:
            return ProgramJourneyRunAdmissionV2(
                organization_id=run_input.organization_id,
                team_run_id=run_input.team_run_id,
                scenario_id=run_input.scenario_id,
                campaign_ref=run_input.campaign_ref,
                parent_kind=run_input.parent_kind,
                parent_ref=run_input.parent_ref,
                parent_fingerprint=run_input.parent_fingerprint,
                campaign_fingerprint=run_input.campaign_fingerprint,
                admitted=False,
                reason_codes=(exc.reason_code,),
                provider_registry_hash=run_input.provider_registry_hash,
            )

    @transaction.atomic
    def _admit_run(self, run_input: ProgramJourneyRunInputV2) -> ProgramJourneyRunAdmissionV2:
        graph, items = _load_graph(
            _uuid(run_input.team_run_id, field="team_run_id"), lock_runtime=True
        )
        _assert_run_input(run_input, graph, items, providers=self.providers)
        record = _admission_record(run_input)
        existing = graph.team_run.usage.get(PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2)
        if existing is not None and existing != record:
            _reject("PROGRAM_JOURNEY_ADMISSION_CONFLICT", "admission input drifted")
        usage = dict(graph.team_run.usage)
        usage[PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2] = record
        ledger = usage.get(PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2)
        if ledger in (None, {}):
            usage[PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2] = {
                "schema_version": PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2,
                "entries": [],
            }
        elif (
            not isinstance(ledger, dict)
            or ledger.get("schema_version") != PROGRAM_JOURNEY_STAGE_LEDGER_SCHEMA_V2
            or not isinstance(ledger.get("entries"), list)
        ):
            _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage ledger is malformed")
        graph.team_run.usage = usage
        fields = ["usage", "updated_at"]
        if graph.team_run.status == TeamRunStatus.QUEUED:
            graph.team_run.status = TeamRunStatus.RUNNING
            graph.team_run.started_at = timezone.now()
            fields.extend(["status", "started_at"])
        graph.team_run.save(update_fields=fields)
        return ProgramJourneyRunAdmissionV2(
            organization_id=run_input.organization_id,
            team_run_id=run_input.team_run_id,
            scenario_id=run_input.scenario_id,
            campaign_ref=run_input.campaign_ref,
            parent_kind=run_input.parent_kind,
            parent_ref=run_input.parent_ref,
            parent_fingerprint=run_input.parent_fingerprint,
            campaign_fingerprint=run_input.campaign_fingerprint,
            admitted=True,
            reason_codes=(PROGRAM_JOURNEY_RUN_ADMITTED_REASON_V2,),
            provider_registry_hash=run_input.provider_registry_hash,
        )

    async def persist_artifact(
        self,
        artifact: ProgramJourneyArtifactWriteV2,
    ) -> ProgramJourneyArtifactRefV2:
        return await sync_to_async(self._persist_artifact, thread_sensitive=True)(artifact)

    @transaction.atomic
    def _persist_artifact(
        self,
        artifact: ProgramJourneyArtifactWriteV2,
    ) -> ProgramJourneyArtifactRefV2:
        graph, items = _load_graph(
            _uuid(artifact.team_run_id, field="team_run_id"), lock_runtime=True
        )
        admitted = _admitted_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        by_role = _work_items_by_role(graph, items, run_input=admitted)
        work_item = by_role[artifact.producer_role]
        contract = _ROLE_CONTRACTS_V2[artifact.producer_role]
        if (
            artifact.organization_id != admitted.organization_id
            or artifact.team_id != admitted.team_id
            or artifact.team_run_id != admitted.team_run_id
            or artifact.scenario_id != admitted.scenario_id
            or artifact.campaign_ref != admitted.campaign_ref
            or artifact.parent_kind != admitted.parent_kind
            or artifact.parent_ref != admitted.parent_ref
            or artifact.parent_fingerprint != admitted.parent_fingerprint
            or artifact.campaign_fingerprint != admitted.campaign_fingerprint
            or artifact.work_item_ref != team_work_item_ref(work_item.id)
            or artifact.artifact_type is not contract.artifact_type
            or artifact.structured_output.proposed_action is not contract.stage
            or canonical_payload_hash(artifact.structured_output) != artifact.content_hash
        ):
            _reject("PROGRAM_JOURNEY_ARTIFACT_CONTRACT_MISMATCH", "Artifact fence failed")
        expected_key = (
            "program-journey-artifact:"
            + hashlib.sha256(
                (
                    f"{artifact.team_run_id}:{artifact.parent_fingerprint}:"
                    f"{artifact.campaign_fingerprint}:{artifact.producer_role.value}:"
                    f"{artifact.content_hash}"
                ).encode()
            ).hexdigest()[:32]
        )
        if artifact.idempotency_key != expected_key:
            _reject("PROGRAM_JOURNEY_ARTIFACT_IDEMPOTENCY_INVALID", "Artifact key drifted")
        source_ids = [
            _uuid_ref(value, prefix="agent-artifact", field="source_artifact_refs")
            for value in artifact.source_artifact_refs
        ]
        sources = list(AgentArtifact.objects.select_related("work_item").filter(id__in=source_ids))
        source_map = {item.id: item for item in sources}
        if len(source_map) != len(source_ids):
            _reject("PROGRAM_JOURNEY_ARTIFACT_SOURCE_MISSING", "source Artifact is absent")
        ordered_sources = [source_map[value] for value in source_ids]
        if tuple(item.producer_role for item in ordered_sources) != tuple(
            role.value for role in contract.source_roles
        ):
            _reject("PROGRAM_JOURNEY_ARTIFACT_SOURCE_ORDER", "source order drifted")
        for source, role in zip(ordered_sources, contract.source_roles, strict=True):
            _validated_artifact(graph, source, role)
            if _validated_application(graph, source, _ROLE_CONTRACTS_V2[role].stage) is None:
                _reject("PROGRAM_JOURNEY_ARTIFACT_SOURCE_UNAPPLIED", "source is not applied")

        existing_rows = list(AgentArtifact.objects.filter(work_item=work_item))
        existing = next(
            (
                row
                for row in existing_rows
                if row.artifact_type == artifact.artifact_type.value
                and row.content_hash == artifact.content_hash
            ),
            None,
        )
        if existing_rows and existing is None:
            _reject("PROGRAM_JOURNEY_ARTIFACT_CONFLICT", "WorkItem already has another Artifact")
        payload = artifact.structured_output.model_dump(mode="json")
        source_refs = [
            f"runtime-binding:{graph.binding.id}",
            f"team-run:{graph.team_run.id}",
            artifact.parent_ref,
            artifact.campaign_ref,
            artifact.work_item_ref,
            admitted.program_memory_ref,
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
                schema_version=PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2,
                structured_payload=payload,
                source_refs=source_refs,
                evidence_refs=[],
                epistemic_classification=contract.epistemic_classification,
                model_snapshot=work_item.model_snapshot,
                prompt_version=work_item.prompt_version,
                toolset_version=work_item.toolset_version,
                policy_version=PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2,
                status=AgentArtifactStatus.ACCEPTED,
                reason_codes=list(artifact.structured_output.reason_codes),
                content_hash=artifact.content_hash,
            )
            existing.full_clean()
            existing.save()
        elif existing.structured_payload != payload or existing.source_refs != source_refs:
            _reject("PROGRAM_JOURNEY_ARTIFACT_CONFLICT", "persisted Artifact drifted")
        artifact_id = str(existing.id)
        if work_item.status == TeamWorkItemStatus.SUCCEEDED:
            if work_item.output_artifact_ids != [artifact_id]:
                _reject("PROGRAM_JOURNEY_WORK_ITEM_RESULT_CONFLICT", "WorkItem points elsewhere")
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
        _validated_artifact(graph, existing, artifact.producer_role)
        return ProgramJourneyArtifactRefV2(
            organization_id=artifact.organization_id,
            team_run_id=artifact.team_run_id,
            scenario_id=artifact.scenario_id,
            campaign_ref=artifact.campaign_ref,
            parent_kind=artifact.parent_kind,
            parent_ref=artifact.parent_ref,
            parent_fingerprint=artifact.parent_fingerprint,
            campaign_fingerprint=artifact.campaign_fingerprint,
            artifact_ref=agent_artifact_ref(existing.id),
            producer_role=artifact.producer_role,
            artifact_type=artifact.artifact_type,
            source_artifact_refs=artifact.source_artifact_refs,
            content_hash=artifact.content_hash,
        )

    async def apply_stage(
        self,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2:
        existing = await sync_to_async(self._stage_preflight, thread_sensitive=True)(request)
        if existing is not None:
            return existing
        providers = self._providers_for(
            organization_id=request.organization_id,
            scenario_id=request.scenario_id,
            provider_scenario_ref=PROGRAM_PROVIDER_SCENARIO_REF_V1,
        )
        before = providers.external_side_effect_count
        result = await sync_to_async(self._invoke_stage, thread_sensitive=True)(
            request,
            providers,
        )
        if before != 0 or providers.external_side_effect_count != 0:
            _reject(
                "DRY_RUN_EXTERNAL_SIDE_EFFECT_DETECTED", "Program Journey emitted a side effect"
            )
        return await sync_to_async(self._commit_stage, thread_sensitive=True)(request, result)

    @transaction.atomic
    def _stage_preflight(
        self,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2 | None:
        graph, items = _load_graph(
            _uuid(request.team_run_id, field="team_run_id"), lock_runtime=True
        )
        admitted = _admitted_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        artifact = self._load_stage_artifact(request)
        self._assert_stage_request(graph, admitted, artifact, request)
        return self._persisted_stage_receipt(graph, artifact, request)

    @staticmethod
    def _load_stage_artifact(request: ProgramJourneyStageRequestV2) -> AgentArtifact:
        try:
            return AgentArtifact.objects.select_related("work_item").get(
                id=_uuid_ref(request.artifact_ref, prefix="agent-artifact", field="artifact_ref")
            )
        except AgentArtifact.DoesNotExist as exc:
            raise JourneyRuntimePersistenceConflict(
                "PROGRAM_JOURNEY_STAGE_ARTIFACT_NOT_FOUND",
                "stage Artifact was not found",
            ) from exc

    def _assert_stage_request(
        self,
        graph: _ProgramJourneyGraph,
        admitted: ProgramJourneyRunInputV2,
        artifact: AgentArtifact,
        request: ProgramJourneyStageRequestV2,
    ) -> None:
        role = _STAGE_ROLES_V2[request.stage]
        _validated_artifact(graph, artifact, role)
        expected_key = (
            "program-journey-stage:"
            + hashlib.sha256(
                (
                    f"{request.team_run_id}:{request.parent_fingerprint}:"
                    f"{request.campaign_fingerprint}:{request.stage.value}:"
                    f"{artifact.content_hash}"
                ).encode()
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
            or request.parent_kind != admitted.parent_kind
            or request.parent_ref != admitted.parent_ref
            or request.parent_fingerprint != admitted.parent_fingerprint
            or request.campaign_fingerprint != admitted.campaign_fingerprint
            or request.artifact_ref != agent_artifact_ref(artifact.id)
            or request.artifact_content_hash != artifact.content_hash
            or request.idempotency_key != expected_key
        ):
            _reject("PROGRAM_JOURNEY_STAGE_REQUEST_MISMATCH", "stage request crossed scope")
        entries = _ledger(graph.team_run)["entries"]
        existing = [entry for entry in entries if entry.get("stage") == request.stage.value]
        if existing:
            return
        index = tuple(JourneyStage).index(request.stage)
        if len(entries) != index:
            _reject("PROGRAM_JOURNEY_STAGE_ORDER_MISMATCH", "stage prefix is incomplete")
        previous = None if not entries else entries[-1].get("receipt", {}).get("receipt_ref")
        if request.previous_receipt_ref != previous:
            _reject("PROGRAM_JOURNEY_STAGE_LINEAGE_MISMATCH", "previous receipt is incorrect")

    def _invoke_stage(
        self,
        request: ProgramJourneyStageRequestV2,
        providers: Slice4ProgramProviderBundle,
    ):
        kwargs = {
            "organization_id": _uuid(request.organization_id, field="organization_id"),
            "campaign_id": _uuid_ref(
                request.campaign_ref,
                prefix="autopilot-campaign",
                field="campaign_ref",
            ),
            "providers": providers,
        }
        if request.stage is JourneyStage.DISCOVER_AND_SCREEN:
            return discover_and_screen_sintera_slice4_program(**kwargs)
        if request.stage is JourneyStage.PREPARE_AND_DELIVER:
            return prepare_and_deliver_sintera_slice4_program(**kwargs)
        if request.stage is JourneyStage.SCHEDULE_FOLLOWUP:
            return schedule_sintera_slice4_program_followups(**kwargs)
        for fixture_account in providers.fixture.accounts:
            providers.channel.validate(fixture_account.endpoint)
        return apply_events_and_followup_sintera_slice4_program(**kwargs)

    def _persisted_stage_receipt(
        self,
        graph: _ProgramJourneyGraph,
        artifact: AgentArtifact,
        request: ProgramJourneyStageRequestV2,
    ) -> ProgramJourneyStageReceiptV2 | None:
        entries = _ledger(graph.team_run)["entries"]
        request_payload = request.model_dump(mode="json")
        request_hash = canonical_payload_hash(request_payload)
        matches = [
            entry for entry in entries if entry.get("idempotency_key") == request.idempotency_key
        ]
        application = _validated_application(graph, artifact, request.stage)
        if not matches:
            if application is not None:
                _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INCOMPLETE", "application has no receipt")
            return None
        if len(matches) != 1:
            _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "stage key is duplicated")
        entry = matches[0]
        if entry.get("request_hash") != request_hash or entry.get("request") != request_payload:
            _reject("PROGRAM_JOURNEY_STAGE_IDEMPOTENCY_CONFLICT", "stage input drifted")
        document = entry.get("result_document")
        try:
            receipt = ProgramJourneyStageReceiptV2.model_validate(entry.get("receipt"))
        except ValueError as exc:
            raise JourneyRuntimePersistenceConflict(
                "PROGRAM_JOURNEY_STAGE_LEDGER_INVALID",
                "receipt is malformed",
            ) from exc
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        counters = document.get("counters") if isinstance(document, dict) else None
        if (
            application is None
            or not isinstance(document, dict)
            or document.get("schema_version") != "showra.growth.program-journey-stage-result.v2"
            or document.get("parent_ref") != request.parent_ref
            or document.get("parent_fingerprint") != request.parent_fingerprint
            or document.get("campaign_fingerprint") != request.campaign_fingerprint
            or receipt.result_set_hash != _canonical_hash(document)
            or receipt.receipt_ref
            != f"program-journey-stage-receipt:{request.stage.value.lower()}:{digest}"
            or receipt.result_set_ref
            != f"program-journey-stage-result:{request.stage.value.lower()}:{digest}"
            or receipt.reason_codes != (f"PROGRAM_{request.stage.value}_APPLIED",)
            or receipt.organization_id != request.organization_id
            or receipt.team_run_id != request.team_run_id
            or receipt.scenario_id != request.scenario_id
            or receipt.campaign_ref != request.campaign_ref
            or receipt.stage is not request.stage
            or receipt.parent_ref != request.parent_ref
            or receipt.parent_fingerprint != request.parent_fingerprint
            or receipt.campaign_fingerprint != request.campaign_fingerprint
            or not isinstance(counters, dict)
            or any(
                getattr(receipt, field) != counters.get(field)
                for field in (
                    "journey_count",
                    "eligible_count",
                    "excluded_count",
                    "review_count",
                    "delivery_count",
                    "followup_count",
                    "handoff_count",
                    "suppression_count",
                )
            )
        ):
            _reject("PROGRAM_JOURNEY_STAGE_LEDGER_INVALID", "receipt scope drifted")
        _validate_program_replayed_result_document(
            graph=graph,
            stage=request.stage,
            result_document=document,
        )
        return receipt

    @transaction.atomic
    def _commit_stage(
        self,
        request: ProgramJourneyStageRequestV2,
        result: (
            Slice3DiscoveryStageResult
            | Slice3DeliveryStageResult
            | Slice3FollowupScheduleStageResult
            | Slice3EngagementStageResult
        ),
    ) -> ProgramJourneyStageReceiptV2:
        graph, items = _load_graph(
            _uuid(request.team_run_id, field="team_run_id"), lock_runtime=True
        )
        admitted = _admitted_input(graph.team_run)
        _assert_run_input(admitted, graph, items, providers=self.providers)
        artifact = self._load_stage_artifact(request)
        self._assert_stage_request(graph, admitted, artifact, request)
        existing = self._persisted_stage_receipt(graph, artifact, request)
        if existing is not None:
            return existing
        base_document, counters = _program_stage_result_document(
            graph=graph,
            stage=request.stage,
            result=result,
        )
        result_document = {
            "schema_version": "showra.growth.program-journey-stage-result.v2",
            "parent_kind": request.parent_kind,
            "parent_ref": request.parent_ref,
            "parent_fingerprint": request.parent_fingerprint,
            "campaign_ref": request.campaign_ref,
            "campaign_fingerprint": request.campaign_fingerprint,
            "stage": request.stage.value,
            "values": base_document["values"],
            "counters": counters,
        }
        digest = hashlib.sha256(request.idempotency_key.encode()).hexdigest()[:24]
        receipt = ProgramJourneyStageReceiptV2(
            organization_id=request.organization_id,
            team_run_id=request.team_run_id,
            scenario_id=request.scenario_id,
            campaign_ref=request.campaign_ref,
            parent_kind=request.parent_kind,
            parent_ref=request.parent_ref,
            parent_fingerprint=request.parent_fingerprint,
            campaign_fingerprint=request.campaign_fingerprint,
            stage=request.stage,
            receipt_ref=(f"program-journey-stage-receipt:{request.stage.value.lower()}:{digest}"),
            result_set_ref=(f"program-journey-stage-result:{request.stage.value.lower()}:{digest}"),
            result_set_hash=_canonical_hash(result_document),
            reason_codes=(f"PROGRAM_{request.stage.value}_APPLIED",),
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
            application_service_version=PROGRAM_JOURNEY_STAGE_APPLICATION_SERVICE_VERSION_V2,
            policy_version=PROGRAM_JOURNEY_RUNTIME_POLICY_VERSION_V2,
        )
        application.full_clean()
        application.save()
        ledger = _ledger(graph.team_run)
        ledger["entries"].append(
            {
                "stage": request.stage.value,
                "idempotency_key": request.idempotency_key,
                "request_hash": canonical_payload_hash(request.model_dump(mode="json")),
                "request": request.model_dump(mode="json"),
                "result_document": result_document,
                "receipt": receipt.model_dump(mode="json"),
            }
        )
        usage = dict(graph.team_run.usage)
        usage[PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2] = ledger
        graph.team_run.usage = usage
        graph.team_run.save(update_fields=["usage", "updated_at"])
        return receipt


@transaction.atomic
def validate_program_journey_recovery_prefix(
    *,
    team_run_id: uuid.UUID,
    providers: Slice4ProgramProviderBundle | None = None,
) -> int:
    """Validate an expired run's committed prefix before granting a retry.

    Only a complete receipt/application prefix plus at most one persisted next
    Artifact is recoverable.  Domain writes without the matching v2 receipt are
    intentionally failed closed; later provider-specific recovery may add a
    narrower proof for those post-domain/pre-receipt crash windows.
    """

    provider_bundle = providers or build_sintera_slice4_program_provider_bundle()
    graph, items = _load_graph(team_run_id, lock_runtime=True)
    _assert_active_graph(graph, allow_expired_deadline=True)
    admission_record = graph.team_run.usage.get(PROGRAM_JOURNEY_ADMISSION_USAGE_KEY_V2)
    artifacts = list(
        AgentArtifact.objects.select_related("work_item")
        .filter(team_run=graph.team_run)
        .order_by("work_item__priority")
    )
    applications = list(
        ArtifactApplication.objects.filter(
            artifact__team_run=graph.team_run,
            application_type__startswith="PROGRAM_JOURNEY_STAGE_",
        ).order_by("created_at", "id")
    )
    if admission_record is None:
        if artifacts or applications:
            _reject(
                "PROGRAM_JOURNEY_RECOVERY_ADMISSION_MISSING",
                "runtime rows exist without admission",
            )
        ledger_value = graph.team_run.usage.get(PROGRAM_JOURNEY_STAGE_RECEIPTS_USAGE_KEY_V2)
        if ledger_value not in (None, {}):
            _reject(
                "PROGRAM_JOURNEY_RECOVERY_LEDGER_UNEXPECTED",
                "an unadmitted run has a stage ledger",
            )
        return 0

    admitted = _admitted_input(graph.team_run)
    _assert_run_input(
        admitted,
        graph,
        items,
        providers=provider_bundle,
        allow_expired_deadline=True,
    )
    entries = _ledger(graph.team_run)["entries"]
    stage_order = tuple(JourneyStage)
    role_order = tuple(JourneyAgentRole)
    if len(entries) > len(stage_order) or len(artifacts) not in {
        len(entries),
        len(entries) + 1,
    }:
        _reject(
            "PROGRAM_JOURNEY_RECOVERY_PREFIX_INVALID",
            "Artifact and receipt rows are not a bounded prefix",
        )
    port = DjangoProgramJourneyRuntimePortV2(provider_bundle)
    applied_artifact_ids: set[uuid.UUID] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict) or entry.get("stage") != stage_order[index].value:
            _reject("PROGRAM_JOURNEY_RECOVERY_PREFIX_INVALID", "stage order drifted")
        try:
            request = ProgramJourneyStageRequestV2.model_validate(entry.get("request"))
        except ValueError as exc:
            raise JourneyRuntimePersistenceConflict(
                "PROGRAM_JOURNEY_RECOVERY_PREFIX_INVALID",
                "stage request is malformed",
            ) from exc
        artifact = artifacts[index]
        expected_role = role_order[index]
        if artifact.producer_role != expected_role.value:
            _reject("PROGRAM_JOURNEY_RECOVERY_PREFIX_INVALID", "Artifact role order drifted")
        port._assert_stage_request(graph, admitted, artifact, request)
        if port._persisted_stage_receipt(graph, artifact, request) is None:
            _reject("PROGRAM_JOURNEY_RECOVERY_PREFIX_INVALID", "receipt is missing")
        applied_artifact_ids.add(artifact.id)
    if len(artifacts) == len(entries) + 1:
        pending = artifacts[-1]
        _validated_artifact(graph, pending, role_order[len(entries)])
    if {item.artifact_id for item in applications} != applied_artifact_ids:
        _reject(
            "PROGRAM_JOURNEY_RECOVERY_APPLICATION_MISMATCH",
            "applications do not match the receipt prefix",
        )
    return len(entries)
