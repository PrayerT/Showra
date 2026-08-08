from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.service import RPCError
from temporalio.worker import Replayer

from experiments.models import GrowthProgram
from growth_runtime.autopilot_workflows import CompanyAutopilotRootWorkflowV1
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.journey_workflows import JourneyOfflineReplayTeamRunWorkflow
from growth_runtime.journey_workflows_v2 import ProgramJourneyOfflineReplayTeamRunWorkflow
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from growth_runtime.program_supervisor import ProgramGrowthSupervisorWorkflowV2
from growth_runtime.program_supervisor_dispatcher import (
    program_supervisor_workflow_id_v2,
)
from growth_runtime.program_supervisor_django_port import (
    PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2,
)
from growth_runtime.runtime import connect_runtime_client, pydantic_ai_plugin
from growth_runtime.supervisor import CompanyGrowthSupervisorWorkflow
from growth_runtime.workflows import CompanyGrowthTeamRunWorkflow
from portfolio.contracts import canonical_sha256
from team_runtime.models import (
    RuntimeCommandStatus,
    RuntimeCommandType,
    TeamRuntimeBinding,
)

TEMPORAL_RPC_TIMEOUT = timedelta(seconds=5)
VISIBILITY_MAX_ATTEMPTS = 4
VISIBILITY_RETRY_DELAY_SECONDS = 0.2
VISIBILITY_STABLE_OBSERVATIONS = 2
HISTORY_FETCH_MAX_ATTEMPTS = 3
HISTORY_FETCH_RETRY_DELAY_SECONDS = 0.2


@dataclass(frozen=True, slots=True)
class ReplayTarget:
    workflow_id: str
    required: bool
    expected_run_id: str | None = None


