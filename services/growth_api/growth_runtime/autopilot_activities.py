"""Temporal Activity boundary for the company-level Autopilot root."""

from __future__ import annotations

from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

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
from .autopilot_names import (
    COMPLETE_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
    COMPLETE_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
    PLAN_AUTOPILOT_EXPERIMENT_ACTIVITY_V1,
    PLAN_AUTOPILOT_PORTFOLIO_ACTIVITY_V1,
    PLAN_AUTOPILOT_PROGRAM_ACTIVITY_V1,
    RECORD_AUTOPILOT_PROGRAM_STARTED_ACTIVITY_V1,
)


class AutopilotRuntimePortV1(Protocol):
    async def plan_portfolio(
        self,
        request: AutopilotPortfolioPlanRequestV1,
    ) -> AutopilotPortfolioPlanV1: ...

    async def complete_portfolio(
        self,
        request: AutopilotPortfolioCompletionRequestV1,
    ) -> AutopilotPortfolioCompletionReceiptV1: ...

    async def plan_experiment(
        self,
        request: AutopilotExperimentPlanRequestV1,
    ) -> AutopilotExperimentPlanV1: ...

    async def complete_experiment(
        self,
        request: AutopilotExperimentCompletionRequestV1,
    ) -> AutopilotExperimentCompletionReceiptV1: ...

    async def plan_program(
        self,
        request: AutopilotProgramPlanRequestV1,
    ) -> AutopilotProgramPlanV1: ...

    async def record_program_started(
        self,
        request: AutopilotProgramStartedRequestV1,
    ) -> AutopilotProgramStartedReceiptV1: ...


def _plan_matches_request(
    request: AutopilotPortfolioPlanRequestV1,
    plan: AutopilotPortfolioPlanV1,
) -> bool:
    if (
        plan.organization_id != request.organization_id
        or plan.team_id != request.team_id
        or plan.runtime_binding_id != request.runtime_binding_id
        or plan.external_side_effect_count != 0
    ):
        return False
    run_input = plan.run_input
    if plan.disposition is not AutopilotPortfolioDisposition.RUN_CHILD:
        return run_input is None
    return bool(
        run_input is not None
        and plan.team_run_id == run_input.team_run_id
        and plan.child_workflow_id
        == f"growth-team-run:portfolio-scan:{request.runtime_binding_id}:v1"
        and run_input.organization_id == request.organization_id
        and run_input.team_id == request.team_id
        and run_input.runtime_binding_id == request.runtime_binding_id
        and run_input.activation_epoch == request.activation_epoch
        and run_input.binding_generation == request.binding_generation
        and run_input.execution_mode == request.execution_mode
        and run_input.execution_profile == request.execution_profile
        and run_input.scenario_id == request.scenario_id
        and run_input.scenario_version == request.scenario_version
        and run_input.scenario_content_hash == request.scenario_content_hash
        and run_input.mandate_ref == request.mandate_ref
        and run_input.mandate_version == request.mandate_version
    )


def _experiment_plan_matches_request(
    request: AutopilotExperimentPlanRequestV1,
    plan: AutopilotExperimentPlanV1,
) -> bool:
    if (
        plan.organization_id != request.organization_id
        or plan.team_id != request.team_id
        or plan.runtime_binding_id != request.runtime_binding_id
        or plan.external_side_effect_count != 0
    ):
        return False
    run_input = plan.run_input
    if plan.disposition is not AutopilotExperimentDisposition.RUN_CHILD:
        return run_input is None
    return bool(
        run_input is not None
        and plan.team_run_id == run_input.team_run_id
        and plan.child_workflow_id is not None
        and run_input.organization_id == request.organization_id
        and run_input.team_id == request.team_id
        and run_input.runtime_binding_id == request.runtime_binding_id
        and run_input.activation_epoch == request.activation_epoch
        and run_input.binding_generation == request.binding_generation
        and run_input.execution_mode == request.execution_mode
        and run_input.execution_profile == request.execution_profile
        and run_input.scenario_id == request.scenario_id
        and run_input.scenario_version == request.scenario_version
        and run_input.scenario_content_hash == request.scenario_content_hash
        and run_input.mandate_ref == request.mandate_ref
        and run_input.mandate_version == request.mandate_version
        and run_input.hypothesis_ref.startswith(request.selected_hypothesis_ref)
        and plan.experiment_ref == run_input.experiment_ref
        and plan.campaign_ref == run_input.campaign_ref
    )


