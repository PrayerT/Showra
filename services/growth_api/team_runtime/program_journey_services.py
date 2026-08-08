"""Control-plane preparation for a GrowthProgram-owned Journey TeamRun v2."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    GrowthProgramStatus,
    MarketExperimentStatus,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyRunLimitsV1,
)
from growth_runtime.journey_contracts_v2 import ProgramJourneyRunResultV2
from growth_runtime.journey_names import (
    PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    PROGRAM_ENGAGEMENT_AGENT_V2,
    PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
)
from organizations.models import OrganizationStatus, OrganizationType
from portfolio.models import ProductMarketHypothesisStatus, SimulationScenarioStatus
from providers.program_fixture_contract import (
    PROGRAM_ACCOUNT_BATCH_HASH_V1,
    PROGRAM_ACCOUNT_BATCH_REF_V1,
    PROGRAM_PROVIDER_SCENARIO_REF_V1,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.roster import COMPANY_GROWTH_ROSTER_VERSION_V1

from .models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
    TeamRunStatus,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)

PROGRAM_JOURNEY_RUN_SCHEMA_VERSION_V2 = "showra.growth.program-journey-team-run.v2"
PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2 = "showra.growth.journey-agent-proposal.v1"
PROGRAM_JOURNEY_PROVIDER_SCENARIO_REF_V2 = PROGRAM_PROVIDER_SCENARIO_REF_V1
PROGRAM_JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER = "PROGRAM_JOURNEY_VALIDATED_PREFIX_RETRY_GRANTED"


class ProgramJourneyTeamRunError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class PreparedProgramJourneyTeamRun:
    organization_id: UUID
    team_id: UUID
    binding_id: UUID
    team_run_id: UUID
    growth_program_id: UUID
    campaign_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    temporal_run_id: str
    completed: bool


@dataclass(frozen=True, slots=True)
class ProgramJourneyTeamRunSummary:
    team_run_id: UUID
    growth_program_id: UUID
    campaign_id: UUID
    status: str
    outcome: str
    work_item_count: int
    artifact_count: int
    application_count: int
    result_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _WorkItemContractV2:
    work_type: str
    artifact_type: JourneyArtifactType
    agent_definition_version: str


_WORK_ITEM_CONTRACTS_V2 = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: _WorkItemContractV2(
        work_type="DISCOVER_AND_SCREEN_PROGRAM_ACCOUNTS",
        artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        agent_definition_version=PROGRAM_ACCOUNT_RESEARCHER_AGENT_V2,
    ),
    JourneyAgentRole.CONTENT_SPECIALIST: _WorkItemContractV2(
        work_type="PREPARE_PROGRAM_PAGE_MESSAGE_AND_DELIVERY",
        artifact_type=JourneyArtifactType.CONTENT_PLAN,
        agent_definition_version=PROGRAM_CONTENT_SPECIALIST_AGENT_V2,
    ),
    JourneyAgentRole.EXPERIMENT_MANAGER: _WorkItemContractV2(
        work_type="SCHEDULE_PROGRAM_BOUNDED_FOLLOWUP",
        artifact_type=JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
        agent_definition_version=PROGRAM_EXPERIMENT_MANAGER_AGENT_V2,
    ),
    JourneyAgentRole.ENGAGEMENT_AGENT: _WorkItemContractV2(
        work_type="APPLY_PROGRAM_EVENTS_AND_FOLLOWUP",
        artifact_type=JourneyArtifactType.ENGAGEMENT_PLAN,
        agent_definition_version=PROGRAM_ENGAGEMENT_AGENT_V2,
    ),
}


def _fail(reason_code: str, message: str) -> None:
    raise ProgramJourneyTeamRunError(reason_code, message)


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _program_ref(campaign: AutopilotCampaign) -> str:
    program = campaign.growth_program
    return f"growth-program:{program.id}:v{program.version}"


def _workflow_id(campaign: AutopilotCampaign) -> str:
    return (
        f"showra-growth-program-journey:{campaign.team_id}:"
        f"epoch-{campaign.activation_epoch}:campaign-{campaign.id}:v2"
    )


def _assert_campaign_scope(
    campaign: AutopilotCampaign,
    *,
    allow_completed_campaign: bool = False,
) -> None:
    now = timezone.now()
    program = campaign.growth_program
    if program is None or campaign.experiment_id is not None:
        _fail("PROGRAM_JOURNEY_PARENT_MISMATCH", "Campaign is not owned by one GrowthProgram")
    team = campaign.team
    binding = campaign.runtime_binding
    mandate = campaign.mandate
    scenario = campaign.scenario
    organization = campaign.organization
    statistics = campaign.statistics
    memory_ref = statistics.get("program_memory_ref")
    memory_hash = statistics.get("program_memory_content_hash")
    memory_version = statistics.get("program_memory_version")
    memory_expiry = statistics.get("program_memory_expires_at")
    provider_scenario_ref = statistics.get("provider_scenario_ref")
    account_batch_ref = statistics.get("account_batch_ref")
    account_batch_hash = statistics.get("account_batch_hash")
    if (
        organization.type != OrganizationType.SUPPLIER
        or organization.status != OrganizationStatus.ACTIVE
    ):
        _fail("ORGANIZATION_NOT_ACTIVE_SUPPLIER", "organization is not an active supplier")
    if (
        team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or team.agent_roster_version != COMPANY_GROWTH_ROSTER_VERSION_V1
    ):
        _fail("TEAM_RUNTIME_INACTIVE", "company team or complete roster is inactive")
    if (
        campaign.execution_mode != ExecutionMode.DRY_RUN
        or not campaign.simulation
        or scenario is None
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or campaign.scenario_id != binding.scenario_id
    ):
        _fail("PROGRAM_JOURNEY_SCENARIO_MISMATCH", "Campaign is outside DRY_RUN Scenario")
    if (
        binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != campaign.activation_epoch
        or binding.generation != campaign.binding_generation
        or binding.task_queue != COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "Campaign binding is not current")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.id != campaign.mandate_id
        or mandate.version != campaign.mandate_version
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "Campaign Mandate is not current and ACTIVE")
    allowed_campaign_statuses = {AutopilotCampaignStatus.RUNNING}
    if allow_completed_campaign:
        allowed_campaign_statuses.add(AutopilotCampaignStatus.COMPLETED)
    if (
        campaign.status not in allowed_campaign_statuses
        or (
            campaign.status == AutopilotCampaignStatus.RUNNING and campaign.completed_at is not None
        )
        or (campaign.status == AutopilotCampaignStatus.COMPLETED and campaign.completed_at is None)
        or campaign.growth_program_id != program.id
        or campaign.hypothesis_id != program.hypothesis_id
        or campaign.product_snapshot_id != program.product_snapshot_id
        or campaign.runtime_binding_id != program.runtime_binding_id
        or campaign.batch_ordinal < 1
        or campaign.request_fingerprint == ""
        or campaign.statistics.get("schema_version") != "growth-program-campaign-statistics.v1"
        or campaign.statistics.get("parent_ref") != _program_ref(campaign)
        or campaign.statistics.get("parent_fingerprint", "").startswith("sha256:") is False
        or not isinstance(memory_ref, str)
        or not memory_ref.startswith("memory-record:")
        or not isinstance(memory_hash, str)
        or not memory_hash.startswith("sha256:")
        or len(memory_hash) != 71
        or not isinstance(memory_version, int)
        or isinstance(memory_version, bool)
        or memory_version < 1
        or not isinstance(memory_expiry, str)
        or not memory_expiry
        or statistics.get("program_memory_authority") != "CONTEXT_ONLY"
        or provider_scenario_ref != PROGRAM_JOURNEY_PROVIDER_SCENARIO_REF_V2
        or account_batch_ref != PROGRAM_ACCOUNT_BATCH_REF_V1
        or account_batch_hash != PROGRAM_ACCOUNT_BATCH_HASH_V1
    ):
        _fail("PROGRAM_CAMPAIGN_FENCE_MISMATCH", "Program Campaign lineage drifted")
    if (
        program.status
        not in {
            GrowthProgramStatus.RAMPING,
            GrowthProgramStatus.ACTIVE,
            GrowthProgramStatus.THROTTLED,
        }
        or program.source_experiment.status != MarketExperimentStatus.PROMOTED
        or program.hypothesis.status != ProductMarketHypothesisStatus.VALIDATED
        or program.organization_id != campaign.organization_id
        or program.team_id != campaign.team_id
        or program.mandate_id != campaign.mandate_id
        or program.mandate_version != campaign.mandate_version
        or program.execution_mode != campaign.execution_mode
        or program.scenario_id != campaign.scenario_id
        or program.correlation_id != campaign.correlation_id
        or program.activation_epoch != campaign.activation_epoch
        or program.binding_generation != campaign.binding_generation
    ):
        _fail("GROWTH_PROGRAM_FENCE_MISMATCH", "GrowthProgram is no longer runnable")


def _assert_existing_work_items(team_run: TeamRun, campaign: AutopilotCampaign) -> None:
    items = list(TeamWorkItem.objects.filter(team_run=team_run).order_by("priority"))
    if len(items) != len(JOURNEY_AGENT_ORDER):
        _fail("PROGRAM_JOURNEY_WORK_ITEM_SET_MISMATCH", "four WorkItems are required")
    parent_id = None
    for priority, role in enumerate(JOURNEY_AGENT_ORDER, start=1):
        matching = [item for item in items if item.assigned_role == role.value]
        if len(matching) != 1:
            _fail("PROGRAM_JOURNEY_WORK_ITEM_SET_MISMATCH", "role set is incomplete")
        item = matching[0]
        contract = _WORK_ITEM_CONTRACTS_V2[role]
        if (
            item.organization_id != campaign.organization_id
            or item.execution_mode != campaign.execution_mode
            or item.scenario_id != campaign.scenario_id
            or item.correlation_id != campaign.correlation_id
            or item.team_run_id != team_run.id
            or item.parent_work_item_id != parent_id
            or item.subject_type != "AUTOPILOT_CAMPAIGN"
            or item.subject_id != campaign.id
            or item.work_type != contract.work_type
            or item.input_refs
            != [
                _campaign_ref(campaign),
                _program_ref(campaign),
                (
                    f"product-market-hypothesis:{campaign.hypothesis_id}:"
                    f"v{campaign.hypothesis.version}"
                ),
                f"growth-product-snapshot:{campaign.product_snapshot_id}",
                campaign.statistics["program_memory_ref"],
            ]
            or item.agent_definition_version != contract.agent_definition_version
            or item.required_artifact_schema
            != {
                "schema_version": PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2,
                "artifact_type": contract.artifact_type.value,
            }
            or item.idempotency_key
            != f"program-journey-work-item:{team_run.id}:{role.value.lower()}:v2"
            or item.priority != priority
            or item.status
            not in {
                TeamWorkItemStatus.QUEUED,
                TeamWorkItemStatus.RUNNING,
                TeamWorkItemStatus.RETRY_WAIT,
                TeamWorkItemStatus.SUCCEEDED,
            }
        ):
            _fail("PROGRAM_JOURNEY_WORK_ITEM_SCOPE_MISMATCH", "WorkItem contract drifted")
        parent_id = item.id


def _renew_validated_expired_run(team_run: TeamRun) -> None:
    now = timezone.now()
    if team_run.deadline_at > now:
        return
    try:
        limits = JourneyRunLimitsV1.model_validate(team_run.limits)
    except ValueError:
        _fail("PROGRAM_JOURNEY_LIMITS_INVALID", "TeamRun limits drifted")
    if (
        team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}
        or team_run.recovery_count
        >= limits.persistence_activity_attempts + limits.domain_activity_attempts
        or team_run.error_code not in {"", PROGRAM_JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER}
    ):
        _fail("PROGRAM_JOURNEY_RECOVERY_EXHAUSTED", "TeamRun has no bounded recovery")
    from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
    from growth_runtime.journey_django_port_v2 import validate_program_journey_recovery_prefix

    try:
        validate_program_journey_recovery_prefix(team_run_id=team_run.id)
    except JourneyRuntimePersistenceConflict as exc:
        _fail(
            "PROGRAM_JOURNEY_RECOVERY_UNSAFE",
            f"committed prefix failed validation: {exc.reason_code}",
        )
    deadline = now + timedelta(seconds=limits.deadline_seconds)
    team_run.deadline_at = deadline
    team_run.recovery_count += 1
    team_run.error_code = PROGRAM_JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
    team_run.save(update_fields=["deadline_at", "recovery_count", "error_code", "updated_at"])
    for item in TeamWorkItem.objects.select_for_update().filter(team_run=team_run):
        fields = ["deadline_at", "updated_at"]
        item.deadline_at = deadline
        if item.status != TeamWorkItemStatus.SUCCEEDED:
            item.not_before = now
            fields.append("not_before")
        item.save(update_fields=fields)


@transaction.atomic
def prepare_program_journey_team_run(
    *,
    organization_id: UUID,
    campaign_id: UUID,
) -> PreparedProgramJourneyTeamRun:
    try:
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related(
                "organization",
                "team",
                "mandate",
                "runtime_binding",
                "scenario",
                "growth_program__source_experiment",
                "growth_program__hypothesis",
                "product_snapshot__portfolio_snapshot",
            )
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("PROGRAM_JOURNEY_CAMPAIGN_NOT_FOUND", "Campaign was not found")
    workflow_id = _workflow_id(campaign)
    existing = TeamRun.objects.select_for_update().filter(child_workflow_id=workflow_id).first()
    # A settled Campaign is accepted only as a post-commit replay fence.  It
    # must already have the one matching COMPLETED TeamRun; this path can never
    # create a fresh Temporal execution for a business aggregate that has
    # crossed its completion boundary.
    allow_completed_campaign = (
        campaign.status == AutopilotCampaignStatus.COMPLETED
        and existing is not None
        and existing.status == TeamRunStatus.COMPLETED
    )
    _assert_campaign_scope(
        campaign,
        allow_completed_campaign=allow_completed_campaign,
    )
    provider_scenario_ref = campaign.statistics["provider_scenario_ref"]
    account_batch_ref = campaign.statistics["account_batch_ref"]
    account_batch_hash = campaign.statistics["account_batch_hash"]
    if existing is not None:
        if (
            existing.organization_id != organization_id
            or existing.team_id != campaign.team_id
            or existing.runtime_binding_id != campaign.runtime_binding_id
            or existing.mandate_id != campaign.mandate_id
            or existing.mandate_version != campaign.mandate_version
            or existing.execution_mode != campaign.execution_mode
            or not existing.simulation
            or existing.scenario_id != campaign.scenario_id
            or existing.correlation_id != campaign.correlation_id
            or existing.input_cursor != _campaign_ref(campaign)
            or existing.portfolio_snapshot_id != campaign.product_snapshot.portfolio_snapshot_id
            or existing.usage.get("schema_version") != PROGRAM_JOURNEY_RUN_SCHEMA_VERSION_V2
            or existing.usage.get("growth_program_id") != str(campaign.growth_program_id)
            or existing.usage.get("parent_ref") != _program_ref(campaign)
            or existing.usage.get("parent_fingerprint") != campaign.statistics["parent_fingerprint"]
            or existing.usage.get("campaign_fingerprint") != campaign.request_fingerprint
            or existing.usage.get("program_memory_ref") != campaign.statistics["program_memory_ref"]
            or existing.usage.get("program_memory_content_hash")
            != campaign.statistics["program_memory_content_hash"]
            or existing.usage.get("program_memory_version")
            != campaign.statistics["program_memory_version"]
            or existing.usage.get("program_memory_expires_at")
            != campaign.statistics["program_memory_expires_at"]
            or existing.usage.get("provider_scenario_ref") != provider_scenario_ref
            or existing.usage.get("account_batch_ref") != account_batch_ref
            or existing.usage.get("account_batch_hash") != account_batch_hash
        ):
            _fail("PROGRAM_JOURNEY_TEAM_RUN_SCOPE_MISMATCH", "existing TeamRun drifted")
        _assert_existing_work_items(existing, campaign)
        if existing.status != TeamRunStatus.COMPLETED:
            _renew_validated_expired_run(existing)
        return PreparedProgramJourneyTeamRun(
            organization_id=organization_id,
            team_id=campaign.team_id,
            binding_id=campaign.runtime_binding_id,
            team_run_id=existing.id,
            growth_program_id=campaign.growth_program_id,
            campaign_id=campaign.id,
            temporal_namespace=campaign.runtime_binding.temporal_namespace,
            task_queue=campaign.runtime_binding.task_queue,
            workflow_id=existing.child_workflow_id,
            temporal_run_id=existing.child_workflow_run_id,
            completed=existing.status == TeamRunStatus.COMPLETED,
        )

    now = timezone.now()
    limits = JourneyRunLimitsV1()
    deadline = now + timedelta(seconds=limits.deadline_seconds)
    team_run = TeamRun.objects.create(
        organization_id=organization_id,
        execution_mode=campaign.execution_mode,
        correlation_id=campaign.correlation_id,
        simulation=True,
        scenario_id=campaign.scenario_id,
        team_id=campaign.team_id,
        runtime_binding_id=campaign.runtime_binding_id,
        trigger_type=TeamRunTriggerType.SCHEDULED,
        mandate_id=campaign.mandate_id,
        mandate_version=campaign.mandate_version,
        portfolio_snapshot_id=campaign.product_snapshot.portfolio_snapshot_id,
        input_cursor=_campaign_ref(campaign),
        limits=limits.model_dump(mode="json"),
        status=TeamRunStatus.QUEUED,
        child_workflow_id=workflow_id,
        usage={
            "schema_version": PROGRAM_JOURNEY_RUN_SCHEMA_VERSION_V2,
            "growth_program_id": str(campaign.growth_program_id),
            "campaign_id": str(campaign.id),
            "parent_ref": _program_ref(campaign),
            "parent_fingerprint": campaign.statistics["parent_fingerprint"],
            "campaign_fingerprint": campaign.request_fingerprint,
            "program_memory_ref": campaign.statistics["program_memory_ref"],
            "program_memory_content_hash": campaign.statistics["program_memory_content_hash"],
            "program_memory_version": campaign.statistics["program_memory_version"],
            "program_memory_expires_at": campaign.statistics["program_memory_expires_at"],
            "provider_scenario_ref": provider_scenario_ref,
            "account_batch_ref": campaign.statistics["account_batch_ref"],
            "account_batch_hash": campaign.statistics["account_batch_hash"],
            "program_journey_stage_receipts": {},
        },
        deadline_at=deadline,
    )
    parent: TeamWorkItem | None = None
    for priority, role in enumerate(JOURNEY_AGENT_ORDER, start=1):
        contract = _WORK_ITEM_CONTRACTS_V2[role]
        item = TeamWorkItem.objects.create(
            organization_id=organization_id,
            execution_mode=campaign.execution_mode,
            correlation_id=campaign.correlation_id,
            simulation=True,
            scenario_id=campaign.scenario_id,
            team_run=team_run,
            parent_work_item=parent,
            assigned_role=role.value,
            work_type=contract.work_type,
            subject_type="AUTOPILOT_CAMPAIGN",
            subject_id=campaign.id,
            input_refs=[
                _campaign_ref(campaign),
                _program_ref(campaign),
                f"product-market-hypothesis:{campaign.hypothesis_id}:v{campaign.hypothesis.version}",
                f"growth-product-snapshot:{campaign.product_snapshot_id}",
                campaign.statistics["program_memory_ref"],
            ],
            required_artifact_schema={
                "schema_version": PROGRAM_JOURNEY_ARTIFACT_SCHEMA_VERSION_V2,
                "artifact_type": contract.artifact_type.value,
            },
            idempotency_key=(f"program-journey-work-item:{team_run.id}:{role.value.lower()}:v2"),
            priority=priority,
            status=TeamWorkItemStatus.QUEUED,
            max_attempts=3,
            not_before=now,
            deadline_at=deadline,
            agent_definition_version=contract.agent_definition_version,
            prompt_version="journey-prompts-v1",
            model_snapshot="offline-local-models-v1",
            toolset_version="no-tools-v1",
        )
        parent = item
    return PreparedProgramJourneyTeamRun(
        organization_id=organization_id,
        team_id=campaign.team_id,
        binding_id=campaign.runtime_binding_id,
        team_run_id=team_run.id,
        growth_program_id=campaign.growth_program_id,
        campaign_id=campaign.id,
        temporal_namespace=campaign.runtime_binding.temporal_namespace,
        task_queue=campaign.runtime_binding.task_queue,
        workflow_id=team_run.child_workflow_id,
        temporal_run_id="",
        completed=False,
    )


def _program_summary(team_run: TeamRun) -> ProgramJourneyTeamRunSummary:
    try:
        growth_program_id = UUID(team_run.usage["growth_program_id"])
        campaign_id = UUID(team_run.usage["campaign_id"])
    except (KeyError, TypeError, ValueError):
        _fail("PROGRAM_JOURNEY_TEAM_RUN_USAGE_INVALID", "TeamRun parent refs are missing")
    return ProgramJourneyTeamRunSummary(
        team_run_id=team_run.id,
        growth_program_id=growth_program_id,
        campaign_id=campaign_id,
        status=team_run.status,
        outcome=team_run.outcome,
        work_item_count=team_run.work_items.count(),
        artifact_count=team_run.artifacts.count(),
        application_count=ArtifactApplication.objects.filter(
            artifact__team_run=team_run,
            application_type__startswith="PROGRAM_JOURNEY_STAGE_",
        ).count(),
        result_refs=tuple(team_run.result_refs),
    )


def program_journey_team_run_summary(*, team_run_id: UUID) -> ProgramJourneyTeamRunSummary:
    try:
        team_run = TeamRun.objects.get(id=team_run_id)
    except TeamRun.DoesNotExist:
        _fail("PROGRAM_JOURNEY_TEAM_RUN_NOT_FOUND", "Program Journey TeamRun was not found")
    return _program_summary(team_run)


@transaction.atomic
def record_program_journey_temporal_run_id(*, team_run_id: UUID, temporal_run_id: str) -> None:
    if not temporal_run_id.strip():
        _fail("PROGRAM_JOURNEY_TEMPORAL_RUN_ID_INVALID", "Temporal run ID must be non-empty")
    try:
        team_run = TeamRun.objects.select_for_update().get(id=team_run_id)
    except TeamRun.DoesNotExist:
        _fail("PROGRAM_JOURNEY_TEAM_RUN_NOT_FOUND", "Program Journey TeamRun was not found")
    if team_run.child_workflow_run_id and team_run.child_workflow_run_id != temporal_run_id:
        _fail("PROGRAM_JOURNEY_TEMPORAL_RUN_ID_CONFLICT", "TeamRun points to another run")
    if not team_run.child_workflow_run_id:
        team_run.child_workflow_run_id = temporal_run_id
        team_run.save(update_fields=["child_workflow_run_id", "updated_at"])


@transaction.atomic
def apply_and_finalize_program_journey_team_run(
    *,
    temporal_result: ProgramJourneyRunResultV2,
) -> ProgramJourneyTeamRunSummary:
    try:
        team_run = TeamRun.objects.select_for_update().get(id=UUID(temporal_result.team_run_id))
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related(
                "organization",
                "team",
                "mandate",
                "runtime_binding",
                "scenario",
                "growth_program__source_experiment",
                "growth_program__hypothesis",
                "product_snapshot__portfolio_snapshot",
            )
            .get(id=UUID(team_run.usage["campaign_id"]))
        )
    except (KeyError, TypeError, ValueError, TeamRun.DoesNotExist, AutopilotCampaign.DoesNotExist):
        _fail("PROGRAM_JOURNEY_COMPLETION_SCOPE_NOT_FOUND", "result scope was not found")
    # Temporal may retry the Supervisor completion Activity after the TeamRun
    # and Campaign evaluation transactions have committed but before the
    # learned-memory/receipt transaction has.  Accept that partial-commit
    # prefix only when both aggregates already crossed their completion
    # boundaries; the exact Temporal result and immutable result_refs are
    # revalidated below before anything is reused.
    allow_completed_campaign = (
        campaign.status == AutopilotCampaignStatus.COMPLETED
        and team_run.status == TeamRunStatus.COMPLETED
    )
    _assert_campaign_scope(
        campaign,
        allow_completed_campaign=allow_completed_campaign,
    )
    if (
        temporal_result.organization_id != str(team_run.organization_id)
        or temporal_result.team_id != str(team_run.team_id)
        or temporal_result.runtime_binding_id != str(team_run.runtime_binding_id)
        or temporal_result.scenario_id != str(team_run.scenario_id)
        or temporal_result.campaign_ref != team_run.input_cursor
        or temporal_result.parent_ref != team_run.usage.get("parent_ref")
        or temporal_result.parent_fingerprint != team_run.usage.get("parent_fingerprint")
        or temporal_result.campaign_fingerprint != team_run.usage.get("campaign_fingerprint")
        or temporal_result.external_side_effect_count != 0
    ):
        _fail("PROGRAM_JOURNEY_COMPLETION_SCOPE_MISMATCH", "Temporal result crossed scope")
    if not temporal_result.accepted or temporal_result.reason_codes != (
        "DRY_RUN_PROGRAM_JOURNEY_ACCEPTED",
    ):
        _fail("PROGRAM_JOURNEY_THRESHOLDS_NOT_ACCEPTED", "Temporal result was not accepted")
    if (
        temporal_result.journey_count != 8
        or temporal_result.delivery_count != 6
        or temporal_result.followup_count != 1
        or temporal_result.handoff_count < 2
        or temporal_result.suppression_count != 1
        or tuple(temporal_result.agent_execution_order) != JOURNEY_AGENT_ORDER
        or len(temporal_result.artifact_refs) != 4
        or len(temporal_result.stage_receipts) != 4
        or any(
            item.organization_id != temporal_result.organization_id
            or item.team_run_id != temporal_result.team_run_id
            or item.scenario_id != temporal_result.scenario_id
            or item.campaign_ref != temporal_result.campaign_ref
            or item.parent_ref != temporal_result.parent_ref
            or item.parent_fingerprint != temporal_result.parent_fingerprint
            or item.campaign_fingerprint != temporal_result.campaign_fingerprint
            for item in (*temporal_result.artifact_refs, *temporal_result.stage_receipts)
        )
    ):
        _fail("PROGRAM_JOURNEY_COMPLETION_RESULT_MISMATCH", "result counters or refs drifted")
    result_refs = [
        temporal_result.parent_ref,
        temporal_result.campaign_ref,
        team_run.usage["program_memory_ref"],
        *(item.receipt_ref for item in temporal_result.stage_receipts),
        *(item.artifact_ref for item in temporal_result.artifact_refs),
    ]
    if team_run.status == TeamRunStatus.COMPLETED:
        if team_run.outcome != TeamRunOutcome.PROGRESSED or team_run.result_refs != result_refs:
            _fail("PROGRAM_JOURNEY_COMPLETION_CONFLICT", "completed result drifted")
        return _program_summary(team_run)
    if team_run.status != TeamRunStatus.RUNNING:
        _fail("PROGRAM_JOURNEY_TEAM_RUN_NOT_RUNNING", "only RUNNING may complete")

    from growth_runtime.journey_django_port import JourneyRuntimePersistenceConflict
    from growth_runtime.journey_django_port_v2 import validate_program_journey_recovery_prefix

    try:
        applied_count = validate_program_journey_recovery_prefix(team_run_id=team_run.id)
    except JourneyRuntimePersistenceConflict as exc:
        _fail("PROGRAM_JOURNEY_PERSISTENCE_INCOMPLETE", exc.reason_code)
    items = list(TeamWorkItem.objects.select_for_update().filter(team_run=team_run))
    artifacts = list(AgentArtifact.objects.filter(team_run=team_run))
    if (
        applied_count != 4
        or len(items) != 4
        or any(item.status != TeamWorkItemStatus.SUCCEEDED for item in items)
        or len(artifacts) != 4
        or any(item.status != AgentArtifactStatus.ACCEPTED for item in artifacts)
        or {item.artifact_ref for item in temporal_result.artifact_refs}
        != {f"agent-artifact:{item.id}" for item in artifacts}
    ):
        _fail("PROGRAM_JOURNEY_PERSISTENCE_INCOMPLETE", "runtime prefix is incomplete")
    team_run.status = TeamRunStatus.COMPLETED
    team_run.outcome = TeamRunOutcome.PROGRESSED
    team_run.result_refs = result_refs
    team_run.usage = {
        **dict(team_run.usage),
        "journey_count": temporal_result.journey_count,
        "initial_delivery_count": temporal_result.delivery_count,
        "followup_count": temporal_result.followup_count,
        "handoff_count": temporal_result.handoff_count,
        "suppression_count": temporal_result.suppression_count,
        "external_side_effect_count": temporal_result.external_side_effect_count,
    }
    team_run.completed_at = timezone.now()
    team_run.save(
        update_fields=[
            "status",
            "outcome",
            "result_refs",
            "usage",
            "completed_at",
            "updated_at",
        ]
    )
    return _program_summary(team_run)
