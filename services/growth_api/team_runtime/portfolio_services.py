from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from growth_runtime.portfolio_contracts import (
    PORTFOLIO_AGENT_ORDER,
    PortfolioAgentRole,
    PortfolioRunResultV1,
    PortfolioSelectionDecision,
)
from growth_runtime.portfolio_names import PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1
from organizations.models import (
    Organization,
    OrganizationStatus,
    OrganizationType,
)
from portfolio.hypothesis_services import (
    HypothesisApplicationResult,
    apply_product_market_hypothesis_artifacts,
)
from portfolio.models import (
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    ProductSnapshot,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    ArtifactApplication,
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunOutcome,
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

EXPECTED_ASSESSMENT_COUNTS = {
    ProductPromotionStatus.READY: 6,
    ProductPromotionStatus.REVIEW_REQUIRED: 6,
    ProductPromotionStatus.NOT_READY: 38,
}
EXPECTED_SELECTED_MODEL_NUMBER = "PM-BATCH-G-01"
PORTFOLIO_PRE_ARTIFACT_RECOVERY_MARKER = "PORTFOLIO_PRE_ARTIFACT_RECOVERY_AUTHORIZED"


class PortfolioTeamRunExecutionError(ValueError):
    """A persisted Slice 2 runtime fence or completion result is unsafe."""

    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


@dataclass(frozen=True, slots=True)
class PreparedPortfolioTeamRun:
    organization_id: UUID
    team_id: UUID
    binding_id: UUID
    team_run_id: UUID
    temporal_namespace: str
    task_queue: str
    workflow_id: str
    temporal_run_id: str
    completed: bool


def _fail(reason_code: str, message: str) -> None:
    raise PortfolioTeamRunExecutionError(reason_code, message)


def _assert_control_scope(
    *,
    organization: Organization,
    team: CompanyGrowthTeam,
    mandate: GrowthMandate,
    binding: TeamRuntimeBinding,
    team_run: TeamRun,
    scenario: SimulationScenario,
) -> None:
    now = timezone.now()
    if (
        organization.type != OrganizationType.SUPPLIER
        or organization.status != OrganizationStatus.ACTIVE
    ):
        _fail("ORGANIZATION_NOT_ACTIVE_SUPPLIER", "organization is not an active supplier")
    if (
        team.organization_id != organization.id
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
    ):
        _fail("TEAM_RUNTIME_INACTIVE", "team does not own the active runtime binding")
    if (
        mandate.organization_id != organization.id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != ExecutionMode.DRY_RUN
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != team_run.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _fail("MANDATE_FENCE_MISMATCH", "pinned DRY_RUN mandate is not effective and ACTIVE")
    if (
        scenario.organization_id != organization.id
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or scenario.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.expected_product_count != 50
    ):
        _fail("SCENARIO_FENCE_MISMATCH", "scenario is not the active frozen Slice 2 scenario")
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
        or binding.task_queue != PORTFOLIO_OFFLINE_REPLAY_TASK_QUEUE_V1
    ):
        _fail("RUNTIME_BINDING_FENCE_MISMATCH", "runtime binding lineage drifted")
    if (
        team_run.organization_id != organization.id
        or team_run.team_id != team.id
        or team_run.runtime_binding_id != binding.id
        or team_run.mandate_id != mandate.id
        or team_run.execution_mode != ExecutionMode.DRY_RUN
        or not team_run.simulation
        or team_run.scenario_id != scenario.id
        or team_run.correlation_id != binding.correlation_id
        or team_run.portfolio_snapshot_id is None
        or team_run.child_workflow_id != f"growth-team-run:portfolio-scan:{binding.id}:v1"
    ):
        _fail("TEAM_RUN_SCOPE_MISMATCH", "TeamRun crossed its pinned Slice 2 scope")


def _renew_pristine_expired_run(*, team_run: TeamRun, now) -> None:
    """Allow one bounded infrastructure retry before any role has started.

    Temporal keeps the workflow ID as the duplicate-execution fence.  The
    database retry is deliberately narrower: no Artifact, no attempted WorkItem,
    and no previously receipted Temporal run may exist.  ``error_code`` carries
    the one-shot authorization marker; ``recovery_count`` remains reserved for
    the generic runtime recovery protocol.
    """

    if team_run.deadline_at > now:
        return
    work_items = list(
        TeamWorkItem.objects.select_for_update().filter(team_run=team_run).order_by("assigned_role")
    )
    expected_roles = {role.value for role in PORTFOLIO_AGENT_ORDER}
    if team_run.error_code == PORTFOLIO_PRE_ARTIFACT_RECOVERY_MARKER:
        _fail(
            "TEAM_RUN_RECOVERY_EXHAUSTED",
            "expired TeamRun exhausted its one infrastructure recovery",
        )
    pristine = (
        len(work_items) == len(expected_roles)
        and {item.assigned_role for item in work_items} == expected_roles
        and not team_run.child_workflow_run_id
        and not team_run.error_code
        and not team_run.artifacts.exists()
        and all(
            item.status == TeamWorkItemStatus.QUEUED
            and item.attempt_count == 0
            and not item.output_artifact_ids
            and not item.error_code
            and not item.artifacts.exists()
            for item in work_items
        )
    )
    if not pristine:
        _fail(
            "TEAM_RUN_RECOVERY_UNSAFE",
            "expired TeamRun has execution evidence and cannot be renewed",
        )
    deadline_seconds = int(team_run.limits.get("deadline_seconds", 0))
    if deadline_seconds < 30 or deadline_seconds > 120:
        _fail("TEAM_RUN_LIMITS_INVALID", "deadline_seconds must be between 30 and 120")

    renewed_deadline = now + timedelta(seconds=deadline_seconds)
    team_run.deadline_at = renewed_deadline
    team_run.error_code = PORTFOLIO_PRE_ARTIFACT_RECOVERY_MARKER
    team_run.save(update_fields=["deadline_at", "error_code", "updated_at"])
    for item in work_items:
        item.not_before = now
        item.deadline_at = renewed_deadline
        item.save(update_fields=["not_before", "deadline_at", "updated_at"])


@transaction.atomic
def prepare_portfolio_team_run(
    *,
    organization_slug: str,
) -> PreparedPortfolioTeamRun:
    try:
        organization = Organization.objects.select_for_update().get(slug=organization_slug)
        team = CompanyGrowthTeam.objects.select_for_update().get(
            organization=organization,
            status__in=[TeamStatus.ACTIVE, TeamStatus.PAUSED, TeamStatus.DEGRADED],
        )
        if team.active_runtime_binding_id is None:
            _fail("TEAM_RUNTIME_MISSING", "team has no active runtime binding")
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            pk=team.active_runtime_binding_id
        )
        mandate = GrowthMandate.objects.select_for_update().get(pk=binding.mandate_id)
        if binding.scenario_id is None:
            _fail("SCENARIO_MISSING", "OFFLINE_REPLAY binding has no scenario")
        scenario = SimulationScenario.objects.select_for_update().get(pk=binding.scenario_id)
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        GrowthMandate.DoesNotExist,
        SimulationScenario.DoesNotExist,
    ) as exc:
        raise PortfolioTeamRunExecutionError(
            "PORTFOLIO_RUNTIME_NOT_FOUND",
            "the scan-only Slice 2 runtime graph was not found",
        ) from exc

    runs = list(
        TeamRun.objects.select_for_update()
        .filter(
            organization=organization,
            team=team,
            runtime_binding=binding,
            scenario_id=scenario.id,
            child_workflow_id=f"growth-team-run:portfolio-scan:{binding.id}:v1",
        )
        .exclude(portfolio_snapshot_id__isnull=True)
        .order_by("created_at")
    )
    if len(runs) != 1:
        _fail("TEAM_RUN_SET_INVALID", "expected exactly one scanned Slice 2 TeamRun")
    team_run = runs[0]
    _assert_control_scope(
        organization=organization,
        team=team,
        mandate=mandate,
        binding=binding,
        team_run=team_run,
        scenario=scenario,
    )

    if team_run.status == TeamRunStatus.COMPLETED:
        return PreparedPortfolioTeamRun(
            organization_id=organization.id,
            team_id=team.id,
            binding_id=binding.id,
            team_run_id=team_run.id,
            temporal_namespace=binding.temporal_namespace,
            task_queue=binding.task_queue,
            workflow_id=team_run.child_workflow_id,
            temporal_run_id=team_run.child_workflow_run_id,
            completed=True,
        )
    if team_run.status not in {TeamRunStatus.QUEUED, TeamRunStatus.RUNNING}:
        _fail("TEAM_RUN_TERMINAL", f"TeamRun cannot run from {team_run.status}")
    if binding.desired_state != RuntimeDesiredState.RUNNING:
        _fail("RUNTIME_NOT_RUNNING", "pause or stop prevents new portfolio work")
    if binding.observed_state == RuntimeObservedState.PROVISIONED:
        now = timezone.now()
        binding.observed_state = RuntimeObservedState.STARTING
        binding.started_at = binding.started_at or now
        binding.last_heartbeat_at = now
        binding.save(
            update_fields=[
                "observed_state",
                "started_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )
    elif binding.observed_state not in {
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }:
        _fail(
            "RUNTIME_OBSERVED_STATE_BLOCKED",
            f"runtime cannot start from {binding.observed_state}",
        )
    now = timezone.now()
    if team_run.status == TeamRunStatus.QUEUED:
        work_items = list(
            TeamWorkItem.objects.select_for_update()
            .filter(team_run=team_run)
            .order_by("assigned_role")
        )
        expected_roles = {role.value for role in PORTFOLIO_AGENT_ORDER}
        if (
            len(work_items) != len(expected_roles)
            or {item.assigned_role for item in work_items} != expected_roles
            or team_run.artifacts.exists()
            or any(
                item.status != TeamWorkItemStatus.QUEUED
                or item.attempt_count != 0
                or item.output_artifact_ids
                or item.error_code
                or item.artifacts.exists()
                for item in work_items
            )
        ):
            _fail(
                "TEAM_RUN_START_UNSAFE",
                "QUEUED TeamRun has execution evidence or an invalid WorkItem set",
            )
        deadline_seconds = int(team_run.limits.get("deadline_seconds", 0))
        if deadline_seconds < 30 or deadline_seconds > 120:
            _fail("TEAM_RUN_LIMITS_INVALID", "deadline_seconds must be between 30 and 120")
        deadline_at = now + timedelta(seconds=deadline_seconds)
        team_run.status = TeamRunStatus.RUNNING
        team_run.started_at = team_run.started_at or now
        team_run.deadline_at = deadline_at
        team_run.save(update_fields=["status", "started_at", "deadline_at", "updated_at"])
        for item in work_items:
            item.not_before = now
            item.deadline_at = deadline_at
            item.save(update_fields=["not_before", "deadline_at", "updated_at"])
    else:
        _renew_pristine_expired_run(team_run=team_run, now=now)

    return PreparedPortfolioTeamRun(
        organization_id=organization.id,
        team_id=team.id,
        binding_id=binding.id,
        team_run_id=team_run.id,
        temporal_namespace=binding.temporal_namespace,
        task_queue=binding.task_queue,
        workflow_id=team_run.child_workflow_id,
        temporal_run_id=team_run.child_workflow_run_id,
        completed=False,
    )


@transaction.atomic
def record_portfolio_temporal_run_id(
    *,
    team_run_id: UUID,
    temporal_run_id: str,
) -> None:
    if not temporal_run_id:
        return
    team_run = TeamRun.objects.select_for_update().get(pk=team_run_id)
    if team_run.child_workflow_run_id and team_run.child_workflow_run_id != temporal_run_id:
        _fail("TEMPORAL_RUN_ID_CONFLICT", "TeamRun already points to another Temporal run")
    if not team_run.child_workflow_run_id:
        team_run.child_workflow_run_id = temporal_run_id
        team_run.save(update_fields=["child_workflow_run_id", "updated_at"])


def _artifact_ids_by_role(result: PortfolioRunResultV1) -> dict[PortfolioAgentRole, UUID]:
    if (
        result.decision.decision != PortfolioSelectionDecision.SELECT
        or not result.decision.requires_application_service
        or result.agent_execution_order != PORTFOLIO_AGENT_ORDER
        or len(result.artifact_refs) != 4
        or result.provider_call_count != 0
        or result.external_side_effect_count != 0
        or result.hypothesis_write_count != 0
        or result.state_transition_count != 0
        or result.budget_mutation_count != 0
    ):
        _fail("TEMPORAL_RESULT_REJECTED", "Temporal result crossed the Slice 2 boundary")
    artifact_ids: dict[PortfolioAgentRole, UUID] = {}
    for receipt in result.artifact_refs:
        prefix = "agent-artifact:"
        if not receipt.artifact_ref.startswith(prefix):
            _fail("ARTIFACT_REF_INVALID", "Temporal Artifact ref has the wrong namespace")
        try:
            artifact_id = UUID(receipt.artifact_ref.removeprefix(prefix))
        except ValueError as exc:
            raise PortfolioTeamRunExecutionError(
                "ARTIFACT_REF_INVALID",
                "Temporal Artifact ref is not a UUID",
            ) from exc
        artifact_ids[receipt.producer_role] = artifact_id
    if set(artifact_ids) != set(PORTFOLIO_AGENT_ORDER):
        _fail("ARTIFACT_ROLE_SET_INVALID", "Temporal result does not contain all four roles")
    return artifact_ids


def _result_refs(
    *,
    temporal_result: PortfolioRunResultV1,
    application: HypothesisApplicationResult,
) -> list[dict[str, Any]]:
    return [
        {
            "type": "TEMPORAL_PORTFOLIO_RESULT",
            "schema_version": temporal_result.schema_version,
            "decision": temporal_result.decision.decision.value,
            "artifact_refs": [item.artifact_ref for item in temporal_result.artifact_refs],
        },
        {
            "type": "PRODUCT_MARKET_HYPOTHESIS_SET",
            "ids": [str(value) for value in application.hypothesis_ids],
        },
        {
            "type": "SELECTED_PRODUCT_MARKET_HYPOTHESIS",
            "id": str(application.selected_hypothesis_id),
        },
        {
            "type": "OPPORTUNITY_BACKLOG_ITEM",
            "id": str(application.opportunity_backlog_item_id),
        },
    ]


@transaction.atomic
def apply_and_finalize_portfolio_team_run(
    *,
    temporal_result: PortfolioRunResultV1,
) -> HypothesisApplicationResult:
    artifact_ids = _artifact_ids_by_role(temporal_result)
    try:
        team_run = TeamRun.objects.select_for_update().get(pk=UUID(temporal_result.team_run_id))
        organization = Organization.objects.select_for_update().get(pk=team_run.organization_id)
        team = CompanyGrowthTeam.objects.select_for_update().get(pk=team_run.team_id)
        binding = TeamRuntimeBinding.objects.select_for_update().get(pk=team_run.runtime_binding_id)
        mandate = GrowthMandate.objects.select_for_update().get(pk=team_run.mandate_id)
        if team_run.scenario_id is None:
            _fail("SCENARIO_MISSING", "TeamRun has no scenario")
        scenario = SimulationScenario.objects.select_for_update().get(pk=team_run.scenario_id)
    except (
        ValueError,
        TeamRun.DoesNotExist,
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
        GrowthMandate.DoesNotExist,
        SimulationScenario.DoesNotExist,
    ) as exc:
        raise PortfolioTeamRunExecutionError(
            "TEMPORAL_RESULT_SCOPE_NOT_FOUND",
            "Temporal result does not resolve to a persisted TeamRun",
        ) from exc

    _assert_control_scope(
        organization=organization,
        team=team,
        mandate=mandate,
        binding=binding,
        team_run=team_run,
        scenario=scenario,
    )
    if (
        temporal_result.organization_id != str(organization.id)
        or temporal_result.team_id != str(team.id)
        or temporal_result.runtime_binding_id != str(binding.id)
        or temporal_result.activation_epoch != binding.activation_epoch
        or temporal_result.binding_generation != binding.generation
        or temporal_result.scenario_id != str(scenario.id)
        or temporal_result.scenario_version != scenario.version
        or temporal_result.scenario_content_hash != scenario.content_hash.removeprefix("sha256:")
    ):
        _fail("TEMPORAL_RESULT_LINEAGE_MISMATCH", "Temporal result lineage drifted")
    if binding.desired_state != RuntimeDesiredState.RUNNING or binding.observed_state not in {
        RuntimeObservedState.STARTING,
        RuntimeObservedState.RUNNING,
    }:
        _fail("RUNTIME_FENCE_CLOSED", "pause or stop won the application race")
    if team_run.status not in {TeamRunStatus.RUNNING, TeamRunStatus.COMPLETED}:
        _fail("TEAM_RUN_NOT_ADMITTED", "Artifact application requires an admitted TeamRun")

    artifacts = list(
        AgentArtifact.objects.select_for_update().filter(
            team_run=team_run,
            id__in=artifact_ids.values(),
        )
    )
    if len(artifacts) != 4 or any(
        artifact.status != AgentArtifactStatus.ACCEPTED for artifact in artifacts
    ):
        _fail("ACCEPTED_ARTIFACT_SET_MISSING", "four ACCEPTED Artifacts are required")

    application = apply_product_market_hypothesis_artifacts(
        organization_id=organization.id,
        team_run_id=team_run.id,
        portfolio_strategist_artifact_id=artifact_ids[PortfolioAgentRole.PORTFOLIO_STRATEGIST],
        market_research_artifact_id=artifact_ids[PortfolioAgentRole.MARKET_RESEARCHER],
        risk_review_artifact_id=artifact_ids[PortfolioAgentRole.RISK_REVIEWER],
        growth_lead_artifact_id=artifact_ids[PortfolioAgentRole.GROWTH_LEAD],
    )
    expected_result_refs = _result_refs(
        temporal_result=temporal_result,
        application=application,
    )
    usage = {
        "schema_version": "showra.growth.portfolio-run-usage.v1",
        "agents": [item.model_dump(mode="json") for item in temporal_result.usage],
    }
    now = timezone.now()
    if team_run.status == TeamRunStatus.COMPLETED:
        if (
            team_run.outcome != TeamRunOutcome.PROGRESSED
            or team_run.result_refs != expected_result_refs
            or team_run.usage != usage
        ):
            _fail("TEAM_RUN_COMPLETION_CONFLICT", "completed TeamRun result drifted")
    else:
        team_run.status = TeamRunStatus.COMPLETED
        team_run.outcome = TeamRunOutcome.PROGRESSED
        team_run.result_refs = expected_result_refs
        team_run.usage = usage
        team_run.error_code = ""
        team_run.completed_at = now
        team_run.save(
            update_fields=[
                "status",
                "outcome",
                "result_refs",
                "usage",
                "error_code",
                "completed_at",
                "updated_at",
            ]
        )
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.last_heartbeat_at = now
    binding.save(update_fields=["observed_state", "last_heartbeat_at", "updated_at"])
    team.last_team_run = team_run
    team.last_progress_at = now
    team.status = TeamStatus.ACTIVE
    team.save(update_fields=["last_team_run", "last_progress_at", "status", "updated_at"])
    return application


def portfolio_team_run_summary(
    *,
    organization_slug: str,
    team_run_id: UUID,
    historical_replay: bool = False,
) -> dict[str, Any]:
    try:
        organization = Organization.objects.get(slug=organization_slug)
        team = CompanyGrowthTeam.objects.get(organization=organization)
        team_run = TeamRun.objects.select_related(
            "runtime_binding",
            "mandate",
        ).get(
            id=team_run_id,
            organization=organization,
            team=team,
            status=TeamRunStatus.COMPLETED,
        )
        scenario = SimulationScenario.objects.get(
            id=team_run.scenario_id,
            organization=organization,
        )
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        TeamRun.DoesNotExist,
        TeamRun.MultipleObjectsReturned,
        SimulationScenario.DoesNotExist,
    ) as exc:
        raise PortfolioTeamRunExecutionError(
            "COMPLETED_TEAM_RUN_NOT_FOUND",
            "the pinned completed Slice 2 TeamRun is required",
        ) from exc
    _assert_control_scope(
        organization=organization,
        team=team,
        mandate=team_run.mandate,
        binding=team_run.runtime_binding,
        team_run=team_run,
        scenario=scenario,
    )

    assessment_counts = Counter(
        ProductPromotionAssessment.objects.filter(team_run=team_run).values_list(
            "status", flat=True
        )
    )
    if dict(assessment_counts) != EXPECTED_ASSESSMENT_COUNTS:
        _fail("ASSESSMENT_SUMMARY_MISMATCH", "readiness counts drifted from 6/6/38")
    artifacts = list(AgentArtifact.objects.filter(team_run=team_run))
    hypotheses = list(
        ProductMarketHypothesis.objects.select_related("product_snapshot").filter(
            team=team,
            scenario_id=team_run.scenario_id,
            mandate_id=team_run.mandate_id,
            portfolio_snapshot_id=team_run.portfolio_snapshot_id,
        )
    )
    selected_refs = [
        ref
        for ref in team_run.result_refs
        if isinstance(ref, dict) and ref.get("type") == "SELECTED_PRODUCT_MARKET_HYPOTHESIS"
    ]
    try:
        selected_hypothesis_id = UUID(selected_refs[0]["id"])
    except (IndexError, KeyError, TypeError, ValueError) as exc:
        raise PortfolioTeamRunExecutionError(
            "SELECTED_HYPOTHESIS_RESULT_REF_INVALID",
            "completed TeamRun must pin one selected hypothesis result ref",
        ) from exc
    allowed_pinned_statuses = {
        ProductMarketHypothesisStatus.SELECTED,
        ProductMarketHypothesisStatus.TESTING,
    }
    if historical_replay:
        # The immutable Portfolio receipt remains valid after its pinned
        # winner advances through a receipted Experiment graduation.  This is
        # intentionally available only to the already-completed replay path;
        # a fresh Portfolio application must still produce SELECTED/TESTING.
        allowed_pinned_statuses.add(ProductMarketHypothesisStatus.VALIDATED)
    active = [
        hypothesis for hypothesis in hypotheses if hypothesis.status in allowed_pinned_statuses
    ]
    pinned = next(
        (hypothesis for hypothesis in hypotheses if hypothesis.id == selected_hypothesis_id),
        None,
    )
    backlog_items = list(
        OpportunityBacklogItem.objects.filter(
            last_team_run=team_run,
            hypothesis_id__in=[hypothesis.id for hypothesis in hypotheses],
        )
    )
    hypothesis_ids = [hypothesis.id for hypothesis in hypotheses]
    application_count = ArtifactApplication.objects.filter(
        artifact__team_run=team_run,
        target_entity_id__in=hypothesis_ids,
    ).count()
    if (
        len(artifacts) != 4
        or any(artifact.status != AgentArtifactStatus.ACCEPTED for artifact in artifacts)
        or len(hypotheses) != 6
        or len(selected_refs) != 1
        or len(active) != 1
        or pinned is None
        or active[0].id != selected_hypothesis_id
        or pinned.status not in allowed_pinned_statuses
        or pinned.product_snapshot.model_number != EXPECTED_SELECTED_MODEL_NUMBER
        or len(backlog_items) != 1
        or backlog_items[0].hypothesis_id != selected_hypothesis_id
        or application_count != 24
        or ProductSnapshot.objects.filter(
            portfolio_snapshot_id=team_run.portfolio_snapshot_id
        ).count()
        != 12
    ):
        _fail("SLICE2_COMPLETION_SUMMARY_MISMATCH", "completed Slice 2 graph is incomplete")
    for artifact in artifacts:
        payload = artifact.structured_payload
        for counter in (
            "account_research_count",
            "hypothesis_write_count",
            "state_transition_count",
            "budget_mutation_count",
            "provider_call_count",
            "external_side_effect_count",
        ):
            if payload.get(counter, 0) != 0:
                _fail("ARTIFACT_SIDE_EFFECT_REPORTED", f"Artifact reports non-zero {counter}")

    return {
        "schema_version": "showra.growth.sintera-slice2-team-run.v1",
        "organization_slug": organization.slug,
        "organization_id": str(organization.id),
        "team_id": str(team.id),
        "runtime_binding_id": str(team_run.runtime_binding_id),
        "team_run_id": str(team_run.id),
        "execution_mode": ExecutionMode.DRY_RUN,
        "execution_profile": ExecutionProfile.OFFLINE_REPLAY,
        "team_run_status": team_run.status,
        "product_count": sum(assessment_counts.values()),
        "readiness": {
            ProductPromotionStatus.READY: assessment_counts[ProductPromotionStatus.READY],
            ProductPromotionStatus.REVIEW_REQUIRED: assessment_counts[
                ProductPromotionStatus.REVIEW_REQUIRED
            ],
            ProductPromotionStatus.NOT_READY: assessment_counts[ProductPromotionStatus.NOT_READY],
        },
        "detail_load_count": 12,
        "artifact_count": len(artifacts),
        "hypothesis_count": len(hypotheses),
        "selected_model_number": pinned.product_snapshot.model_number,
        "selected_hypothesis_id": str(pinned.id),
        "opportunity_backlog_count": len(backlog_items),
        "artifact_application_count": application_count,
        "provider_call_count": 0,
        "external_side_effect_count": 0,
    }