def _program_plan_matches_request(
    request: AutopilotProgramPlanRequestV1,
    plan: AutopilotProgramPlanV1,
) -> bool:
    if (
        plan.organization_id != request.organization_id
        or plan.team_id != request.team_id
        or plan.runtime_binding_id != request.runtime_binding_id
        or plan.external_side_effect_count != 0
    ):
        return False
    run_input = plan.run_input
    if plan.disposition is not AutopilotProgramDisposition.RUN_SUPERVISOR:
        return run_input is None
    return bool(
        run_input is not None
        and plan.child_workflow_id == run_input.supervisor_workflow_id
        and plan.growth_program_ref == run_input.program_ref
        and run_input.organization_id == request.organization_id
        and run_input.team_id == request.team_id
        and run_input.runtime_binding_id == request.runtime_binding_id
        and run_input.activation_epoch == request.activation_epoch
        and run_input.binding_generation == request.binding_generation
        and run_input.execution_mode == request.execution_mode
        and run_input.execution_profile == request.execution_profile
        and run_input.scenario_id == request.scenario_id
        and run_input.scenario_version == request.scenario_version
        and run_input.scenario_content_hash == request.scenario_content_hash
        and run_input.mandate_ref == request.mandate_ref
        and run_input.mandate_version == request.mandate_version
    )


class AutopilotRuntimeActivitiesV1:
    def __init__(self, port: AutopilotRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=PLAN_AUTOPILOT_PORTFOLIO_ACTIVITY_V1)
    async def plan_portfolio(
        self,
        request: AutopilotPortfolioPlanRequestV1,
    ) -> AutopilotPortfolioPlanV1:
        plan = await self._port.plan_portfolio(request)
        if not _plan_matches_request(request, plan):
            raise ApplicationError(
                "Autopilot Portfolio plan crossed its immutable runtime boundary",
                type="AutopilotPortfolioPlanBoundaryViolated",
                non_retryable=True,
            )
        return plan

    @activity.defn(name=COMPLETE_AUTOPILOT_PORTFOLIO_ACTIVITY_V1)
    async def complete_portfolio(
        self,
        request: AutopilotPortfolioCompletionRequestV1,
    ) -> AutopilotPortfolioCompletionReceiptV1:
        result = request.result
        if (
            result.organization_id != request.organization_id
            or result.team_id != request.team_id
            or result.runtime_binding_id != request.runtime_binding_id
            or result.activation_epoch != request.activation_epoch
            or result.binding_generation != request.binding_generation
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Portfolio child result crossed the Autopilot root boundary",
                type="AutopilotPortfolioResultBoundaryViolated",
                non_retryable=True,
            )
        receipt = await self._port.complete_portfolio(request)
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_id != request.team_id
            or receipt.runtime_binding_id != request.runtime_binding_id
            or receipt.team_run_id != result.team_run_id
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Portfolio completion receipt crossed the Autopilot root boundary",
                type="AutopilotPortfolioCompletionBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=PLAN_AUTOPILOT_EXPERIMENT_ACTIVITY_V1)
    async def plan_experiment(
        self,
        request: AutopilotExperimentPlanRequestV1,
    ) -> AutopilotExperimentPlanV1:
        plan = await self._port.plan_experiment(request)
        if not _experiment_plan_matches_request(request, plan):
            raise ApplicationError(
                "Autopilot Experiment plan crossed its immutable runtime boundary",
                type="AutopilotExperimentPlanBoundaryViolated",
                non_retryable=True,
            )
        return plan

    @activity.defn(name=COMPLETE_AUTOPILOT_EXPERIMENT_ACTIVITY_V1)
    async def complete_experiment(
        self,
        request: AutopilotExperimentCompletionRequestV1,
    ) -> AutopilotExperimentCompletionReceiptV1:
        result = request.result
        if (
            result.organization_id != request.organization_id
            or result.team_id != request.team_id
            or result.runtime_binding_id != request.runtime_binding_id
            or result.campaign_ref != request.campaign_ref
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Journey child result crossed the Autopilot root boundary",
                type="AutopilotExperimentResultBoundaryViolated",
                non_retryable=True,
            )
        receipt = await self._port.complete_experiment(request)
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_id != request.team_id
            or receipt.runtime_binding_id != request.runtime_binding_id
            or receipt.experiment_ref != request.experiment_ref
            or receipt.campaign_ref != request.campaign_ref
            or receipt.team_run_id != result.team_run_id
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Journey completion receipt crossed the Autopilot root boundary",
                type="AutopilotExperimentCompletionBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=PLAN_AUTOPILOT_PROGRAM_ACTIVITY_V1)
    async def plan_program(
        self,
        request: AutopilotProgramPlanRequestV1,
    ) -> AutopilotProgramPlanV1:
        plan = await self._port.plan_program(request)
        if not _program_plan_matches_request(request, plan):
            raise ApplicationError(
                "Autopilot Program plan crossed its immutable runtime boundary",
                type="AutopilotProgramPlanBoundaryViolated",
                non_retryable=True,
            )
        return plan

    @activity.defn(name=RECORD_AUTOPILOT_PROGRAM_STARTED_ACTIVITY_V1)
    async def record_program_started(
        self,
        request: AutopilotProgramStartedRequestV1,
    ) -> AutopilotProgramStartedReceiptV1:
        receipt = await self._port.record_program_started(request)
        if (
            receipt.organization_id != request.organization_id
            or receipt.team_id != request.team_id
            or receipt.runtime_binding_id != request.runtime_binding_id
            or receipt.growth_program_ref != request.growth_program_ref
            or receipt.supervisor_workflow_id != request.supervisor_workflow_id
            or receipt.first_execution_run_id != request.first_execution_run_id
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Program start receipt crossed the Autopilot root boundary",
                type="AutopilotProgramStartBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (
            self.plan_portfolio,
            self.complete_portfolio,
            self.plan_experiment,
            self.complete_experiment,
            self.plan_program,
            self.record_program_started,
        )


