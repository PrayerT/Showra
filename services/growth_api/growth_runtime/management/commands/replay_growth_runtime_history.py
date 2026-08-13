from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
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
from growth_runtime.live_page_content_django_port import LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1
from growth_runtime.live_page_content_workflows import LivePageContentWorkflowV1
from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundBatchReceiptV2,
    LiveResearchDiscoveryRoundSourceVerifierClaimV2,
)
from growth_runtime.live_research_discovery_round_names import (
    live_research_initial_source_verifier_child_workflow_id_v2,
    live_research_round_source_verifier_child_workflow_id_v2,
)
from growth_runtime.live_research_discovery_round_workflows import (
    LiveResearchDiscoveryRoundWorkflowV2,
)
from growth_runtime.live_research_product_truth_names import (
    live_research_product_truth_child_workflow_id_v1,
)
from growth_runtime.live_research_product_truth_workflows import (
    LiveResearchProductTruthWorkflowV1,
)
from growth_runtime.live_research_round_planning import (
    LiveResearchSourceVerifierTerminalV2,
)
from growth_runtime.live_research_supervisor_workflows import (
    LiveResearchSupervisorWorkflowV1,
)
from growth_runtime.live_research_team_replay_compatibility import (
    LiveResearchTeamRunReplayCompatibilityWorkflowV2,
)
from growth_runtime.portfolio_workflows import PortfolioOfflineReplayTeamRunWorkflow
from growth_runtime.program_supervisor import ProgramGrowthSupervisorWorkflowV2
from growth_runtime.program_supervisor_dispatcher import (
    program_supervisor_workflow_id_v2,
)
from growth_runtime.program_supervisor_django_port import (
    PROGRAM_SUPERVISOR_START_RECEIPT_KEY_V2,
)
from growth_runtime.runtime import connect_runtime_client, pydantic_ai_plugin
from growth_runtime.source_verifier_workflows import SourceVerifierLiveTeamRunWorkflowV3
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
CONTINUATION_BATCH_USAGE_KEY_V2 = "live_research_discovery_round_batch_receipt_v2"
CONTINUATION_CLAIMS_USAGE_KEY_V2 = "live_research_discovery_round_source_verifier_claims_v2"
CONTINUATION_TERMINALS_USAGE_KEY_V2 = "live_research_discovery_round_source_verifier_terminals_v2"
INITIAL_BATCH_USAGE_KEY_V2 = "live_research_initial_round_batch_v2"
INITIAL_CLAIMS_USAGE_KEY_V2 = "live_research_initial_round_source_verifier_claims_v2"
INITIAL_TERMINALS_USAGE_KEY_V2 = "live_research_initial_round_source_verifier_terminals_v2"
LEGACY_PRODUCT_TRUTH_LEDGER_SCHEMA_V1 = "live-operational-materialization-v1"


@dataclass(frozen=True, slots=True)
class ReplayTarget:
    workflow_id: str
    required: bool
    expected_run_id: str | None = None


