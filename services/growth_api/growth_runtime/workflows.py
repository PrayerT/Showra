"""Bounded runtime-probe child Workflow."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from pydantic_ai import UsageLimits
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .agents import RUNTIME_PROBE_AGENTS, runtime_probe_agent
from .contracts import (
    RuntimeProbeUsageV1,
    TeamRunInputV1,
    TeamRunRecoveryV1,
    TeamRunResultV1,
    TeamRunSnapshotV1,
    TeamRunStatus,
    TeamRunTerminalV1,
)
from .names import (
    COMPANY_GROWTH_TEAM_RUN_WORKFLOW_V1,
    FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1,
    MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
    PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1,
    RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
    TEAM_RUN_RECOVERY_ACCOUNTING_PATCH_V1,
    TEAM_RUN_RECOVERY_DELAY_PATCH_V1,
    TEAM_RUN_SNAPSHOT_QUERY_V1,
    TEAM_RUN_TERMINAL_PATCH_V1,
)

RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=3,
)

RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(milliseconds=100),
    backoff_coefficient=2.0,
    maximum_interval=timedelta(seconds=1),
    maximum_attempts=3,
)


@workflow.defn(
    name=COMPANY_GROWTH_TEAM_RUN_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class CompanyGrowthTeamRunWorkflow(PydanticAIWorkflow):
    """Execute one TestModel call and then terminate."""

    __pydantic_ai_agents__ = RUNTIME_PROBE_AGENTS

    def __init__(self) -> None:
        self._team_run_id: str | None = None
        self._status = TeamRunStatus.CREATED
        self._artifact_type: str | None = None

    @workflow.query(name=TEAM_RUN_SNAPSHOT_QUERY_V1)
    def snapshot(self) -> TeamRunSnapshotV1:
        return TeamRunSnapshotV1(
            team_run_id=self._team_run_id,
            status=self._status,
            artifact_type=self._artifact_type,
        )

    @workflow.run
    async def run(self, run_input: TeamRunInputV1) -> TeamRunResultV1:
        self._team_run_id = run_input.team_run_id
        self._assert_probe_input(run_input)
        terminalization_enabled = workflow.patched(TEAM_RUN_TERMINAL_PATCH_V1)
        recovery_delay_enabled = workflow.patched(TEAM_RUN_RECOVERY_DELAY_PATCH_V1)
        recovery_accounting_enabled = workflow.patched(TEAM_RUN_RECOVERY_ACCOUNTING_PATCH_V1)
        self._status = TeamRunStatus.RUNNING

        try:
            await workflow.execute_activity(
                MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
                run_input,
                result_type=bool,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY,
            )

            if recovery_delay_enabled and run_input.recovery_delay_seconds > 0:
                recovery_count = await workflow.execute_activity(
                    RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
                    run_input,
                    result_type=int if recovery_accounting_enabled else bool,
                    schedule_to_close_timeout=timedelta(seconds=120),
                    start_to_close_timeout=timedelta(seconds=35),
                    heartbeat_timeout=timedelta(seconds=1),
                    retry_policy=RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY,
                )
                if recovery_accounting_enabled and recovery_count > 0:
                    recovery = TeamRunRecoveryV1(
                        **run_input.model_dump(exclude={"schema_version"}),
                        recovery_count=recovery_count,
                    )
                    await workflow.execute_activity(
                        RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1,
                        recovery,
                        result_type=int,
                        schedule_to_close_timeout=timedelta(seconds=30),
                        start_to_close_timeout=timedelta(seconds=10),
                        retry_policy=RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY,
                    )

            result = await runtime_probe_agent.run(
                "Execute the allowlisted Showra Growth runtime probe contract v1.",
                usage_limits=UsageLimits(
                    request_limit=1,
                    tool_calls_limit=0,
                    input_tokens_limit=4096,
                    output_tokens_limit=4096,
                    total_tokens_limit=4096,
                ),
            )
            artifact = result.output
            if (
                artifact.external_side_effect_count != 0
                or artifact.business_provider_call_count != 0
            ):
                raise ApplicationError(
                    "runtime probe attempted a forbidden side effect",
                    type="RuntimeProbeSideEffectBoundaryViolated",
                    non_retryable=True,
                )

            self._artifact_type = artifact.artifact_type
            usage = result.usage
            team_run_result = TeamRunResultV1(
                organization_id=run_input.organization_id,
                team_id=run_input.team_id,
                runtime_binding_id=run_input.runtime_binding_id,
                team_run_id=run_input.team_run_id,
                work_item_id=run_input.work_item_id,
                activation_epoch=run_input.activation_epoch,
                binding_generation=run_input.binding_generation,
                artifact=artifact,
                usage=RuntimeProbeUsageV1(
                    request_count=usage.requests,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                ),
            )
            await workflow.execute_activity(
                PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
                team_run_result,
                result_type=bool,
                schedule_to_close_timeout=timedelta(seconds=30),
                start_to_close_timeout=timedelta(seconds=10),
                retry_policy=RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY,
            )
            self._status = TeamRunStatus.COMPLETED
            return team_run_result
        except asyncio.CancelledError:
            self._status = TeamRunStatus.CANCELLED
            # The PostgreSQL cancel command terminalizes first; child failures
            # and timeouts are closed by the awaiting Supervisor. Scheduling a
            # cleanup Activity from a cancelled child can itself be cancelled.
            raise
        except Exception:
            self._status = TeamRunStatus.FAILED
            if terminalization_enabled:
                await self.finalize_terminal(
                    run_input,
                    final_status="FAILED",
                    error_code="TEMPORAL_CHILD_FAILED",
                )
            raise

    @staticmethod
    async def finalize_terminal(
        run_input: TeamRunInputV1,
        *,
        final_status: str,
        error_code: str,
    ) -> str:
        terminal = TeamRunTerminalV1(
            **run_input.model_dump(exclude={"schema_version"}),
            final_status=final_status,
            error_code=error_code,
        )
        return await workflow.execute_activity(
            FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1,
            terminal,
            result_type=str,
            schedule_to_close_timeout=timedelta(seconds=30),
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY,
        )

    @staticmethod
    def _assert_probe_input(run_input: TeamRunInputV1) -> None:
        if (
            run_input.execution_mode != "DRY_RUN"
            or run_input.execution_profile != "RUNTIME_PROBE"
            or run_input.scenario_id is not None
            or run_input.scenario_version is not None
            or run_input.scenario_content_hash is not None
        ):
            raise ApplicationError(
                "team run is outside the RUNTIME_PROBE boundary",
                type="RuntimeProbeInputRejected",
                non_retryable=True,
            )