class Command(BaseCommand):
    help = "Replay all registered Growth Temporal histories for a runtime binding."

    def add_arguments(self, parser):
        selection = parser.add_mutually_exclusive_group(required=True)
        selection.add_argument("--binding-id")
        selection.add_argument("--latest", action="store_true")
        selection.add_argument("--all-bindings", action="store_true")
        parser.add_argument(
            "--history-retention-hours",
            type=int,
            default=None,
            help=(
                "Override Temporal namespace workflow retention in hours. "
                "By default the command reads each namespace's configured retention."
            ),
        )

    def handle(self, *args, **options):
        queryset = TeamRuntimeBinding.objects.order_by("-created_at")
        if options["binding_id"]:
            queryset = queryset.filter(pk=options["binding_id"])
        elif options["latest"]:
            queryset = queryset[:1]
        bindings = list(queryset)
        if not bindings:
            raise CommandError("No runtime binding is available for replay.")
        retention_override_hours = options["history_retention_hours"]
        if retention_override_hours is not None and retention_override_hours < 1:
            raise CommandError("--history-retention-hours must be positive.")
        retention_by_namespace = asyncio.run(
            self._resolve_namespace_retentions(
                tuple(bindings),
                override_hours=retention_override_hours,
            )
        )
        replay_started_at = timezone.now()

        replay_inputs = []
        expired_targets = 0
        for binding in bindings:
            retention_cutoff = (
                replay_started_at - retention_by_namespace[binding.temporal_namespace]
            )
            targets: list[ReplayTarget] = []
            supervisor_receipted = (
                bool(binding.latest_workflow_run_id)
                or binding.commands.filter(
                    command_type=RuntimeCommandType.START,
                    status__in=[RuntimeCommandStatus.DELIVERED, RuntimeCommandStatus.APPLIED],
                ).exists()
            )
            supervisor_inside_retention = (
                binding.stopped_at is None or binding.stopped_at >= retention_cutoff
            )
            if supervisor_inside_retention:
                # A post-Temporal/pre-receipt crash may leave a recent history
                # without a PostgreSQL receipt. Replay it when found, but only a
                # receipt makes its presence mandatory.
                targets.append(
                    ReplayTarget(
                        workflow_id=binding.workflow_id,
                        required=supervisor_receipted,
                        expected_run_id=binding.latest_workflow_run_id or None,
                    )
                )
            elif supervisor_receipted:
                expired_targets += 1

            for program in GrowthProgram.objects.filter(
                runtime_binding=binding,
            ).order_by("started_at", "id"):
                workflow_id = program_supervisor_workflow_id_v2(
                    team_id=str(program.team_id),
                    activation_epoch=program.activation_epoch,
                    growth_program_id=str(program.id),
                )
                receipt = program.statistics.get(PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2)
                required = receipt is not None
                expected_run_id = None
                if receipt is not None:
                    if not isinstance(receipt, dict):
                        raise CommandError(
                            "Program Supervisor start receipt is not an object: "
                            f"program_id={program.id}"
                        )
                    receipt_document = dict(receipt)
                    declared_hash = receipt_document.pop("content_hash", None)
                    if (
                        declared_hash != canonical_sha256(receipt_document)
                        or receipt.get("workflow_id") != workflow_id
                        or receipt.get("growth_program_id") != str(program.id)
                        or receipt.get("runtime_binding_id") != str(binding.id)
                        or receipt.get("external_side_effect_count") != 0
                        or not isinstance(receipt.get("first_execution_run_id"), str)
                        or not receipt["first_execution_run_id"]
                    ):
                        raise CommandError(
                            "Program Supervisor start receipt failed its immutable fence: "
                            f"program_id={program.id}"
                        )
                    expected_run_id = receipt["first_execution_run_id"]
                if supervisor_inside_retention:
                    # The stable ID makes a post-start/pre-receipt crash
                    # discoverable; the PG start receipt makes history mandatory.
                    targets.append(
                        ReplayTarget(
                            workflow_id=workflow_id,
                            required=required,
                            expected_run_id=expected_run_id,
                        )
                    )
                elif required:
                    expired_targets += 1

            for team_run in binding.team_runs.prefetch_related("commands").order_by("created_at"):
                run_receipted = any(
                    command.command_type in [RuntimeCommandType.START, RuntimeCommandType.WAKE]
                    and command.status
                    in [RuntimeCommandStatus.DELIVERED, RuntimeCommandStatus.APPLIED]
                    for command in team_run.commands.all()
                )
                run_inside_retention = (
                    team_run.completed_at is None or team_run.completed_at >= retention_cutoff
                )
                if not run_inside_retention:
                    if team_run.started_at is not None or run_receipted:
                        expired_targets += 1
                    continue
                if team_run.started_at is not None or run_receipted:
                    targets.append(
                        ReplayTarget(
                            workflow_id=team_run.child_workflow_id,
                            # A delivered command can be cancelled before the
                            # child exists. mark_started is durable proof that a
                            # child history must be present.
                            required=team_run.started_at is not None,
                            expected_run_id=team_run.child_workflow_run_id or None,
                        )
                    )
            replay_inputs.append((binding, tuple(targets)))

        replayed, optional_missing = asyncio.run(self._replay(tuple(replay_inputs)))
        self.stdout.write(
            self.style.SUCCESS(
                "Growth runtime replay passed: "
                f"bindings={len(replay_inputs)} histories={replayed} "
                f"optional_missing={optional_missing} expired={expired_targets}"
            )
        )

    @staticmethod
    async def _resolve_namespace_retentions(
        bindings: tuple[TeamRuntimeBinding, ...],
        *,
        override_hours: int | None,
    ) -> dict[str, timedelta]:
        namespaces: dict[str, TeamRuntimeBinding] = {}
        for binding in bindings:
            namespaces.setdefault(binding.temporal_namespace, binding)

        if override_hours is not None:
            retention = timedelta(hours=override_hours)
            return {namespace: retention for namespace in namespaces}

        retentions: dict[str, timedelta] = {}
        for namespace, binding in namespaces.items():
            runtime_settings = RuntimeConnectionSettings(
                address=settings.GROWTH_TEMPORAL_ADDRESS,
                namespace=namespace,
                task_queue=binding.task_queue,
            )
            client = await connect_runtime_client(runtime_settings)
            try:
                response = await client.workflow_service.describe_namespace(
                    DescribeNamespaceRequest(namespace=namespace),
                    retry=True,
                    timeout=TEMPORAL_RPC_TIMEOUT,
                )
            except RPCError as exc:
                raise CommandError(
                    f"Could not read Temporal retention for namespace={namespace}: {exc}"
                ) from exc
            retention = response.config.workflow_execution_retention_ttl.ToTimedelta()
            if retention <= timedelta(0):
                raise CommandError(
                    "Temporal namespace returned an invalid workflow retention: "
                    f"namespace={namespace} retention={retention}"
                )
            retentions[namespace] = retention
        return retentions

    @staticmethod
    async def _list_workflow_execution_chain(
        client: Any,
        *,
        workflow_id: str,
    ) -> tuple[Any, ...]:
        observed: dict[tuple[str, str], Any] = {}
        stable_observations = 0
        last_visibility_keys: frozenset[tuple[str, str]] | None = None
        last_rpc_error: RPCError | None = None

        for attempt in range(1, VISIBILITY_MAX_ATTEMPTS + 1):
            try:
                executions = client.list_workflows(
                    f'WorkflowId = "{workflow_id}"',
                    rpc_timeout=TEMPORAL_RPC_TIMEOUT,
                )
                current_executions = [execution async for execution in executions]
            except RPCError as exc:
                last_rpc_error = exc
                stable_observations = 0
            else:
                last_rpc_error = None
                for execution in current_executions:
                    observed[(execution.id, execution.run_id)] = execution
                visibility_keys = frozenset(
                    (execution.id, execution.run_id) for execution in current_executions
                )
                if visibility_keys and visibility_keys == last_visibility_keys:
                    stable_observations += 1
                elif visibility_keys:
                    stable_observations = 1
                else:
                    stable_observations = 0
                last_visibility_keys = visibility_keys

            if attempt < VISIBILITY_MAX_ATTEMPTS:
                await asyncio.sleep(VISIBILITY_RETRY_DELAY_SECONDS)

        if last_rpc_error is not None:
            raise CommandError(
                "Temporal visibility query failed after "
                f"{VISIBILITY_MAX_ATTEMPTS} attempts: workflow_id={workflow_id}: "
                f"{last_rpc_error}"
            ) from last_rpc_error
        if observed and stable_observations >= VISIBILITY_STABLE_OBSERVATIONS:
            return tuple(observed.values())
        if observed:
            raise CommandError(
                "Temporal visibility results did not stabilize after "
                f"{VISIBILITY_MAX_ATTEMPTS} attempts: workflow_id={workflow_id}"
            )
        return tuple(observed.values())

    @staticmethod
    async def _replay(
        replay_inputs: tuple[tuple[TeamRuntimeBinding, tuple[ReplayTarget, ...]], ...],
    ) -> tuple[int, int]:
        replayer = Replayer(
            workflows=[
                CompanyAutopilotRootWorkflowV1,
                CompanyGrowthSupervisorWorkflow,
                CompanyGrowthTeamRunWorkflow,
                PortfolioOfflineReplayTeamRunWorkflow,
                JourneyOfflineReplayTeamRunWorkflow,
                ProgramJourneyOfflineReplayTeamRunWorkflow,
                ProgramGrowthSupervisorWorkflowV2,
            ],
            plugins=[pydantic_ai_plugin()],
        )
        replayed = 0
        optional_missing = 0
        clients = {}
        for binding, targets in replay_inputs:
            client_key = (binding.temporal_namespace, binding.task_queue)
            client = clients.get(client_key)
            if client is None:
                runtime_settings = RuntimeConnectionSettings(
                    address=settings.GROWTH_TEMPORAL_ADDRESS,
                    namespace=binding.temporal_namespace,
                    task_queue=binding.task_queue,
                )
                client = await connect_runtime_client(runtime_settings)
                clients[client_key] = client
            for target in targets:
                executions = await Command._list_workflow_execution_chain(
                    client,
                    workflow_id=target.workflow_id,
                )
                observed_run_ids = {execution.run_id for execution in executions}
                if (
                    target.expected_run_id is not None
                    and target.expected_run_id not in observed_run_ids
                ):
                    raise CommandError(
                        "Temporal visibility is missing the receipted execution: "
                        f"binding={binding.id} workflow_id={target.workflow_id} "
                        f"expected_run_id={target.expected_run_id}"
                    )
                workflow_history_count = 0
                for execution in executions:
                    history = await Command._fetch_history(
                        client,
                        workflow_id=execution.id,
                        run_id=execution.run_id,
                    )
                    result = await replayer.replay_workflow(history)
                    if result.replay_failure is not None:
                        raise CommandError(
                            f"Replay failed for {execution.id}/{execution.run_id}: "
                            f"{result.replay_failure}"
                        )
                    replayed += 1
                    workflow_history_count += 1
                if workflow_history_count == 0 and target.required:
                    raise CommandError(
                        "Temporal history coverage is incomplete: "
                        f"binding={binding.id} workflow_id={target.workflow_id}"
                    )
                if workflow_history_count == 0:
                    optional_missing += 1
        return replayed, optional_missing

    @staticmethod
    async def _fetch_history(
        client: Any,
        *,
        workflow_id: str,
        run_id: str,
    ) -> Any:
        last_rpc_error: RPCError | None = None
        for attempt in range(1, HISTORY_FETCH_MAX_ATTEMPTS + 1):
            try:
                return await client.get_workflow_handle(
                    workflow_id,
                    run_id=run_id,
                ).fetch_history(rpc_timeout=TEMPORAL_RPC_TIMEOUT)
            except RPCError as exc:
                last_rpc_error = exc
                if attempt < HISTORY_FETCH_MAX_ATTEMPTS:
                    await asyncio.sleep(HISTORY_FETCH_RETRY_DELAY_SECONDS)

        raise CommandError(
            "Temporal history fetch failed after "
            f"{HISTORY_FETCH_MAX_ATTEMPTS} attempts: "
            f"workflow_id={workflow_id} run_id={run_id}: {last_rpc_error}"
        ) from last_rpc_error