def _product_truth_child_replay_target(
    *,
    binding: Any,
    command: Any,
) -> ReplayTarget | None:
    """Derive the real ProductTruth child ID from a durable root command.

    Historical ProductTruth materialization rows used an internal
    ``live-product-truth:*`` ledger key as ``TeamRun.child_workflow_id``.  That
    key was never a Temporal workflow ID.  The root command is the immutable
    source for the requesting integrated TeamRun ref and therefore for the
    actual stable ProductTruth child ID.
    """

    payload = command.payload if isinstance(command.payload, Mapping) else {}
    raw_input: object = None
    if command.command_type == RuntimeCommandType.START:
        raw_supervisor = payload.get("live_research_supervisor_input")
        if isinstance(raw_supervisor, Mapping):
            raw_input = raw_supervisor.get("initial_run_input")
    elif command.command_type == RuntimeCommandType.WAKE:
        raw_input = payload.get("live_research_run_input")
    if not isinstance(raw_input, Mapping):
        # Continuation-round WAKEs deliberately skip ProductTruth and carry a
        # different input key, while non-Agent-led bindings have neither key.
        return None

    expected = {
        "organization_id": f"organization:{binding.organization_id}",
        "team_id": f"company-growth-team:{binding.team_id}",
        "runtime_binding_id": f"runtime-binding:{binding.id}",
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
    }
    if any(raw_input.get(field) != value for field, value in expected.items()):
        raise CommandError(
            "ProductTruth replay command crossed its runtime binding: "
            f"binding_id={binding.id} command_id={command.id}"
        )
    requesting_team_run_ref = raw_input.get("team_run_id")
    if not isinstance(requesting_team_run_ref, str) or not requesting_team_run_ref:
        raise CommandError(
            "ProductTruth replay command is missing its requesting TeamRun: "
            f"binding_id={binding.id} command_id={command.id}"
        )
    try:
        workflow_id = live_research_product_truth_child_workflow_id_v1(
            team_id=str(raw_input["team_id"]),
            activation_epoch=int(raw_input["activation_epoch"]),
            requesting_team_run_ref=requesting_team_run_ref,
        )
    except (TypeError, ValueError) as exc:
        raise CommandError(
            "ProductTruth replay command has invalid child lineage: "
            f"binding_id={binding.id} command_id={command.id}"
        ) from exc
    # A delivered root command may be stopped before StartChild is recorded.
    # Keep the deterministic target optional: if visibility finds it, replay
    # is mandatory; if it never existed, absence is not a false release block.
    return ReplayTarget(workflow_id=workflow_id, required=False)


def _is_legacy_product_truth_ledger(team_run: Any) -> bool:
    child_workflow_id = str(team_run.child_workflow_id or "")
    usage = team_run.usage if isinstance(team_run.usage, Mapping) else {}
    if child_workflow_id.startswith("live-product-truth:"):
        if usage.get("schema") != LEGACY_PRODUCT_TRUTH_LEDGER_SCHEMA_V1:
            raise CommandError(
                f"ProductTruth ledger row has an invalid schema: team_run_id={team_run.id}"
            )
        return True
    return False


def _live_page_content_replay_target(team_run: Any) -> ReplayTarget | None:
    """Validate and discover a dedicated ContentSpecialist Workflow history.

    Page-content runs are dispatched outside the root Supervisor command
    outbox, so their PostgreSQL TeamRun is the durable discovery index.  A
    prepared-only row is an optional target (covering a start-before-receipt
    crash); a recorded first execution run ID or Activity start makes the
    Temporal history mandatory.
    """

    workflow_id = str(team_run.child_workflow_id or "")
    if not workflow_id.startswith("live-page-content:"):
        return None
    usage = team_run.usage if isinstance(team_run.usage, Mapping) else {}
    raw_input = usage.get("run_input")
    if not isinstance(raw_input, Mapping):
        raise CommandError(
            f"LIVE page-content replay ledger has no frozen run input: team_run_id={team_run.id}"
        )
    journey_ref = raw_input.get("journey_ref")
    journey_version = raw_input.get("journey_version")
    if (
        not isinstance(journey_ref, str)
        or not journey_ref.startswith("prospect-journey:")
        or not isinstance(journey_version, int)
        or isinstance(journey_version, bool)
        or journey_version < 1
    ):
        raise CommandError(
            "LIVE page-content replay ledger has invalid Journey lineage: "
            f"team_run_id={team_run.id}"
        )
    journey_id = journey_ref.removeprefix("prospect-journey:")
    organization_id = str(team_run.organization_id)
    expected_workflow_id = f"live-page-content:{organization_id}:{journey_id}:v{journey_version}"
    expected = {
        "schema_version": "showra.growth.live-page-content-run-input.v1",
        "organization_id": f"organization:{organization_id}",
        "runtime_binding_id": f"runtime-binding:{team_run.runtime_binding_id}",
        "team_run_id": f"team-run:{team_run.id}",
        "workflow_id": expected_workflow_id,
        "execution_mode": "LIVE",
    }
    if (
        usage.get("schema_version") != LIVE_PAGE_CONTENT_LEDGER_SCHEMA_V1
        or any(raw_input.get(field) != value for field, value in expected.items())
        or workflow_id != expected_workflow_id
        or team_run.execution_mode != "LIVE"
        or team_run.simulation
        or team_run.scenario_id is not None
    ):
        raise CommandError(
            "LIVE page-content replay ledger crossed its frozen runtime scope: "
            f"team_run_id={team_run.id}"
        )
    first_execution_run_id = str(team_run.child_workflow_run_id or "").strip()
    if len(first_execution_run_id) > 255:
        raise CommandError(
            "LIVE page-content replay ledger has an invalid Temporal run ID: "
            f"team_run_id={team_run.id}"
        )
    return ReplayTarget(
        workflow_id=workflow_id,
        required=bool(first_execution_run_id) or team_run.started_at is not None,
        expected_run_id=first_execution_run_id or None,
    )