class InMemoryOfflineReplayAutopilotPortV1:
    """Small zero-effect port for root Workflow/Replay tests."""

    def __init__(
        self,
        *,
        plans: tuple[AutopilotPortfolioPlanV1, ...],
        experiment_plans: tuple[AutopilotExperimentPlanV1, ...] = (),
        program_plans: tuple[AutopilotProgramPlanV1, ...] = (),
    ) -> None:
        self._plans = list(plans)
        self._experiment_plans = list(experiment_plans)
        self._program_plans = list(program_plans)
        self.plan_requests: list[AutopilotPortfolioPlanRequestV1] = []
        self.completion_requests: list[AutopilotPortfolioCompletionRequestV1] = []
        self.experiment_plan_requests: list[AutopilotExperimentPlanRequestV1] = []
        self.experiment_completion_requests: list[AutopilotExperimentCompletionRequestV1] = []
        self.program_plan_requests: list[AutopilotProgramPlanRequestV1] = []
        self.program_start_requests: list[AutopilotProgramStartedRequestV1] = []

    async def plan_portfolio(
        self,
        request: AutopilotPortfolioPlanRequestV1,
    ) -> AutopilotPortfolioPlanV1:
        self.plan_requests.append(request)
        if not self._plans:
            raise RuntimeError("no Autopilot Portfolio plan remains")
        return self._plans.pop(0)

    async def complete_portfolio(
        self,
        request: AutopilotPortfolioCompletionRequestV1,
    ) -> AutopilotPortfolioCompletionReceiptV1:
        self.completion_requests.append(request)
        return AutopilotPortfolioCompletionReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            team_run_id=request.result.team_run_id,
            selected_hypothesis_ref="product-market-hypothesis:selected-offline-v1",
        )

    async def plan_experiment(
        self,
        request: AutopilotExperimentPlanRequestV1,
    ) -> AutopilotExperimentPlanV1:
        self.experiment_plan_requests.append(request)
        if not self._experiment_plans:
            raise RuntimeError("no Autopilot Experiment plan remains")
        return self._experiment_plans.pop(0)

    async def complete_experiment(
        self,
        request: AutopilotExperimentCompletionRequestV1,
    ) -> AutopilotExperimentCompletionReceiptV1:
        self.experiment_completion_requests.append(request)
        return AutopilotExperimentCompletionReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            experiment_ref=request.experiment_ref,
            campaign_ref=request.campaign_ref,
            team_run_id=request.result.team_run_id,
        )

    async def plan_program(
        self,
        request: AutopilotProgramPlanRequestV1,
    ) -> AutopilotProgramPlanV1:
        self.program_plan_requests.append(request)
        if not self._program_plans:
            raise RuntimeError("no Autopilot Program plan remains")
        return self._program_plans.pop(0)

    async def record_program_started(
        self,
        request: AutopilotProgramStartedRequestV1,
    ) -> AutopilotProgramStartedReceiptV1:
        self.program_start_requests.append(request)
        return AutopilotProgramStartedReceiptV1(
            organization_id=request.organization_id,
            team_id=request.team_id,
            runtime_binding_id=request.runtime_binding_id,
            growth_program_ref=request.growth_program_ref,
            supervisor_workflow_id=request.supervisor_workflow_id,
            first_execution_run_id=request.first_execution_run_id,
            receipt_hash="sha256:in-memory-program-start-receipt-v1",
        )
