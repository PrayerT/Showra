from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from pydantic import ValidationError as PydanticValidationError
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import TemporalError, WorkflowAlreadyStartedError
from temporalio.service import RPCError

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.portfolio_contracts import PortfolioRunResultV1
from growth_runtime.portfolio_django_port import (
    PortfolioRuntimePersistenceConflict,
    build_portfolio_run_input,
)
from growth_runtime.portfolio_runtime import connect_portfolio_runtime_client
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from portfolio.hypothesis_services import HypothesisApplicationError
from team_runtime.portfolio_services import (
    PortfolioTeamRunExecutionError,
    PreparedPortfolioTeamRun,
    apply_and_finalize_portfolio_team_run,
    portfolio_team_run_summary,
    prepare_portfolio_team_run,
    record_portfolio_temporal_run_id,
)


@dataclass(frozen=True, slots=True)
class TemporalPortfolioExecution:
    result: PortfolioRunResultV1
    run_id: str
    reused: bool


async def execute_portfolio_temporal_workflow(
    *,
    prepared: PreparedPortfolioTeamRun,
    run_input,
    timeout_seconds: int,
    configured: RuntimeConnectionSettings | None = None,
) -> TemporalPortfolioExecution:
    configured = configured or RuntimeConnectionSettings.from_environment()
    if configured.namespace != prepared.temporal_namespace:
        raise PortfolioTeamRunExecutionError(
            "TEMPORAL_NAMESPACE_MISMATCH",
            "configured Temporal namespace differs from the pinned binding",
        )
    if configured.task_queue != prepared.task_queue:
        raise PortfolioTeamRunExecutionError(
            "TEMPORAL_TASK_QUEUE_MISMATCH",
            "configured Temporal task queue differs from the pinned binding",
        )
    client = await connect_portfolio_runtime_client(
        address=configured.address,
        namespace=prepared.temporal_namespace,
    )
    reused = False
    try:
        handle = await client.start_workflow(
            PortfolioOfflineReplayTeamRunWorkflow.run,
            run_input,
            id=prepared.workflow_id,
            task_queue=prepared.task_queue,
            result_type=PortfolioRunResultV1,
            execution_timeout=timedelta(seconds=run_input.limits.deadline_seconds + 30),
            id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE_FAILED_ONLY,
        )
    except WorkflowAlreadyStartedError:
        reused = True
        handle = client.get_workflow_handle(
            prepared.workflow_id,
            result_type=PortfolioRunResultV1,
        )
    value = await asyncio.wait_for(handle.result(), timeout=timeout_seconds)
    result = (
        value
        if isinstance(value, PortfolioRunResultV1)
        else PortfolioRunResultV1.model_validate(value)
    )
    run_id = (
        getattr(handle, "result_run_id", None)
        or getattr(handle, "run_id", None)
        or getattr(handle, "first_execution_run_id", None)
        or ""
    )
    if not run_id:
        description = await handle.describe()
        run_id = description.run_id
    if not run_id:
        raise PortfolioTeamRunExecutionError(
            "TEMPORAL_RUN_ID_MISSING",
            "Temporal completed without an execution run id",
        )
    return TemporalPortfolioExecution(result=result, run_id=run_id, reused=reused)


def run_sintera_slice2_team_run(
    *,
    organization_slug: str,
    timeout_seconds: int,
) -> dict:
    # Validate process configuration before prepare_portfolio_team_run can
    # authorize the one bounded pre-Artifact deadline recovery.
    configured = RuntimeConnectionSettings.from_environment()
    prepared = prepare_portfolio_team_run(organization_slug=organization_slug)
    if prepared.completed:
        summary = portfolio_team_run_summary(
            organization_slug=organization_slug,
            team_run_id=prepared.team_run_id,
            historical_replay=True,
        )
        return summary | {
            "temporal_workflow_id": prepared.workflow_id,
            "temporal_run_id": prepared.temporal_run_id,
            "temporal_workflow_reused": True,
        }

    run_input = build_portfolio_run_input(team_run_id=prepared.team_run_id)
    execution = asyncio.run(
        execute_portfolio_temporal_workflow(
            prepared=prepared,
            run_input=run_input,
            timeout_seconds=timeout_seconds,
            configured=configured,
        )
    )
    record_portfolio_temporal_run_id(
        team_run_id=prepared.team_run_id,
        temporal_run_id=execution.run_id,
    )
    apply_and_finalize_portfolio_team_run(temporal_result=execution.result)
    summary = portfolio_team_run_summary(
        organization_slug=organization_slug,
        team_run_id=prepared.team_run_id,
    )
    return summary | {
        "temporal_workflow_id": prepared.workflow_id,
        "temporal_run_id": execution.run_id,
        "temporal_workflow_reused": execution.reused,
    }


class Command(BaseCommand):
    help = (
        "Run or reuse the real Slice 2 OFFLINE_REPLAY Temporal TeamRun, apply its "
        "four accepted Artifacts, and finalize the 50-product opportunity pool."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--organization-slug", required=True)
        parser.add_argument("--timeout", type=int, default=120)

    def handle(self, *args, **options) -> None:
        timeout_seconds = options["timeout"]
        if timeout_seconds < 10 or timeout_seconds > 300:
            raise CommandError("--timeout must be between 10 and 300 seconds")
        try:
            result = run_sintera_slice2_team_run(
                organization_slug=options["organization_slug"],
                timeout_seconds=timeout_seconds,
            )
        except (
            HypothesisApplicationError,
            PortfolioRuntimePersistenceConflict,
            PortfolioTeamRunExecutionError,
            PydanticValidationError,
            RPCError,
            RuntimeConfigurationError,
            TemporalError,
            TimeoutError,
        ) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
