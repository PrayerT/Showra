"""Django/PostgreSQL adapter for the Autopilot root Portfolio stage."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from experiments.clock_services import reconcile_legacy_dry_run_clock_checkpoints
from experiments.graduation_policy import GraduationDecisionKind
from experiments.graduation_services import graduate_dry_run_experiment
from experiments.models import (
    AutopilotCampaign,
    GraduationDecision,
    GrowthProgram,
    MarketExperiment,
)
from experiments.program_campaign_services import create_dry_run_growth_program_campaign
from experiments.services import create_dry_run_experiment_campaign
from organizations.models import Organization, OrganizationStatus, OrganizationType
from portfolio.models import (
    ProductMarketHypothesis,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.journey_services import (
    apply_and_finalize_journey_team_run,
    prepare_journey_team_run,
    record_journey_temporal_run_id,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from team_runtime.portfolio_services import (
    apply_and_finalize_portfolio_team_run,
    portfolio_team_run_summary,
    prepare_portfolio_team_run,
    record_portfolio_temporal_run_id,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate, MandateStatus, TeamStatus

from .autopilot_contracts import (
    AutopilotExperimentCompletionReceiptV1,
    AutopilotExperimentCompletionRequestV1,
    AutopilotExperimentDisposition,
    AutopilotExperimentPlanRequestV1,
    AutopilotExperimentPlanV1,
    AutopilotPortfolioCompletionReceiptV1,
    AutopilotPortfolioCompletionRequestV1,
    AutopilotPortfolioDisposition,
    AutopilotPortfolioPlanRequestV1,
    AutopilotPortfolioPlanV1,
    AutopilotProgramDisposition,
    AutopilotProgramPlanRequestV1,
    AutopilotProgramPlanV1,
    AutopilotProgramStartedReceiptV1,
    AutopilotProgramStartedRequestV1,
)
from .journey_django_port import build_journey_run_input
from .portfolio_django_port import build_portfolio_run_input
from .program_supervisor_django_port import (
    build_program_supervisor_input_v2,
    record_program_supervisor_started_v2,
)

INITIAL_EXPERIMENT_TARGET_COUNT = 10
INITIAL_EXPERIMENT_BUDGET = Decimal("80.00")
INITIAL_PROGRAM_CAMPAIGN_BUDGET = Decimal("20.00")


class AutopilotRuntimePersistenceConflict(RuntimeError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _reject(reason_code: str, message: str) -> None:
    raise AutopilotRuntimePersistenceConflict(reason_code, message)


def _uuid(value: str, *, field: str) -> UUID:
    try:
        return UUID(value)
    except (TypeError, ValueError) as exc:
        raise AutopilotRuntimePersistenceConflict(
            "AUTOPILOT_REF_INVALID",
            f"{field} is not a UUID",
        ) from exc


def _mandate_id(request: AutopilotPortfolioPlanRequestV1) -> UUID:
    prefix = "growth-mandate:"
    suffix = f":v{request.mandate_version}"
    if not request.mandate_ref.startswith(prefix) or not request.mandate_ref.endswith(suffix):
        _reject("AUTOPILOT_MANDATE_REF_INVALID", "mandate ref/version is malformed")
    return _uuid(request.mandate_ref[len(prefix) : -len(suffix)], field="mandate_ref")


def _assert_root_scope(
    *,
    request: AutopilotPortfolioPlanRequestV1,
    organization: Organization,
    team: CompanyGrowthTeam,
    binding: TeamRuntimeBinding,
    mandate: GrowthMandate,
    scenario: SimulationScenario,
) -> None:
    now = timezone.now()
    if (
        organization.type != OrganizationType.SUPPLIER
        or organization.status != OrganizationStatus.ACTIVE
    ):
        _reject("AUTOPILOT_ORGANIZATION_INACTIVE", "organization is not an active supplier")
    if (
        str(organization.id) != request.organization_id
        or str(team.id) != request.team_id
        or team.organization_id != organization.id
        or team.status != TeamStatus.ACTIVE
        or team.active_runtime_binding_id != binding.id
        or str(binding.id) != request.runtime_binding_id
        or binding.team_id != team.id
        or binding.execution_mode != ExecutionMode.DRY_RUN
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or str(binding.scenario_id) != request.scenario_id
        or binding.scenario_version != request.scenario_version
        or binding.scenario_content_hash.removeprefix("sha256:") != request.scenario_content_hash
        or binding.activation_epoch != request.activation_epoch
        or binding.generation != request.binding_generation
        or binding.last_domain_revision < request.domain_revision
        or binding.desired_state != RuntimeDesiredState.RUNNING
        or binding.observed_state
        not in {
            RuntimeObservedState.PROVISIONED,
            RuntimeObservedState.STARTING,
            RuntimeObservedState.RUNNING,
        }
    ):
        _reject("AUTOPILOT_BINDING_FENCE_MISMATCH", "active runtime binding drifted")
    if (
        mandate.id != _mandate_id(request)
        or mandate.id != binding.mandate_id
        or mandate.organization_id != organization.id
        or mandate.company_growth_team_id != team.id
        or mandate.execution_mode != ExecutionMode.DRY_RUN
        or mandate.status != MandateStatus.ACTIVE
        or mandate.version != request.mandate_version
        or mandate.version != binding.mandate_version
        or mandate.effective_from > now
        or (mandate.expires_at is not None and mandate.expires_at <= now)
    ):
        _reject("AUTOPILOT_MANDATE_FENCE_MISMATCH", "pinned mandate drifted")
    if (
        scenario.id != binding.scenario_id
        or scenario.organization_id != organization.id
        or scenario.execution_mode != ExecutionMode.DRY_RUN
        or scenario.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or scenario.status != SimulationScenarioStatus.ACTIVE
        or scenario.version != request.scenario_version
        or scenario.content_hash.removeprefix("sha256:") != request.scenario_content_hash
    ):
        _reject("AUTOPILOT_SCENARIO_FENCE_MISMATCH", "pinned scenario drifted")


def _selected_hypothesis_ref(summary: dict) -> str:
    selected = str(summary.get("selected_hypothesis_id") or "")
    if not selected:
        _reject("AUTOPILOT_PORTFOLIO_RESULT_INVALID", "selected hypothesis ref is missing")
    return f"product-market-hypothesis:{selected}"


def _id_from_ref(value: str, *, prefix: str, field: str) -> UUID:
    if not value.startswith(prefix):
        _reject("AUTOPILOT_REF_INVALID", f"{field} has an invalid prefix")
    identifier = value.removeprefix(prefix).partition(":v")[0]
    return _uuid(identifier, field=field)


def _experiment_ref(experiment: MarketExperiment) -> str:
    return f"market-experiment:{experiment.id}:v{experiment.version}"


def _campaign_ref(campaign: AutopilotCampaign) -> str:
    return f"autopilot-campaign:{campaign.id}:v{campaign.version}"


def _growth_program_ref(program: GrowthProgram) -> str:
    return f"growth-program:{program.id}:v{program.version}"


def _root_scope(request):
    try:
        binding = TeamRuntimeBinding.objects.select_for_update().get(
            pk=_uuid(request.runtime_binding_id, field="runtime_binding_id")
        )
        organization = Organization.objects.get(
            pk=_uuid(request.organization_id, field="organization_id")
        )
        team = CompanyGrowthTeam.objects.get(pk=_uuid(request.team_id, field="team_id"))
        mandate = GrowthMandate.objects.get(pk=binding.mandate_id)
        scenario = SimulationScenario.objects.get(pk=binding.scenario_id)
    except (
        Organization.DoesNotExist,
        CompanyGrowthTeam.DoesNotExist,
        GrowthMandate.DoesNotExist,
        SimulationScenario.DoesNotExist,
        TeamRuntimeBinding.DoesNotExist,
    ) as exc:
        raise AutopilotRuntimePersistenceConflict(
            "AUTOPILOT_SCOPE_NOT_FOUND",
            "one or more root scope refs were not found",
        ) from exc
    _assert_root_scope(
        request=request,
        organization=organization,
        team=team,
        binding=binding,
        mandate=mandate,
        scenario=scenario,
    )
    return organization, team, binding, mandate, scenario


class DjangoAutopilotRuntimePortV1:
    async def plan_portfolio(
        self,
        request: AutopilotPortfolioPlanRequestV1,
    ) -> AutopilotPortfolioPlanV1:
        return await sync_to_async(self._plan_portfolio, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _plan_portfolio(
        request: AutopilotPortfolioPlanRequestV1,
    ) -> AutopilotPortfolioPlanV1:
        try:
            binding = TeamRuntimeBinding.objects.select_for_update().get(
                pk=_uuid(request.runtime_binding_id, field="runtime_binding_id")
            )
            organization = Organization.objects.get(
                pk=_uuid(request.organization_id, field="organization_id")
            )
            team = CompanyGrowthTeam.objects.get(pk=_uuid(request.team_id, field="team_id"))
            mandate = GrowthMandate.objects.get(pk=binding.mandate_id)
            scenario = SimulationScenario.objects.get(pk=binding.scenario_id)
        except (
            Organization.DoesNotExist,
            CompanyGrowthTeam.DoesNotExist,
            GrowthMandate.DoesNotExist,
            SimulationScenario.DoesNotExist,
            TeamRuntimeBinding.DoesNotExist,
        ) as exc:
            raise AutopilotRuntimePersistenceConflict(
                "AUTOPILOT_SCOPE_NOT_FOUND",
                "one or more root scope refs were not found",
            ) from exc
        _assert_root_scope(
            request=request,
            organization=organization,
            team=team,
            binding=binding,
            mandate=mandate,
            scenario=scenario,
        )

        expected_child_id = f"growth-team-run:portfolio-scan:{binding.id}:v1"
        runs = list(
            TeamRun.objects.select_for_update()
            .filter(
                organization=organization,
                team=team,
                runtime_binding=binding,
                child_workflow_id=expected_child_id,
            )
            .exclude(portfolio_snapshot_id__isnull=True)
            .order_by("created_at")
        )
        if len(runs) > 1:
            _reject("AUTOPILOT_PORTFOLIO_RUN_AMBIGUOUS", "multiple Portfolio stage runs exist")
        if not runs:
            return AutopilotPortfolioPlanV1(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                disposition=AutopilotPortfolioDisposition.WAIT,
                reason_codes=("PORTFOLIO_CONTEXT_NOT_MATERIALIZED",),
            )
        team_run = runs[0]
        if request.preferred_team_run_id and str(team_run.id) != request.preferred_team_run_id:
            _reject("AUTOPILOT_PORTFOLIO_RUN_MISMATCH", "preferred TeamRun ref drifted")
        if team_run.status == TeamRunStatus.COMPLETED:
            summary = portfolio_team_run_summary(
                organization_slug=organization.slug,
                team_run_id=team_run.id,
                historical_replay=True,
            )
            return AutopilotPortfolioPlanV1(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                disposition=AutopilotPortfolioDisposition.COMPLETED,
                reason_codes=("PORTFOLIO_STAGE_ALREADY_COMPLETED",),
                team_run_id=str(team_run.id),
                child_workflow_id=team_run.child_workflow_id,
                selected_hypothesis_ref=_selected_hypothesis_ref(summary),
            )
        prepared = prepare_portfolio_team_run(organization_slug=organization.slug)
        if prepared.completed:
            _reject("AUTOPILOT_PORTFOLIO_COMPLETION_RACE", "Portfolio completion must reconcile")
        run_input = build_portfolio_run_input(team_run_id=prepared.team_run_id)
        return AutopilotPortfolioPlanV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            disposition=AutopilotPortfolioDisposition.RUN_CHILD,
            reason_codes=("PORTFOLIO_STAGE_READY",),
            team_run_id=str(prepared.team_run_id),
            child_workflow_id=prepared.workflow_id,
            run_input=run_input,
        )

    async def complete_portfolio(
        self,
        request: AutopilotPortfolioCompletionRequestV1,
    ) -> AutopilotPortfolioCompletionReceiptV1:
        return await sync_to_async(self._complete_portfolio, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _complete_portfolio(
        request: AutopilotPortfolioCompletionRequestV1,
    ) -> AutopilotPortfolioCompletionReceiptV1:
        record_portfolio_temporal_run_id(
            team_run_id=UUID(request.result.team_run_id),
            temporal_run_id=request.child_workflow_run_id,
        )
        apply_and_finalize_portfolio_team_run(temporal_result=request.result)
        organization = Organization.objects.get(pk=UUID(request.organization_id))
        summary = portfolio_team_run_summary(
            organization_slug=organization.slug,
            team_run_id=UUID(request.result.team_run_id),
        )
        return AutopilotPortfolioCompletionReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            team_run_id=request.result.team_run_id,
            selected_hypothesis_ref=_selected_hypothesis_ref(summary),
        )

    async def plan_experiment(
        self,
        request: AutopilotExperimentPlanRequestV1,
    ) -> AutopilotExperimentPlanV1:
        return await sync_to_async(self._plan_experiment, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _plan_experiment(
        request: AutopilotExperimentPlanRequestV1,
    ) -> AutopilotExperimentPlanV1:
        organization, team, binding, mandate, scenario = _root_scope(request)
        hypothesis_id = _id_from_ref(
            request.selected_hypothesis_ref,
            prefix="product-market-hypothesis:",
            field="selected_hypothesis_ref",
        )
        try:
            hypothesis = ProductMarketHypothesis.objects.select_for_update().get(
                id=hypothesis_id,
                organization=organization,
                team=team,
                scenario=scenario,
                mandate=mandate,
            )
        except ProductMarketHypothesis.DoesNotExist as exc:
            raise AutopilotRuntimePersistenceConflict(
                "AUTOPILOT_HYPOTHESIS_NOT_FOUND",
                "selected hypothesis is outside the root lineage",
            ) from exc

        experiments = list(
            MarketExperiment.objects.select_for_update()
            .filter(
                organization=organization,
                team=team,
                runtime_binding=binding,
                scenario=scenario,
                hypothesis=hypothesis,
            )
            .order_by("created_at")
        )
        if len(experiments) > 1:
            _reject(
                "AUTOPILOT_EXPERIMENT_AMBIGUOUS",
                "selected hypothesis owns multiple Experiment lineages",
            )
        if experiments:
            experiment = experiments[0]
            campaigns = list(
                AutopilotCampaign.objects.select_for_update()
                .filter(experiment=experiment, batch_ordinal=1)
                .order_by("created_at")
            )
            if len(campaigns) != 1:
                _reject(
                    "AUTOPILOT_EXPERIMENT_CAMPAIGN_INVALID",
                    "existing Experiment has no unique first Campaign",
                )
            campaign = campaigns[0]
        else:
            budget = min(
                mandate.experiment_budget_cap,
                mandate.total_budget,
                INITIAL_EXPERIMENT_BUDGET,
            )
            created = create_dry_run_experiment_campaign(
                organization_id=organization.id,
                team_id=team.id,
                runtime_binding_id=binding.id,
                mandate_id=mandate.id,
                hypothesis_id=hypothesis.id,
                operation_key=f"autopilot:{hypothesis.id}:experiment:v1",
                experiment_budget=budget,
                target_sample_size=INITIAL_EXPERIMENT_TARGET_COUNT,
                daily_delivery_limit=min(
                    mandate.daily_delivery_limit,
                    INITIAL_EXPERIMENT_TARGET_COUNT,
                ),
                success_criteria={"minimum_deliveries": 6, "qualified_outcomes": 1},
                stop_conditions={"complaints": 1, "claim_violations": 1},
                evaluation_due_at=scenario.clock_origin + timedelta(days=7),
                execution_plan={
                    "provider_profile": "OFFLINE_REPLAY",
                    "channel": hypothesis.preferred_channel,
                },
                target_count=INITIAL_EXPERIMENT_TARGET_COUNT,
                campaign_budget_cap=budget,
                decision_at=scenario.clock_origin,
            )
            experiment = MarketExperiment.objects.get(id=created.experiment_id)
            campaign = AutopilotCampaign.objects.get(id=created.campaign_id)

        prepared = prepare_journey_team_run(
            organization_id=organization.id,
            campaign_id=campaign.id,
        )
        base = {
            "organization_id": request.organization_id,
            "team_id": request.team_id,
            "runtime_binding_id": request.runtime_binding_id,
            "experiment_ref": _experiment_ref(experiment),
            "campaign_ref": _campaign_ref(campaign),
            "team_run_id": str(prepared.team_run_id),
        }
        if prepared.completed:
            return AutopilotExperimentPlanV1(
                **base,
                disposition=AutopilotExperimentDisposition.COMPLETED,
                reason_codes=("EXPERIMENT_JOURNEY_ALREADY_COMPLETED",),
            )
        run_input = build_journey_run_input(team_run_id=prepared.team_run_id)
        return AutopilotExperimentPlanV1(
            **base,
            disposition=AutopilotExperimentDisposition.RUN_CHILD,
            reason_codes=("EXPERIMENT_JOURNEY_READY",),
            child_workflow_id=prepared.workflow_id,
            run_input=run_input,
        )

    async def complete_experiment(
        self,
        request: AutopilotExperimentCompletionRequestV1,
    ) -> AutopilotExperimentCompletionReceiptV1:
        return await sync_to_async(self._complete_experiment, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _complete_experiment(
        request: AutopilotExperimentCompletionRequestV1,
    ) -> AutopilotExperimentCompletionReceiptV1:
        experiment_id = _id_from_ref(
            request.experiment_ref,
            prefix="market-experiment:",
            field="experiment_ref",
        )
        campaign_id = _id_from_ref(
            request.campaign_ref,
            prefix="autopilot-campaign:",
            field="campaign_ref",
        )
        try:
            experiment = MarketExperiment.objects.select_for_update().get(
                id=experiment_id,
                organization_id=_uuid(request.organization_id, field="organization_id"),
                team_id=_uuid(request.team_id, field="team_id"),
                runtime_binding_id=_uuid(
                    request.runtime_binding_id,
                    field="runtime_binding_id",
                ),
            )
            campaign = AutopilotCampaign.objects.select_for_update().get(
                id=campaign_id,
                experiment=experiment,
            )
        except (MarketExperiment.DoesNotExist, AutopilotCampaign.DoesNotExist) as exc:
            raise AutopilotRuntimePersistenceConflict(
                "AUTOPILOT_EXPERIMENT_SCOPE_NOT_FOUND",
                "Experiment completion refs were not found",
            ) from exc
        if request.experiment_ref != _experiment_ref(
            experiment
        ) or request.campaign_ref != _campaign_ref(campaign):
            _reject(
                "AUTOPILOT_EXPERIMENT_SCOPE_MISMATCH",
                "Experiment completion versions drifted",
            )
        record_journey_temporal_run_id(
            team_run_id=UUID(request.result.team_run_id),
            temporal_run_id=request.child_workflow_run_id,
        )
        summary = apply_and_finalize_journey_team_run(temporal_result=request.result)
        if summary.campaign_id != campaign.id:
            _reject(
                "AUTOPILOT_EXPERIMENT_SCOPE_MISMATCH",
                "Journey completion belongs to another Campaign",
            )
        return AutopilotExperimentCompletionReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            experiment_ref=request.experiment_ref,
            campaign_ref=request.campaign_ref,
            team_run_id=str(summary.team_run_id),
        )

    async def plan_program(
        self,
        request: AutopilotProgramPlanRequestV1,
    ) -> AutopilotProgramPlanV1:
        return await sync_to_async(self._plan_program, thread_sensitive=True)(request)

    @staticmethod
    @transaction.atomic
    def _plan_program(
        request: AutopilotProgramPlanRequestV1,
    ) -> AutopilotProgramPlanV1:
        organization, team, binding, mandate, scenario = _root_scope(request)
        hypothesis_id = _id_from_ref(
            request.selected_hypothesis_ref,
            prefix="product-market-hypothesis:",
            field="selected_hypothesis_ref",
        )
        experiment_id = _id_from_ref(
            request.experiment_ref,
            prefix="market-experiment:",
            field="experiment_ref",
        )
        campaign_id = _id_from_ref(
            request.campaign_ref,
            prefix="autopilot-campaign:",
            field="campaign_ref",
        )
        try:
            experiment = MarketExperiment.objects.select_for_update().get(
                id=experiment_id,
                organization=organization,
                team=team,
                runtime_binding=binding,
                mandate=mandate,
                scenario=scenario,
                hypothesis_id=hypothesis_id,
            )
            source_campaign = AutopilotCampaign.objects.select_for_update().get(
                id=campaign_id,
                experiment=experiment,
            )
            source_team_run = TeamRun.objects.select_for_update().get(
                organization=organization,
                runtime_binding=binding,
                input_cursor=_campaign_ref(source_campaign),
                status=TeamRunStatus.COMPLETED,
            )
        except (
            MarketExperiment.DoesNotExist,
            AutopilotCampaign.DoesNotExist,
            TeamRun.DoesNotExist,
        ) as exc:
            raise AutopilotRuntimePersistenceConflict(
                "AUTOPILOT_PROGRAM_SOURCE_INCOMPLETE",
                "completed Experiment Journey lineage was not found",
            ) from exc
        if source_team_run.usage.get("external_side_effect_count") != 0:
            _reject(
                "AUTOPILOT_PROGRAM_SOURCE_SIDE_EFFECT",
                "DRY_RUN Journey reported an external side effect",
            )

        # GraduationDecision is an append-only receipt and the mode Worker is
        # intentionally granted INSERT/SELECT only.  The binding and source
        # Experiment are already locked above, so taking a row lock here adds
        # no serialization value and would incorrectly require UPDATE rights.
        decisions = list(
            GraduationDecision.objects.filter(experiment=experiment).order_by("decision_version")
        )
        if not decisions:
            clock = reconcile_legacy_dry_run_clock_checkpoints(
                organization_id=organization.id,
                experiment_id=experiment.id,
            )
            graduation = graduate_dry_run_experiment(
                organization_id=organization.id,
                experiment_id=experiment.id,
                operation_key=f"autopilot:{experiment.id}:graduation:v1",
                evaluation_at=clock.latest_checkpoint_at,
            )
            decision = GraduationDecision.objects.get(id=graduation.graduation_decision_id)
            growth_program_id = graduation.growth_program_id
            decision_kind = graduation.decision
        else:
            decision = decisions[-1]
            decision_kind = GraduationDecisionKind(decision.decision)
            program = GrowthProgram.objects.filter(source_experiment=experiment).first()
            growth_program_id = program.id if program is not None else None

        decision_ref = f"graduation-decision:{decision.id}:v{decision.decision_version}"
        if decision_kind is not GraduationDecisionKind.PROMOTE or growth_program_id is None:
            return AutopilotProgramPlanV1(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                disposition=AutopilotProgramDisposition.TERMINAL,
                reason_codes=(f"GRADUATION_{decision_kind.value}",),
                graduation_decision_ref=decision_ref,
            )

        program = GrowthProgram.objects.select_for_update().get(
            id=growth_program_id,
            organization=organization,
            source_experiment=experiment,
        )
        program_campaigns = list(
            AutopilotCampaign.objects.select_for_update()
            .filter(growth_program=program)
            .order_by("batch_ordinal", "created_at")
        )
        if len(program_campaigns) > 1:
            _reject(
                "AUTOPILOT_PROGRAM_CAMPAIGN_AMBIGUOUS",
                "initial Program bootstrap found multiple Campaigns",
            )
        if program_campaigns:
            program_campaign = program_campaigns[0]
        else:
            strategy_plans = program.validated_playbook.get("campaign_strategy_plans")
            if not isinstance(strategy_plans, list) or not strategy_plans:
                _reject(
                    "AUTOPILOT_PROGRAM_PLAYBOOK_INVALID",
                    "GrowthProgram has no validated Campaign strategy",
                )
            budget = min(program.program_budget_cap, INITIAL_PROGRAM_CAMPAIGN_BUDGET)
            created = create_dry_run_growth_program_campaign(
                organization_id=organization.id,
                team_id=team.id,
                runtime_binding_id=binding.id,
                growth_program_id=program.id,
                operation_key=f"autopilot:{program.id}:campaign:1:v1",
                execution_plan=strategy_plans[0],
                target_count=min(
                    experiment.target_sample_size,
                    INITIAL_EXPERIMENT_TARGET_COUNT,
                ),
                campaign_budget_cap=budget,
                decision_at=program.started_at,
            )
            program_campaign = AutopilotCampaign.objects.get(id=created.campaign_id)

        prepared = build_program_supervisor_input_v2(
            organization_id=organization.id,
            growth_program_id=program.id,
        )
        return AutopilotProgramPlanV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            disposition=AutopilotProgramDisposition.RUN_SUPERVISOR,
            reason_codes=("GROWTH_PROGRAM_SUPERVISOR_READY",),
            graduation_decision_ref=decision_ref,
            growth_program_ref=_growth_program_ref(program),
            campaign_ref=_campaign_ref(program_campaign),
            child_workflow_id=prepared.workflow_id,
            run_input=prepared.run_input,
        )

    async def record_program_started(
        self,
        request: AutopilotProgramStartedRequestV1,
    ) -> AutopilotProgramStartedReceiptV1:
        return await sync_to_async(
            self._record_program_started,
            thread_sensitive=True,
        )(request)

    @staticmethod
    def _record_program_started(
        request: AutopilotProgramStartedRequestV1,
    ) -> AutopilotProgramStartedReceiptV1:
        program_id = _id_from_ref(
            request.growth_program_ref,
            prefix="growth-program:",
            field="growth_program_ref",
        )
        receipt = record_program_supervisor_started_v2(
            organization_id=_uuid(request.organization_id, field="organization_id"),
            growth_program_id=program_id,
            workflow_id=request.supervisor_workflow_id,
            first_execution_run_id=request.first_execution_run_id,
        )
        program = GrowthProgram.objects.get(id=program_id)
        if (
            program.organization_id != _uuid(request.organization_id, field="organization_id")
            or program.team_id != _uuid(request.team_id, field="team_id")
            or program.runtime_binding_id
            != _uuid(request.runtime_binding_id, field="runtime_binding_id")
            or request.growth_program_ref != _growth_program_ref(program)
        ):
            _reject(
                "AUTOPILOT_PROGRAM_SCOPE_MISMATCH",
                "Program start receipt crossed the root lineage",
            )
        return AutopilotProgramStartedReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            growth_program_ref=request.growth_program_ref,
            supervisor_workflow_id=receipt.workflow_id,
            first_execution_run_id=receipt.first_execution_run_id,
            receipt_hash=receipt.content_hash,
        )
