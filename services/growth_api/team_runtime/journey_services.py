"""Persistent control-plane services for the Slice 3 Journey TeamRun."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from experiments.models import (
    AutopilotCampaign,
    AutopilotCampaignStatus,
    MarketExperimentStatus,
)
from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentRole,
    JourneyArtifactType,
    JourneyRunLimitsV1,
    JourneyRunResultV1,
)
from organizations.models import OrganizationStatus, OrganizationType
from portfolio.models import SimulationScenarioStatus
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

JOURNEY_RUN_SCHEMA_VERSION = "showra.growth.journey-team-run.v1"
JOURNEY_ARTIFACT_SCHEMA_VERSION = "showra.growth.journey-agent-proposal.v1"
JOURNEY_PROVIDER_SCENARIO_REF = "sintera-slice3-journey-v1"
JOURNEY_STAGE_APPLICATION_VERSION = "journey-stage-application.v1"
# Kept only so already-issued retries remain readable and recoverable.
JOURNEY_PRE_APPLICATION_RECOVERY_MARKER = "JOURNEY_PRE_APPLICATION_RETRY_GRANTED"
JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER = "JOURNEY_VALIDATED_PREFIX_RETRY_GRANTED"


class JourneyTeamRunExecutionError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class PreparedJourneyTeamRun:
    organization_id: UUID
    team_id: UUID
    binding_id: UUID
    team_run_id: UUID
    campaign_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    temporal_run_id: str
    completed: bool


@dataclass(frozen=True, slots=True)
class JourneyTeamRunSummary:
    team_run_id: UUID
    campaign_id: UUID
    status: str
    outcome: str
    work_item_count: int
    artifact_count: int
    application_count: int
    result_refs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _WorkItemContract:
    work_type: str
    artifact_type: JourneyArtifactType
    agent_definition_version: str


_WORK_ITEM_CONTRACTS = {
    JourneyAgentRole.ACCOUNT_RESEARCHER: _WorkItemContract(
        work_type="DISCOVER_AND_SCREEN_ACCOUNTS",
        artifact_type=JourneyArtifactType.ACCOUNT_RESEARCH_PROPOSAL,
        agent_definition_version="showra_growth_account_researcher_v1",
    ),
    JourneyAgentRole.CONTENT_SPECIALIST: _WorkItemContract(
        work_type="PREPARE_PAGE_MESSAGE_AND_DELIVERY",
        artifact_type=JourneyArtifactType.CONTENT_PLAN,
        agent_definition_version="showra_growth_content_specialist_v1",
    ),
    JourneyAgentRole.EXPERIMENT_MANAGER: _WorkItemContract(
        work_type="SCHEDULE_BOUNDED_FOLLOWUP",
        artifact_type=JourneyArtifactType.EXPERIMENT_EXECUTION_PLAN,
        agent_definition_version="showra_growth_experiment_manager_v1",
    ),
    JourneyAgentRole.ENGAGEMENT_AGENT: _WorkItemContract(
        work_type="APPLY_EVENTS_AND_FOLLOWUP",
        artifact_type=JourneyArtifactType.ENGAGEMENT_PLAN,
        agent_definition_version="showra_growth_engagement_agent_v1",
    ),
}


def _fail(reason_code: str, message: str) -> None:
    raise JourneyTeamRunExecutionError(reason_code, message)


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _campaign_id_from_ref(value: str) -> UUID:
    prefix = "autopilot-campaign:"
    if not value.startswith(prefix):
        _fail("JOURNEY_CAMPAIGN_REF_INVALID", "campaign ref has an invalid prefix")
    identifier, separator, version = value.removeprefix(prefix).partition(":v")
    if not separator or not version.isdigit():
        _fail("JOURNEY_CAMPAIGN_REF_INVALID", "campaign ref has an invalid version")
    try:
        return UUID(identifier)
    except ValueError:
        _fail("JOURNEY_CAMPAIGN_REF_INVALID", "campaign ref has an invalid identifier")


def _workflow_id(campaign: AutopilotCampaign) -> str:
    return (
        f"showra-growth-journey:{campaign.team_id}:epoch-{campaign.activation_epoch}:"
        f"campaign-{campaign.id}:v1"
    )


_SETTLED_EXPERIMENT_STATUSES = {
    MarketExperimentStatus.PROMOTED,
    MarketExperimentStatus.ITERATING,
    MarketExperimentStatus.STOPPED,
    MarketExperimentStatus.INCONCLUSIVE,
}


def _assert_campaign_scope(
    campaign: AutopilotCampaign,
    *,
    allow_completed_campaign: bool = False,
) -> None:
    now = timezone.now()
    team = campaign.team
    binding = campaign.runtime_binding
    mandate = campaign.mandate
    scenario = campaign.scenario
    organization = campaign.organization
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
        _fail("TEAM_RUNTIME_INACTIVE", "company team or complete eight-role roster is inactive")
    if (
        campaign.execution_mode != ExecutionMode.DRY_RUN
        or not campaign.simulation
        or scenario is None
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or campaign.scenario_id != binding.scenario_id
    ):
        _fail("JOURNEY_SCENARIO_MISMATCH", "campaign is outside the active DRY_RUN scenario")
    if (
        binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state != RuntimeObservedState.RUNNING
        or binding.activation_epoch != campaign.activation_epoch
        or binding.generation != campaign.binding_generation
        or binding.task_queue != COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "campaign runtime binding is not current")
    if (
        mandate.status != MandateStatus.ACTIVE
        or mandate.id != campaign.mandate_id
        or mandate.version != campaign.mandate_version
        or binding.mandate_id != mandate.id
        or binding.mandate_version != mandate.version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "campaign Mandate is not current and ACTIVE")
    fresh_execution = (
        campaign.status == AutopilotCampaignStatus.RUNNING
        and campaign.completed_at is None
        and campaign.experiment_id is not None
        and campaign.experiment.status == MarketExperimentStatus.RUNNING
    )
    settled_replay = (
        allow_completed_campaign
        and campaign.status == AutopilotCampaignStatus.COMPLETED
        and campaign.completed_at is not None
        and campaign.experiment_id is not None
        and campaign.experiment.status in _SETTLED_EXPERIMENT_STATUSES
    )
    if not fresh_execution and not settled_replay:
        _fail("CAMPAIGN_NOT_RUNNABLE", "Slice 3 requires a RUNNING experiment campaign")


def _assert_existing_work_items(team_run: TeamRun, campaign: AutopilotCampaign) -> None:
    items = list(TeamWorkItem.objects.filter(team_run=team_run).order_by("assigned_role"))
    if len(items) != len(JOURNEY_AGENT_ORDER):
        _fail("JOURNEY_WORK_ITEM_SET_MISMATCH", "Journey TeamRun must have four work items")
    by_role = {item.assigned_role: item for item in items}
    if set(by_role) != {role.value for role in JOURNEY_AGENT_ORDER}:
        _fail("JOURNEY_WORK_ITEM_SET_MISMATCH", "Journey role set is incomplete")
    for role in JOURNEY_AGENT_ORDER:
        item = by_role[role.value]
        contract = _WORK_ITEM_CONTRACTS[role]
        if (
            item.organization_id != campaign.organization_id
            or item.execution_mode != campaign.execution_mode
            or item.scenario_id != campaign.scenario_id
            or item.correlation_id != campaign.correlation_id
            or item.subject_type != "AUTOPILOT_CAMPAIGN"
            or item.subject_id != campaign.id
            or item.work_type != contract.work_type
            or item.agent_definition_version != contract.agent_definition_version
            or item.required_artifact_schema
            != {
                "schema_version": JOURNEY_ARTIFACT_SCHEMA_VERSION,
                "artifact_type": contract.artifact_type.value,
            }
        ):
            _fail("JOURNEY_WORK_ITEM_SCOPE_MISMATCH", "Journey work item contract drifted")


def _renew_validated_expired_run(
    *,
    team_run: TeamRun,
) -> None:
    """Grant one bounded retry for an exactly validated committed prefix."""

    now = timezone.now()
    if team_run.deadline_at > now:
        return
    try:
        limits = JourneyRunLimitsV1.model_validate(team_run.limits)
    except ValueError:
        _fail("JOURNEY_TEAM_RUN_LIMITS_INVALID", "Journey TeamRun limits drifted")
    if (
        team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}
        or team_run.recovery_count
        >= limits.persistence_activity_attempts + limits.domain_activity_attempts
        or team_run.error_code
        not in {
            "",
            JOURNEY_PRE_APPLICATION_RECOVERY_MARKER,
            JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER,
        }
    ):
        _fail(
            "JOURNEY_TEAM_RUN_RECOVERY_EXHAUSTED",
            "expired Journey TeamRun has no remaining bounded recovery",
        )
    from growth_runtime.journey_django_port import (
        JourneyRuntimePersistenceConflict,
        validate_journey_recovery_prefix,
    )

    try:
        validate_journey_recovery_prefix(team_run_id=team_run.id)
    except JourneyRuntimePersistenceConflict as exc:
        _fail(
            "JOURNEY_TEAM_RUN_RECOVERY_UNSAFE",
            f"expired Journey TeamRun prefix failed validation: {exc.reason_code}",
        )
    items = list(
        TeamWorkItem.objects.select_for_update().filter(team_run=team_run).order_by("priority")
    )
    renewed_deadline = now + timedelta(seconds=limits.deadline_seconds)
    team_run.deadline_at = renewed_deadline
    team_run.recovery_count += 1
    team_run.error_code = JOURNEY_VALIDATED_PREFIX_RECOVERY_MARKER
    team_run.save(update_fields=["deadline_at", "recovery_count", "error_code", "updated_at"])
    for item in items:
        update_fields = ["deadline_at", "updated_at"]
        item.deadline_at = renewed_deadline
        if item.status != TeamWorkItemStatus.SUCCEEDED:
            item.not_before = now
            update_fields.append("not_before")
        item.save(update_fields=update_fields)


@transaction.atomic
def prepare_journey_team_run(
    *,
    organization_id: UUID,
    campaign_id: UUID,
) -> PreparedJourneyTeamRun:
    try:
        campaign = (
            AutopilotCampaign.objects.select_for_update(of=("self",))
            .select_related(
                "organization",
                "team",
                "mandate",
                "runtime_binding",
                "scenario",
                "experiment",
                "product_snapshot__portfolio_snapshot",
            )
            .get(id=campaign_id, organization_id=organization_id)
        )
    except AutopilotCampaign.DoesNotExist:
        _fail("JOURNEY_CAMPAIGN_NOT_FOUND", "campaign was not found in the organization")
    workflow_id = _workflow_id(campaign)
    existing = TeamRun.objects.select_for_update().filter(child_workflow_id=workflow_id).first()
    # A terminal Experiment may replay its immutable Journey receipt, but it
    # may never create a new TeamRun.  The completed Campaign is admitted only
    # when the exact stable workflow already owns a completed TeamRun; all
    # lineage and usage fields are checked below before the receipt is reused.
    allow_completed_campaign = (
        campaign.status == AutopilotCampaignStatus.COMPLETED
        and existing is not None
        and existing.status == TeamRunStatus.COMPLETED
    )
    _assert_campaign_scope(
        campaign,
        allow_completed_campaign=allow_completed_campaign,
    )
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
            or existing.usage.get("schema_version") != JOURNEY_RUN_SCHEMA_VERSION
            or existing.usage.get("campaign_id") != str(campaign.id)
            or existing.usage.get("provider_scenario_ref") != JOURNEY_PROVIDER_SCENARIO_REF
        ):
            _fail("JOURNEY_TEAM_RUN_SCOPE_MISMATCH", "existing TeamRun crossed campaign scope")
        _assert_existing_work_items(existing, campaign)
        if existing.status != TeamRunStatus.COMPLETED:
            _renew_validated_expired_run(team_run=existing)
        return PreparedJourneyTeamRun(
            organization_id=organization_id,
            team_id=campaign.team_id,
            binding_id=campaign.runtime_binding_id,
            team_run_id=existing.id,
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
            "schema_version": JOURNEY_RUN_SCHEMA_VERSION,
            "campaign_id": str(campaign.id),
            "provider_scenario_ref": JOURNEY_PROVIDER_SCENARIO_REF,
            "journey_stage_receipts": {},
        },
        deadline_at=deadline,
    )
    parent: TeamWorkItem | None = None
    for priority, role in enumerate(JOURNEY_AGENT_ORDER, start=1):
        contract = _WORK_ITEM_CONTRACTS[role]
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
                f"market-experiment:{campaign.experiment_id}:v{campaign.experiment.version}",
                f"product-market-hypothesis:{campaign.hypothesis_id}:v{campaign.hypothesis.version}",
                f"growth-product-snapshot:{campaign.product_snapshot_id}",
            ],
            required_artifact_schema={
                "schema_version": JOURNEY_ARTIFACT_SCHEMA_VERSION,
                "artifact_type": contract.artifact_type.value,
            },
            idempotency_key=f"journey-work-item:{team_run.id}:{role.value.lower()}:v1",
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
    return PreparedJourneyTeamRun(
        organization_id=organization_id,
        team_id=campaign.team_id,
        binding_id=campaign.runtime_binding_id,
        team_run_id=team_run.id,
        campaign_id=campaign.id,
        temporal_namespace=campaign.runtime_binding.temporal_namespace,
        task_queue=campaign.runtime_binding.task_queue,
        workflow_id=team_run.child_workflow_id,
        temporal_run_id="",
        completed=False,
    )


@transaction.atomic
def record_journey_temporal_run_id(*, team_run_id: UUID, temporal_run_id: str) -> None:
    if not temporal_run_id.strip():
        _fail("TEMPORAL_RUN_ID_INVALID", "Temporal run ID must be non-empty")
    try:
        team_run = TeamRun.objects.select_for_update().get(id=team_run_id)
    except TeamRun.DoesNotExist:
        _fail("JOURNEY_TEAM_RUN_NOT_FOUND", "Journey TeamRun was not found")
    if team_run.child_workflow_run_id and team_run.child_workflow_run_id != temporal_run_id:
        _fail("TEMPORAL_RUN_ID_CONFLICT", "TeamRun points to another Temporal run")
    if not team_run.child_workflow_run_id:
        team_run.child_workflow_run_id = temporal_run_id
        team_run.save(update_fields=["child_workflow_run_id", "updated_at"])


def _summary(team_run: TeamRun) -> JourneyTeamRunSummary:
    try:
        campaign_id = UUID(team_run.usage["campaign_id"])
    except (KeyError, TypeError, ValueError):
        _fail("JOURNEY_TEAM_RUN_USAGE_INVALID", "TeamRun has no pinned campaign")
    return JourneyTeamRunSummary(
        team_run_id=team_run.id,
        campaign_id=campaign_id,
        status=team_run.status,
        outcome=team_run.outcome,
        work_item_count=team_run.work_items.count(),
        artifact_count=team_run.artifacts.count(),
        application_count=ArtifactApplication.objects.filter(
            artifact__team_run=team_run,
            application_type__startswith="JOURNEY_STAGE_",
        ).count(),
        result_refs=tuple(team_run.result_refs),
    )


def journey_team_run_summary(*, team_run_id: UUID) -> JourneyTeamRunSummary:
    try:
        team_run = TeamRun.objects.get(id=team_run_id)
    except TeamRun.DoesNotExist:
        _fail("JOURNEY_TEAM_RUN_NOT_FOUND", "Journey TeamRun was not found")
    return _summary(team_run)


@transaction.atomic
def apply_and_finalize_journey_team_run(
    *,
    temporal_result: JourneyRunResultV1,
) -> JourneyTeamRunSummary:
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
                "experiment",
            )
            .get(id=_campaign_id_from_ref(temporal_result.campaign_ref))
        )
    except (TeamRun.DoesNotExist, AutopilotCampaign.DoesNotExist):
        _fail("JOURNEY_COMPLETION_SCOPE_NOT_FOUND", "Temporal result scope was not found")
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
        or temporal_result.external_side_effect_count != 0
    ):
        _fail("JOURNEY_COMPLETION_SCOPE_MISMATCH", "Temporal result crossed TeamRun scope")
    if not temporal_result.accepted or temporal_result.reason_codes != (
        "DRY_RUN_JOURNEY_ACCEPTED",
    ):
        _fail("JOURNEY_THRESHOLDS_NOT_ACCEPTED", "Temporal result did not pass Slice 3")
    if (
        temporal_result.journey_count != 8
        or temporal_result.delivery_count != 6
        or temporal_result.followup_count != 1
        or temporal_result.handoff_count < 2
        or temporal_result.suppression_count != 1
        or tuple(temporal_result.agent_execution_order) != JOURNEY_AGENT_ORDER
        or len(temporal_result.artifact_refs) != 4
        or len(temporal_result.stage_receipts) != 4
    ):
        _fail("JOURNEY_COMPLETION_COUNT_MISMATCH", "Temporal result counts drifted")

    items = list(TeamWorkItem.objects.select_for_update().filter(team_run=team_run))
    artifacts = list(AgentArtifact.objects.filter(team_run=team_run))
    applications = list(
        ArtifactApplication.objects.filter(
            artifact__team_run=team_run,
            application_type__startswith="JOURNEY_STAGE_",
        )
    )
    if (
        len(items) != 4
        or any(item.status != TeamWorkItemStatus.SUCCEEDED for item in items)
        or len(artifacts) != 4
        or any(item.status != AgentArtifactStatus.ACCEPTED for item in artifacts)
        or len(applications) != 4
    ):
        _fail("JOURNEY_PERSISTENCE_INCOMPLETE", "work items/artifacts/applications are incomplete")
    expected_artifact_refs = {item.artifact_ref for item in temporal_result.artifact_refs}
    persisted_artifact_refs = {f"agent-artifact:{item.id}" for item in artifacts}
    if expected_artifact_refs != persisted_artifact_refs:
        _fail("JOURNEY_ARTIFACT_RESULT_MISMATCH", "Temporal Artifact refs differ from PostgreSQL")

    result_refs = [
        temporal_result.campaign_ref,
        *(item.receipt_ref for item in temporal_result.stage_receipts),
        *(item.artifact_ref for item in temporal_result.artifact_refs),
    ]
    if team_run.status == TeamRunStatus.COMPLETED:
        if team_run.outcome != TeamRunOutcome.PROGRESSED or team_run.result_refs != result_refs:
            _fail("JOURNEY_COMPLETION_CONFLICT", "completed TeamRun result drifted")
        return _summary(team_run)
    if team_run.status != TeamRunStatus.RUNNING:
        _fail("JOURNEY_TEAM_RUN_NOT_RUNNING", "only an admitted RUNNING TeamRun can complete")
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
    return _summary(team_run)