def _source_verifier_child_replay_targets(
    *,
    team_run_id: str,
    usage: object,
) -> tuple[ReplayTarget, ...]:
    """Project durable per-issuer child histories from the round ledger."""

    if not isinstance(usage, dict):
        return ()
    configured = tuple(
        item
        for item in (
            (
                "INITIAL",
                INITIAL_BATCH_USAGE_KEY_V2,
                INITIAL_CLAIMS_USAGE_KEY_V2,
                INITIAL_TERMINALS_USAGE_KEY_V2,
            ),
            (
                "CONTINUATION",
                CONTINUATION_BATCH_USAGE_KEY_V2,
                CONTINUATION_CLAIMS_USAGE_KEY_V2,
                CONTINUATION_TERMINALS_USAGE_KEY_V2,
            ),
        )
        if item[1] in usage
    )
    if not configured:
        return ()
    if len(configured) != 1:
        raise CommandError(
            "TeamRun carries both initial and continuation discovery batch ledgers: "
            f"team_run_id={team_run_id}"
        )
    round_kind, batch_key, claims_key, terminals_key = configured[0]
    try:
        batch = LiveResearchDiscoveryRoundBatchReceiptV2.model_validate_json(
            json.dumps(usage[batch_key], ensure_ascii=False, sort_keys=True)
        )
    except (TypeError, ValueError) as exc:
        raise CommandError(
            f"SourceVerifier replay batch ledger is invalid: team_run_id={team_run_id}"
        ) from exc
    raw_claims = usage.get(claims_key, {})
    raw_terminals = usage.get(terminals_key, {})
    if not isinstance(raw_claims, dict) or not isinstance(raw_terminals, dict):
        raise CommandError(
            f"SourceVerifier replay settlement ledger is invalid: team_run_id={team_run_id}"
        )
    plans = {plan.issuer_key_ref: plan for plan in batch.source_verifier_plans}
    if not set(raw_claims).issubset(plans) or not set(raw_terminals).issubset(raw_claims):
        raise CommandError(
            f"SourceVerifier replay settlement crossed its batch plan: team_run_id={team_run_id}"
        )
    for issuer_key_ref, raw_claim in raw_claims.items():
        try:
            claim = LiveResearchDiscoveryRoundSourceVerifierClaimV2.model_validate_json(
                json.dumps(raw_claim, ensure_ascii=False, sort_keys=True)
            )
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "SourceVerifier replay claim ledger is invalid: "
                f"team_run_id={team_run_id} issuer={issuer_key_ref}"
            ) from exc
        plan = plans[issuer_key_ref]
        if (
            claim.team_run_id != batch.team_run_id
            or claim.organization_id != batch.organization_id
            or claim.issuer_key_ref != issuer_key_ref
            or claim.plan_ref != plan.plan_ref
            or claim.plan_hash != plan.plan_hash
        ):
            raise CommandError(
                "SourceVerifier replay claim crossed its batch plan: "
                f"team_run_id={team_run_id} issuer={issuer_key_ref}"
            )
    required_issuers: set[str] = set()
    for issuer_key_ref, raw_terminal in raw_terminals.items():
        try:
            terminal = LiveResearchSourceVerifierTerminalV2.model_validate_json(
                json.dumps(raw_terminal, ensure_ascii=False, sort_keys=True)
            )
        except (TypeError, ValueError) as exc:
            raise CommandError(
                "SourceVerifier replay terminal ledger is invalid: "
                f"team_run_id={team_run_id} issuer={issuer_key_ref}"
            ) from exc
        plan = plans[issuer_key_ref]
        if (
            terminal.issuer_key_ref != issuer_key_ref
            or terminal.run_input_ref != plan.run_input_ref
            or terminal.run_input_hash != plan.run_input_hash
            or terminal.evidence_index_ref != plan.evidence_index_ref
            or terminal.evidence_index_hash != plan.evidence_index_hash
        ):
            raise CommandError(
                "SourceVerifier replay terminal crossed its batch plan: "
                f"team_run_id={team_run_id} issuer={issuer_key_ref}"
            )
        # SUCCEEDED/FAILED are produced only after a child result crosses the
        # parent boundary. UNKNOWN may also mean StartChild was rejected, so
        # its history remains optional.
        if terminal.state in {"SUCCEEDED", "FAILED"}:
            required_issuers.add(issuer_key_ref)
    targets: list[ReplayTarget] = []
    for plan in batch.source_verifier_plans:
        workflow_id = (
            live_research_initial_source_verifier_child_workflow_id_v2(
                plan_ref=plan.plan_ref,
                plan_hash=plan.plan_hash,
            )
            if round_kind == "INITIAL"
            else live_research_round_source_verifier_child_workflow_id_v2(
                team_run_id=plan.run_input.team_run_id,
                issuer_key_ref=plan.issuer_key_ref,
                evidence_index_hash=plan.run_input.evidence_index_hash,
            )
        )
        targets.append(
            ReplayTarget(
                workflow_id=workflow_id,
                required=plan.issuer_key_ref in required_issuers,
            )
        )
    return tuple(targets)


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

            product_truth_targets: dict[str, ReplayTarget] = {}
            for command in binding.commands.filter(
                command_type__in=[RuntimeCommandType.START, RuntimeCommandType.WAKE],
                status__in=[
                    RuntimeCommandStatus.DELIVERED,
                    RuntimeCommandStatus.APPLIED,
                ],
            ).order_by("domain_revision", "id"):
                target = _product_truth_child_replay_target(
                    binding=binding,
                    command=command,
                )
                if target is not None:
                    product_truth_targets[target.workflow_id] = target
            targets.extend(product_truth_targets.values())

            for team_run in binding.team_runs.prefetch_related("commands").order_by("created_at"):
                if _is_legacy_product_truth_ledger(team_run):
                    # This row is PostgreSQL materialization lineage, not a
                    # Temporal child.  Its real child target was derived from
                    # the START/WAKE command above.
                    continue
                run_receipted = any(
                    command.command_type in [RuntimeCommandType.START, RuntimeCommandType.WAKE]
                    and command.status
                    in [RuntimeCommandStatus.DELIVERED, RuntimeCommandStatus.APPLIED]
                    for command in team_run.commands.all()
                )
                run_inside_retention = (
                    team_run.completed_at is None or team_run.completed_at >= retention_cutoff
                )
                page_content_target = _live_page_content_replay_target(team_run)
                if page_content_target is not None:
                    if run_inside_retention:
                        targets.append(page_content_target)
                    elif page_content_target.required:
                        expired_targets += 1
                    continue
                source_verifier_targets = _source_verifier_child_replay_targets(
                    team_run_id=str(team_run.id),
                    usage=team_run.usage,
                )
                if not run_inside_retention:
                    if team_run.started_at is not None or run_receipted:
                        expired_targets += 1
                    expired_targets += sum(target.required for target in source_verifier_targets)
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
                targets.extend(source_verifier_targets)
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
                LiveResearchSupervisorWorkflowV1,
                LiveResearchProductTruthWorkflowV1,
                LiveResearchTeamRunReplayCompatibilityWorkflowV2,
                LiveResearchDiscoveryRoundWorkflowV2,
                SourceVerifierLiveTeamRunWorkflowV3,
                LivePageContentWorkflowV1,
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
