from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from growth_runtime.autopilot_contracts import (
    AutopilotRootInputV1,
    AutopilotWakeCommandV1,
)
from growth_runtime.autopilot_dispatcher import AutopilotRuntimeDispatcherV1
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.contracts import (
    RuntimeCancelCommandV1,
    RuntimeControlCommandV1,
    RuntimeWakeCommandV1,
    SupervisorInputV1,
    TeamRunInputV1,
    TeamRunTerminalV1,
)
from growth_runtime.dispatcher import TemporalRuntimeDispatcher
from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundRunInputV2,
)
from growth_runtime.live_research_round_scheduler import (
    LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2,
)
from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorControlCommandV1,
    LiveResearchSupervisorInputV1,
    LiveResearchSupervisorWakeCommandV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_research_team_contracts import LiveResearchTeamRunInputV1
from growth_runtime.live_research_team_dispatcher import (
    LiveResearchSupervisorDispatcherV1,
)
from growth_runtime.live_shadow_contracts import LiveShadowControlCommandV1
from growth_runtime.live_shadow_dispatcher import LiveShadowDispatcherV1
from growth_runtime.live_shadow_names import LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
from growth_runtime.runtime import (
    TemporalWorkflowExecutionDescription,
    connect_runtime_client,
    describe_workflow_execution,
)

from .models import (
    ExecutionProfile,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamWorkItemStatus,
)
from .services import (
    apply_supervisor_snapshot,
    cancel_open_runtime_probe_runs,
    finalize_runtime_probe_terminal,
    reconcile_closed_workflow_terminal,
)


@dataclass(frozen=True, slots=True)
class PreparedRuntimeDispatch:
    outbox_id: uuid.UUID
    command_id: uuid.UUID
    message_type: str
    workflow_id: str
    namespace: str
    task_queue: str
    execution_profile: str = ExecutionProfile.RUNTIME_PROBE
    supervisor_input: SupervisorInputV1 | None = None
    autopilot_input: AutopilotRootInputV1 | None = None
    control_command: RuntimeControlCommandV1 | None = None
    wake_command: RuntimeWakeCommandV1 | None = None
    autopilot_wake_command: AutopilotWakeCommandV1 | None = None
    cancel_command: RuntimeCancelCommandV1 | None = None
    terminal: TeamRunTerminalV1 | None = None
    live_research_supervisor_input: LiveResearchSupervisorInputV1 | None = None
    live_research_control_command: LiveResearchSupervisorControlCommandV1 | None = None
    live_research_wake_command: LiveResearchSupervisorWakeCommandV1 | None = None
    legacy_live_shadow_control_command: LiveShadowControlCommandV1 | None = None


LIVE_RESEARCH_RUNTIME_LANE_V2 = "AGENT_LED_LIVE_RESEARCH_V2"
LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1 = "LEGACY_LIVE_SHADOW_SEARCH_ONLY_V1"


class LiveShadowRuntimeLaneError(RuntimeError):
    """Fail-closed error for an unknown or unavailable LIVE_SHADOW lane."""


def _live_shadow_runtime_lane(task_queue: str) -> str:
    if task_queue == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1:
        return LIVE_RESEARCH_RUNTIME_LANE_V2
    if task_queue == LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1:
        return LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1
    raise LiveShadowRuntimeLaneError(
        "LIVE_SHADOW_RUNTIME_LANE_UNSUPPORTED: binding task_queue is neither the "
        "legacy LIVE Shadow queue nor the Agent-led LIVE research queue"
    )


@shared_task(bind=True, max_retries=4, name="growth.runtime.dispatch_outbox")
def dispatch_runtime_outbox_message(self, message_id: str) -> dict[str, str]:
    prepared = _claim_and_prepare(uuid.UUID(message_id))
    if prepared is None:
        return {"status": "noop", "message_id": message_id}
    try:
        if prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
            assert prepared.terminal is not None
            finalize_runtime_probe_terminal(terminal=prepared.terminal)
        runtime_result = asyncio.run(_dispatch_to_temporal(prepared))
    except Exception as exc:
        if prepared.message_type == RuntimeCommandType.STOP:
            try:
                binding_id = (
                    RuntimeOutboxMessage.objects.filter(pk=prepared.outbox_id)
                    .values_list("runtime_binding_id", flat=True)
                    .get()
                )
                reconciliation = _try_reconcile_closed_execution(binding_id)
            except Exception:
                reconciliation = None
            if reconciliation is not None:
                return {
                    "status": "already_closed",
                    "message_id": message_id,
                    "close_status": str(reconciliation["close_status"]),
                }
        terminal = _record_dispatch_failure(prepared.outbox_id, exc)
        if terminal:
            return {"status": "dead_letter", "message_id": message_id}
        raise self.retry(exc=exc, countdown=2) from exc
    _record_dispatch_success(prepared, runtime_result)
    return {"status": "delivered", "message_id": message_id}


@shared_task(name="growth.runtime.dispatch_pending_outbox")
def dispatch_pending_runtime_outbox(*, batch_size: int = 100) -> int:
    message_ids = list(
        RuntimeOutboxMessage.objects.filter(
            status__in=[OutboxStatus.PENDING, OutboxStatus.FAILED],
            available_at__lte=timezone.now(),
        )
        .order_by("available_at", "created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    for message_id in message_ids:
        dispatch_runtime_outbox_message.delay(str(message_id))
    return len(message_ids)


@shared_task(bind=True, max_retries=4, name="growth.runtime.reconcile_binding")
def reconcile_runtime_binding(self, binding_id: str) -> dict[str, str]:
    binding = TeamRuntimeBinding.objects.get(pk=binding_id)
    try:
        snapshot = asyncio.run(
            _query_supervisor(
                namespace=binding.temporal_namespace,
                task_queue=binding.task_queue,
                workflow_id=binding.workflow_id,
                execution_profile=binding.execution_profile,
            )
        )
        if (
            binding.execution_profile == ExecutionProfile.LIVE_SHADOW
            and _live_shadow_runtime_lane(binding.task_queue) == LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1
        ):
            snapshot = _normalize_legacy_live_shadow_snapshot(
                binding=binding,
                snapshot=snapshot,
            )
        apply_supervisor_snapshot(binding_id=binding.id, snapshot=snapshot)
        binding.refresh_from_db(fields=["desired_state", "observed_state"])
        if (
            binding.desired_state == RuntimeDesiredState.STOPPED
            and binding.observed_state != RuntimeObservedState.STOPPED
        ):
            reconciliation = _try_reconcile_closed_execution(binding.id)
            if reconciliation is not None:
                return {
                    "status": "closed_reconciled",
                    "binding_id": binding_id,
                    "close_status": str(reconciliation["close_status"]),
                }
    except Exception as exc:
        reconciliation = _try_reconcile_closed_execution(binding.id)
        if reconciliation is not None:
            return {
                "status": "closed_reconciled",
                "binding_id": binding_id,
                "close_status": str(reconciliation["close_status"]),
            }
        raise self.retry(exc=exc, countdown=3) from exc
    return {"status": "reconciled", "binding_id": binding_id}


def _normalize_legacy_live_shadow_snapshot(
    *,
    binding: TeamRuntimeBinding,
    snapshot: Mapping[str, Any] | Any,
) -> dict[str, Any]:
    """Adapt only a verified legacy snapshot to the common persistence fence.

    The old snapshot schema predates team/binding/epoch fields.  Those fields
    are therefore recovered from PostgreSQL only after the two identifiers
    the old Workflow *does* emit (organization and Study) are proven to belong
    to this exact binding.  Temporal status and run ID are never synthesized.
    """

    if hasattr(snapshot, "model_dump"):
        payload = snapshot.model_dump(mode="json")
    elif isinstance(snapshot, Mapping):
        payload = dict(snapshot)
    else:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_INVALID: legacy Supervisor returned an "
            "unsupported snapshot shape"
        )

    try:
        organization_id = uuid.UUID(str(payload.get("organization_id", "")).rsplit(":", 1)[-1])
        study_id = uuid.UUID(str(payload.get("study_ref", "")).rsplit(":", 1)[-1])
    except (AttributeError, TypeError, ValueError) as exc:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_SCOPE_MISSING: legacy Supervisor did not "
            "return its UUID organization and Study fence"
        ) from exc
    if organization_id != binding.organization_id:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_SCOPE_MISMATCH: organization fence differs "
            "from the persisted binding"
        )

    # Import lazily so the ordinary runtime task worker does not initialize the
    # market-research model graph unless it is reconciling an old history.
    from market_research.models import LiveShadowStudy

    study_matches = LiveShadowStudy.objects.filter(
        id=study_id,
        organization_id=binding.organization_id,
        runtime_binding_id=binding.id,
        runtime_activation_epoch=binding.activation_epoch,
        runtime_generation=binding.generation,
    ).exists()
    if not study_matches:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_SCOPE_MISMATCH: Study is not pinned to the "
            "persisted binding epoch and generation"
        )

    raw_status = str(payload.get("status") or "")
    status = "STOPPED" if raw_status == "COMPLETED" else raw_status
    if status not in {
        "STARTING",
        "WAITING",
        "RUNNING",
        "DRAINING",
        "PAUSED",
        "STOPPING",
        "STOPPED",
    }:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_STATUS_INVALID: legacy Supervisor returned "
            f"unsupported status {raw_status!r}"
        )
    workflow_run_id = str(payload.get("workflow_run_id") or "")
    if not workflow_run_id:
        raise LiveShadowRuntimeLaneError(
            "LEGACY_LIVE_SHADOW_SNAPSHOT_RUN_ID_MISSING: legacy Supervisor did not "
            "return its Temporal run ID"
        )

    return {
        **payload,
        "organization_id": f"organization:{binding.organization_id}",
        "team_id": f"company-growth-team:{binding.team_id}",
        "runtime_binding_id": f"runtime-binding:{binding.id}",
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
        "status": status,
        "workflow_run_id": workflow_run_id,
        # Legacy histories implemented revision ordering themselves but their
        # old query contract did not expose the explicit capability marker.
        "causal_ordering_enabled": False,
    }


async def _describe_workflow_execution(
    *,
    namespace: str,
    task_queue: str,
    workflow_id: str,
) -> TemporalWorkflowExecutionDescription:
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=namespace,
        task_queue=task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    return await describe_workflow_execution(client, workflow_id=workflow_id)


def _try_reconcile_closed_execution(
    binding_id: uuid.UUID | str,
) -> dict[str, Any] | None:
    """Describe and settle only the exact closed execution for a STOPPED binding."""

    try:
        binding = TeamRuntimeBinding.objects.get(pk=binding_id)
        expected = {
            "organization_id": str(binding.organization_id),
            "team_id": str(binding.team_id),
            "runtime_binding_id": str(binding.id),
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "expected_workflow_run_id": binding.latest_workflow_run_id,
        }
        description = asyncio.run(
            _describe_workflow_execution(
                namespace=binding.temporal_namespace,
                task_queue=binding.task_queue,
                workflow_id=binding.workflow_id,
            )
        )
        return reconcile_closed_workflow_terminal(
            binding_id=binding.id,
            receipt={
                **expected,
                "workflow_id": description.workflow_id,
                "workflow_run_id": description.workflow_run_id,
                "close_status": description.close_status,
                "closed_at": description.closed_at,
            },
        )
    except Exception:
        # The normal retry/dead-letter path remains authoritative for network
        # errors, RUNNING executions, stale Runs, and every fence mismatch.
        return None


@shared_task(name="growth.runtime.reconcile_open_bindings")
def reconcile_open_runtime_bindings(*, batch_size: int = 100) -> int:
    binding_ids = list(
        TeamRuntimeBinding.objects.exclude(observed_state=RuntimeObservedState.STOPPED)
        .order_by("last_heartbeat_at", "created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    for binding_id in binding_ids:
        reconcile_runtime_binding.delay(str(binding_id))
    return len(binding_ids)


@shared_task(name="growth.runtime.materialize_pending_live_research_rounds")
def materialize_pending_live_research_rounds(*, batch_size: int = 100) -> int:
    """Recover immutable ITERATE intents into SYSTEM WAKE/outbox rows."""

    # Lazy import keeps generic/legacy runtime workers free from the additive
    # V2 planning graph until this control-plane task actually runs.
    from growth_runtime.live_research_round_scheduler import (
        reconcile_pending_live_research_round_intents_v2,
    )

    return reconcile_pending_live_research_round_intents_v2(batch_size=batch_size)


@shared_task(name="growth.runtime.materialize_pending_doubao_continuations")
def materialize_pending_doubao_continuations(*, batch_size: int = 100) -> int:
    """Recover Doubao whole-web ITERATE decisions into SYSTEM WAKE/outbox rows."""

    from growth_runtime.live_research_doubao_continuation import (
        reconcile_pending_doubao_team_run_continuations,
    )

    return reconcile_pending_doubao_team_run_continuations(batch_size=batch_size)


def _pilot_source_ref(candidate) -> tuple[str, str, str, str] | None:
    for item in candidate.source_ref_documents:
        if not isinstance(item, dict):
            continue
        source_ref = item.get("source_ref")
        source_uri = item.get("source_uri")
        source_id = item.get("source_id")
        terms_content_hash = item.get("terms_content_hash")
        if (
            isinstance(source_ref, str)
            and source_ref
            and isinstance(source_uri, str)
            and source_uri.startswith("https://")
            and isinstance(source_id, str)
            and source_id
            and isinstance(terms_content_hash, str)
            and terms_content_hash.startswith("sha256:")
        ):
            return source_ref, source_uri, source_id, terms_content_hash
    return None


@shared_task(name="growth.runtime.materialize_pilot_checkpoint")
def materialize_pilot_checkpoint_task(
    organization_id: str,
    team_run_id: str,
    *,
    retry_partial: bool = False,
) -> dict[str, int | str]:
    """Finish bounded A-checkpoint evidence and one internal catalog per Study."""

    from django.core.management import call_command

    from growth_runtime.live_research_official_document_authority import (
        resolve_public_web_source_fetch_authority_v1,
    )
    from market_research.models import SearchCandidateObservation, SearchRun
    from market_research.public_web_source_fetch import (
        execute_public_web_source_fetch,
        load_public_web_source_fetch_authority,
    )
    from team_runtime.pilot_checkpoint import resolve_pilot_checkpoint_portfolio
    from team_runtime.pilot_checkpoint_materialization import (
        materialize_agent_canonical_discovery,
    )

    with transaction.atomic():
        run = TeamRun.objects.select_for_update(of=("self",)).get(
            id=uuid.UUID(team_run_id),
            organization_id=uuid.UUID(organization_id),
            execution_mode="LIVE",
            simulation=False,
        )
        usage = dict(run.usage) if isinstance(run.usage, dict) else {}
        state = str(usage.get("pilot_checkpoint_materialization_status", ""))
        if state in {"RUNNING", "COMPLETED"} or (state == "PARTIAL" and not retry_partial):
            return {
                "status": "noop",
                "source_fetch_count": 0,
                "catalog_count": 0,
                "failure_count": 0,
            }
        usage["pilot_checkpoint_materialization_status"] = "RUNNING"
        usage["provider_send_count"] = 0
        usage["customer_side_effect_count"] = 0
        run.usage = usage
        run.save(update_fields=["usage", "updated_at"])

    portfolio = resolve_pilot_checkpoint_portfolio(team_run=run)
    public_fetch_authority = resolve_public_web_source_fetch_authority_v1(
        run.mandate.portfolio_scope
    )
    if public_fetch_authority is None:
        with transaction.atomic():
            run = TeamRun.objects.select_for_update(of=("self",)).get(id=run.id)
            usage = dict(run.usage) if isinstance(run.usage, dict) else {}
            usage.update(
                {
                    "pilot_checkpoint_materialization_status": "PARTIAL",
                    "pilot_checkpoint_source_fetch_count": 0,
                    "pilot_checkpoint_catalog_count": 0,
                    "pilot_checkpoint_failure_count": 1,
                    "pilot_checkpoint_failure_code": ("PUBLIC_WEB_SOURCE_FETCH_AUTHORITY_REQUIRED"),
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                }
            )
            run.usage = usage
            run.save(update_fields=["usage", "updated_at"])
        return {
            "status": "partial",
            "source_fetch_count": 0,
            "catalog_count": 0,
            "failure_count": 1,
        }
    canonical_candidate_count = 0
    canonical_failure_count = 0
    has_doubao_result = bool(
        isinstance(run.usage, dict) and run.usage.get("live_research_doubao_search_results_v1")
    )
    completed_canonical_run = bool(
        portfolio is not None
        and SearchRun.objects.filter(
            organization_id=organization_id,
            study__portfolio_snapshot_id=portfolio.id,
            status="COMPLETED",
        ).exists()
    )
    if (
        portfolio is not None
        and has_doubao_result
        and not completed_canonical_run
        and not SearchCandidateObservation.objects.filter(
            organization_id=organization_id,
            search_run__study__portfolio_snapshot_id=portfolio.id,
        ).exists()
    ):
        try:
            canonical = materialize_agent_canonical_discovery(team_run=run)
            canonical_candidate_count = int(canonical["candidate_count"])
        except Exception:
            canonical_candidate_count = 0
            canonical_failure_count = 1
    candidates = list(
        SearchCandidateObservation.objects.select_related("search_run__study")
        .filter(
            organization_id=organization_id,
            search_run__study__portfolio_snapshot_id=(portfolio.id if portfolio else None),
        )
        .order_by("search_run__study_id", "created_at", "id")
    )
    by_study: dict[uuid.UUID, list] = {}
    for candidate in candidates:
        by_study.setdefault(candidate.search_run.study_id, []).append(candidate)

    fetch_count = 0
    catalog_count = 0
    failure_count = canonical_failure_count
    for study_candidates in by_study.values():
        remaining_fetches = max(
            0,
            public_fetch_authority.max_source_fetches_total - fetch_count,
        )
        fetch_targets = [
            (candidate, source)
            for candidate in study_candidates
            if not candidate.source_evidence_snapshots.filter(fetch_receipt_verified=True).exists()
            and (source := _pilot_source_ref(candidate)) is not None
        ][: min(public_fetch_authority.max_source_fetches_per_study, remaining_fetches)]
        if fetch_targets:
            for candidate, (
                source_ref,
                source_uri,
                source_id,
                terms_content_hash,
            ) in fetch_targets:
                authority = None
                try:
                    authority = load_public_web_source_fetch_authority(
                        organization=run.organization,
                        source_id=source_id,
                        source_urls=(source_uri,),
                        max_source_fetches=1,
                        terms_content_hash=terms_content_hash,
                    )
                    try:
                        execute_public_web_source_fetch(
                            organization=run.organization,
                            candidate=candidate,
                            source_ref=source_ref,
                            authority=authority,
                        )
                        fetch_count += 1
                    except Exception:
                        failure_count += 1
                except Exception:
                    failure_count += 1
                finally:
                    if authority is not None:
                        authority.provider.close()

        if study_candidates:
            try:
                call_command(
                    "run_candidate_product_catalog",
                    organization_id=str(run.organization_id),
                    candidate_id=str(study_candidates[0].id),
                    study_id=str(study_candidates[0].search_run.study_id),
                    execute_approved_read_only=True,
                    verbosity=0,
                )
                catalog_count += 1
            except Exception:
                failure_count += 1

    with transaction.atomic():
        run = TeamRun.objects.select_for_update(of=("self",)).get(id=run.id)
        usage = dict(run.usage) if isinstance(run.usage, dict) else {}
        usage.update(
            {
                "pilot_checkpoint_materialization_status": (
                    "COMPLETED" if failure_count == 0 else "PARTIAL"
                ),
                "pilot_checkpoint_source_fetch_count": fetch_count,
                "pilot_checkpoint_catalog_count": catalog_count,
                "pilot_checkpoint_failure_count": failure_count,
                "pilot_checkpoint_canonical_candidate_count": canonical_candidate_count,
                "provider_send_count": 0,
                "customer_side_effect_count": 0,
            }
        )
        run.usage = usage
        run.save(update_fields=["usage", "updated_at"])
    return {
        "status": "completed" if failure_count == 0 else "partial",
        "source_fetch_count": fetch_count,
        "catalog_count": catalog_count,
        "failure_count": failure_count,
    }


@shared_task(name="growth.runtime.materialize_pending_pilot_checkpoints")
def materialize_pending_pilot_checkpoints_task(*, batch_size: int = 20) -> int:
    from django.db.models import Q

    run_ids = list(
        TeamRun.objects.filter(
            execution_mode="LIVE",
            simulation=False,
            status=TeamRunStatus.COMPLETED,
            usage__run_input__product_truth_receipt__portfolio_snapshot_ref__isnull=False,
        )
        .filter(
            Q(usage__pilot_checkpoint_materialization_status__isnull=True)
            | ~Q(
                usage__pilot_checkpoint_materialization_status__in=[
                    "RUNNING",
                    "COMPLETED",
                    "PARTIAL",
                ]
            )
        )
        .order_by("completed_at", "created_at")
        .values_list("organization_id", "id")[:batch_size]
    )
    for organization_id, run_id in run_ids:
        materialize_pilot_checkpoint_task.delay(str(organization_id), str(run_id))
    return len(run_ids)


@transaction.atomic
def _claim_and_prepare(message_id: uuid.UUID) -> PreparedRuntimeDispatch | None:
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related(
            "command",
            "runtime_binding",
            "command__team_run",
            "command__team_run__team",
        )
        .get(pk=message_id)
    )
    if message.status in [OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER]:
        return None
    now = timezone.now()
    if (
        message.status == OutboxStatus.DISPATCHING
        and message.leased_until
        and message.leased_until > now
    ):
        return None
    if message.attempt_count >= message.max_attempts:
        message.status = OutboxStatus.DEAD_LETTER
        message.last_error = "OUTBOX_ATTEMPTS_EXHAUSTED"
        message.save(update_fields=["status", "last_error", "updated_at"])
        if message.command_id:
            _mark_command_failed(message.command, "OUTBOX_ATTEMPTS_EXHAUSTED")
        return None
    if message.command is None or message.runtime_binding is None:
        message.status = OutboxStatus.DEAD_LETTER
        message.last_error = "OUTBOX_TARGET_MISSING"
        message.save(update_fields=["status", "last_error", "updated_at"])
        return None

    command = message.command
    binding = TeamRuntimeBinding.objects.select_for_update().get(pk=message.runtime_binding_id)
    if (
        RuntimeOutboxMessage.objects.filter(
            runtime_binding=binding,
            command__domain_revision__lt=command.domain_revision,
        )
        .exclude(status__in=[OutboxStatus.DELIVERED, OutboxStatus.DEAD_LETTER])
        .exists()
    ):
        # Claiming the binding row serializes workers. A later causal revision
        # remains pending until every earlier outbox message is settled.
        return None

    message.status = OutboxStatus.DISPATCHING
    message.attempt_count += 1
    message.leased_until = now + timedelta(seconds=30)
    message.save(update_fields=["status", "attempt_count", "leased_until", "updated_at"])
    if (
        command.runtime_binding_id != binding.id
        or command.organization_id != message.organization_id
        or command.team_id != message.team_id
        or command.execution_mode != message.execution_mode
        or command.target_generation != binding.generation
    ):
        message.status = OutboxStatus.DEAD_LETTER
        message.leased_until = None
        message.last_error = "RUNTIME_COMMAND_FENCE_MISMATCH"
        message.save(update_fields=["status", "leased_until", "last_error", "updated_at"])
        _mark_command_failed(command, "RUNTIME_COMMAND_FENCE_MISMATCH")
        return None
    base = {
        "outbox_id": message.id,
        "command_id": command.id,
        "message_type": message.message_type,
        "workflow_id": message.workflow_id,
        "namespace": message.temporal_namespace,
        "task_queue": binding.task_queue,
        "execution_profile": binding.execution_profile,
    }
    if message.message_type == RuntimeCommandType.START:
        if binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
            return PreparedRuntimeDispatch(
                **base,
                autopilot_input=_autopilot_input(command),
            )
        if binding.execution_profile == ExecutionProfile.LIVE_SHADOW:
            runtime_lane = _live_shadow_runtime_lane(binding.task_queue)
            _assert_command_runtime_lane(command, runtime_lane=runtime_lane)
            if runtime_lane == LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1:
                # No current product path creates a legacy START.  Keeping the
                # message dispatchable (instead of reinterpreting it as the new
                # Supervisor input) produces an explicit fail-closed diagnostic
                # in _dispatch_to_temporal.
                return PreparedRuntimeDispatch(**base)
            # Mark the exact START fence before Temporal can schedule the first
            # child Activity.  A failed dispatch remains reconcilable/retryable
            # under the same workflow ID and outbox lease.
            if binding.observed_state == RuntimeObservedState.PROVISIONED:
                binding.observed_state = RuntimeObservedState.STARTING
                binding.save(update_fields=["observed_state", "updated_at"])
            return PreparedRuntimeDispatch(
                **base,
                live_research_supervisor_input=_live_research_supervisor_input(command),
            )
        if binding.execution_profile != ExecutionProfile.RUNTIME_PROBE:
            raise RuntimeError(
                f"unsupported runtime execution profile: {binding.execution_profile}"
            )
        probe = _probe_input(command)
        return PreparedRuntimeDispatch(
            **base,
            supervisor_input=SupervisorInputV1(
                organization_id=str(binding.organization_id),
                team_id=str(binding.team_id),
                runtime_binding_id=str(binding.id),
                activation_epoch=binding.activation_epoch,
                binding_generation=binding.generation,
                domain_revision=command.domain_revision,
                initial_probe=probe,
                continue_as_new_every=int(
                    getattr(settings, "GROWTH_SUPERVISOR_CONTINUE_AS_NEW_EVERY", 100)
                ),
            ),
        )
    control = RuntimeControlCommandV1(
        command_id=str(command.id),
        organization_id=str(binding.organization_id),
        team_id=str(binding.team_id),
        runtime_binding_id=str(binding.id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
    )
    if binding.execution_profile == ExecutionProfile.LIVE_SHADOW:
        runtime_lane = _live_shadow_runtime_lane(binding.task_queue)
        _assert_command_runtime_lane(command, runtime_lane=runtime_lane)
        if runtime_lane == LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1:
            if message.message_type == RuntimeCommandType.WAKE:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_WAKE_UNSUPPORTED: the search-only Supervisor "
                    "has no Agent-led TeamRun wake signal"
                )
            if message.message_type not in {
                RuntimeCommandType.PAUSE,
                RuntimeCommandType.RESUME,
                RuntimeCommandType.STOP,
            }:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_COMMAND_UNSUPPORTED: legacy history accepts "
                    "only PAUSE, RESUME, and STOP"
                )
            return PreparedRuntimeDispatch(
                **base,
                legacy_live_shadow_control_command=_legacy_live_shadow_control_command(command),
            )
        live_control = _live_research_control_command(command)
        if message.message_type == RuntimeCommandType.WAKE:
            try:
                old_payload = command.payload.get("live_research_run_input")
                round_payload = command.payload.get("live_research_discovery_round_run_input")
                if (old_payload is None) == (round_payload is None):
                    raise ValueError("WAKE must carry exactly one TeamRun input")
                if round_payload is not None:
                    if command.payload.get("live_research_child_lane") != (
                        LIVE_RESEARCH_DISCOVERY_ROUND_CHILD_LANE_V2
                    ):
                        raise ValueError("continuation child lane drifted")
                    run_input = LiveResearchDiscoveryRoundRunInputV2.model_validate_json(
                        json.dumps(round_payload, ensure_ascii=False, sort_keys=True)
                    )
                else:
                    run_input = LiveResearchTeamRunInputV1.model_validate_json(
                        json.dumps(old_payload, ensure_ascii=False, sort_keys=True)
                    )
                wake_ref = str(command.payload["wake_ref"])
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    "Agent-led LIVE research WAKE has no valid frozen TeamRun input"
                ) from exc
            return PreparedRuntimeDispatch(
                **base,
                live_research_wake_command=LiveResearchSupervisorWakeCommandV1(
                    **live_control.model_dump(exclude={"schema_version"}),
                    wake_ref=wake_ref,
                    run_input=run_input,
                ),
            )
        if message.message_type not in {
            RuntimeCommandType.PAUSE,
            RuntimeCommandType.RESUME,
            RuntimeCommandType.STOP,
        }:
            raise RuntimeError(
                f"unsupported LIVE_SHADOW runtime message type: {message.message_type}"
            )
        return PreparedRuntimeDispatch(
            **base,
            live_research_control_command=live_control,
        )
    if message.message_type == RuntimeCommandType.WAKE:
        if binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
            return PreparedRuntimeDispatch(
                **base,
                autopilot_wake_command=AutopilotWakeCommandV1(
                    **control.model_dump(exclude={"schema_version"}),
                ),
            )
        return PreparedRuntimeDispatch(
            **base,
            wake_command=RuntimeWakeCommandV1(
                **control.model_dump(exclude={"schema_version"}),
                probe=_probe_input(command),
            ),
        )
    if message.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
        probe = _probe_input(command)
        return PreparedRuntimeDispatch(
            **base,
            cancel_command=RuntimeCancelCommandV1(
                **control.model_dump(exclude={"schema_version"}),
                team_run_id=probe.team_run_id,
                child_workflow_id=probe.child_workflow_id,
                desired_state=_desired_state_at_revision(command),
            ),
            terminal=TeamRunTerminalV1(
                **probe.model_dump(exclude={"schema_version"}),
                final_status="CANCELLED",
                error_code="TEAM_RUN_CANCEL_REQUESTED",
            ),
        )
    return PreparedRuntimeDispatch(**base, control_command=control)


def _assert_command_runtime_lane(command, *, runtime_lane: str) -> None:
    claimed_lane = command.payload.get("runtime_lane")
    if claimed_lane is None:
        return
    if claimed_lane != runtime_lane:
        raise LiveShadowRuntimeLaneError(
            "LIVE_SHADOW_RUNTIME_LANE_MISMATCH: command payload lane conflicts with "
            "the binding task_queue"
        )


def _live_research_supervisor_input(command) -> LiveResearchSupervisorInputV1:
    try:
        value = command.payload["live_research_supervisor_input"]
        run_input = LiveResearchSupervisorInputV1.model_validate(value)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError(
            "Agent-led LIVE research START has no valid frozen Supervisor input"
        ) from exc
    binding = command.runtime_binding
    if (
        run_input.organization_id != f"organization:{binding.organization_id}"
        or run_input.team_id != f"company-growth-team:{binding.team_id}"
        or run_input.runtime_binding_id != f"runtime-binding:{binding.id}"
        or run_input.supervisor_workflow_id != binding.workflow_id
        or run_input.activation_epoch != binding.activation_epoch
        or run_input.binding_generation != binding.generation
        or run_input.domain_revision != command.domain_revision
        or run_input.mandate_ref
        != f"growth-mandate:{binding.mandate_id}:v{binding.mandate_version}"
        or run_input.mandate_version != binding.mandate_version
    ):
        raise RuntimeError("Agent-led LIVE research START failed its binding fence")
    return run_input


def _live_research_control_command(
    command,
) -> LiveResearchSupervisorControlCommandV1:
    binding = command.runtime_binding
    return LiveResearchSupervisorControlCommandV1(
        command_id=f"runtime-command:{command.id}",
        organization_id=f"organization:{binding.organization_id}",
        team_id=f"company-growth-team:{binding.team_id}",
        runtime_binding_id=f"runtime-binding:{binding.id}",
        supervisor_workflow_id=binding.workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
    )


def _legacy_live_shadow_control_command(command) -> LiveShadowControlCommandV1:
    binding = command.runtime_binding
    return LiveShadowControlCommandV1(
        command_id=f"runtime-command:{command.id}",
        # The frozen V1 Postgres port compared these three references directly
        # to UUID strings.  Prefixing them would make the historical Workflow
        # reject an otherwise valid STOP as a lineage mismatch.
        organization_id=str(binding.organization_id),
        team_id=str(binding.team_id),
        runtime_binding_id=str(binding.id),
        supervisor_workflow_id=binding.workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
    )


def _autopilot_input(command) -> AutopilotRootInputV1:
    binding = command.runtime_binding
    if (
        binding.execution_mode != "DRY_RUN"
        or binding.execution_profile != ExecutionProfile.OFFLINE_REPLAY
        or not binding.simulation
        or binding.scenario_id is None
        or binding.scenario_version is None
        or not binding.scenario_content_hash
        or command.payload.get("execution_profile") != ExecutionProfile.OFFLINE_REPLAY
        or str(command.payload.get("scenario_id")) != str(binding.scenario_id)
    ):
        raise RuntimeError("OFFLINE_REPLAY START command failed its binding fence")
    team_run = command.team_run
    if team_run is not None and (
        team_run.organization_id != binding.organization_id
        or team_run.team_id != binding.team_id
        or team_run.runtime_binding_id != binding.id
        or team_run.execution_mode != binding.execution_mode
        or team_run.scenario_id != binding.scenario_id
    ):
        raise RuntimeError("OFFLINE_REPLAY START TeamRun failed its binding fence")
    return AutopilotRootInputV1(
        organization_id=str(binding.organization_id),
        team_id=str(binding.team_id),
        runtime_binding_id=str(binding.id),
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        domain_revision=command.domain_revision,
        scenario_id=str(binding.scenario_id),
        scenario_version=binding.scenario_version,
        scenario_content_hash=binding.scenario_content_hash.removeprefix("sha256:"),
        mandate_ref=f"growth-mandate:{binding.mandate_id}:v{binding.mandate_version}",
        mandate_version=binding.mandate_version,
        initial_portfolio_team_run_id=str(team_run.id) if team_run is not None else None,
        run_vertical_slice=True,
        continue_as_new_every=int(getattr(settings, "GROWTH_AUTOPILOT_CONTINUE_AS_NEW_EVERY", 20)),
    )


def _probe_input(command) -> TeamRunInputV1:
    team_run = command.team_run
    if team_run is None:
        raise RuntimeError("runtime probe command has no TeamRun")
    work_item_id = command.payload.get("work_item_id")
    work_items = team_run.work_items.filter(organization=command.organization)
    work_item = work_items.get(pk=work_item_id) if work_item_id else work_items.get()
    binding = command.runtime_binding
    return TeamRunInputV1(
        organization_id=str(command.organization_id),
        team_id=str(command.team_id),
        runtime_binding_id=str(binding.id),
        team_run_id=str(team_run.id),
        work_item_id=str(work_item.id),
        child_workflow_id=team_run.child_workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        deadline_seconds=int(team_run.limits.get("deadline_seconds", 60)),
        recovery_delay_seconds=int(team_run.limits.get("recovery_delay_seconds", 0)),
    )


def _desired_state_at_revision(command) -> str:
    state_command = (
        RuntimeCommand.objects.filter(
            runtime_binding_id=command.runtime_binding_id,
            domain_revision__lte=command.domain_revision,
            command_type__in=[
                RuntimeCommandType.START,
                RuntimeCommandType.PAUSE,
                RuntimeCommandType.RESUME,
                RuntimeCommandType.STOP,
            ],
        )
        .order_by("-domain_revision", "-created_at")
        .values_list("command_type", flat=True)
        .first()
    )
    return {
        RuntimeCommandType.PAUSE: "PAUSED",
        RuntimeCommandType.STOP: "STOPPED",
    }.get(state_command, "RUNNING")


async def _dispatch_to_temporal(prepared: PreparedRuntimeDispatch) -> dict[str, Any]:
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=prepared.namespace,
        task_queue=prepared.task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    if prepared.execution_profile == ExecutionProfile.LIVE_SHADOW:
        runtime_lane = _live_shadow_runtime_lane(prepared.task_queue)
        if runtime_lane == LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1:
            if prepared.message_type == RuntimeCommandType.START:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_START_INPUT_UNAVAILABLE: this old control-plane "
                    "path did not freeze a replay-safe Supervisor START input; do not "
                    "reinterpret it as an Agent-led Supervisor"
                )
            dispatcher = LiveShadowDispatcherV1(
                client,
                task_queue=prepared.task_queue,
            )
            command = prepared.legacy_live_shadow_control_command
            if command is None:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_CONTROL_INPUT_MISSING: no fenced legacy control "
                    "command was prepared"
                )
            try:
                if prepared.message_type == RuntimeCommandType.PAUSE:
                    await dispatcher.pause(prepared.workflow_id, command)
                elif prepared.message_type == RuntimeCommandType.RESUME:
                    await dispatcher.resume(prepared.workflow_id, command)
                elif prepared.message_type == RuntimeCommandType.STOP:
                    await dispatcher.stop(prepared.workflow_id, command)
                else:
                    raise LiveShadowRuntimeLaneError(
                        "LEGACY_LIVE_SHADOW_COMMAND_UNSUPPORTED: legacy history accepts "
                        "only PAUSE, RESUME, and STOP"
                    )
            except LiveShadowRuntimeLaneError:
                raise
            except Exception as exc:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_SUPERVISOR_UNAVAILABLE: Temporal could not "
                    "deliver the control signal. If this binding was created by the "
                    "historical search-only setup without a Supervisor, use the "
                    "explicit legacy retirement command after proving zero in-flight "
                    "network work."
                ) from exc
            return {}
        dispatcher = LiveResearchSupervisorDispatcherV1(
            client,
            task_queue=prepared.task_queue,
        )
        if prepared.message_type == RuntimeCommandType.START:
            assert prepared.live_research_supervisor_input is not None
            handle = await dispatcher.start_supervisor(
                prepared.workflow_id,
                prepared.live_research_supervisor_input,
            )
            return {
                "workflow_run_id": (handle.result_run_id or handle.first_execution_run_id or "")
            }
        if prepared.message_type == RuntimeCommandType.PAUSE:
            assert prepared.live_research_control_command is not None
            await dispatcher.pause(
                prepared.workflow_id,
                prepared.live_research_control_command,
            )
        elif prepared.message_type == RuntimeCommandType.RESUME:
            assert prepared.live_research_control_command is not None
            await dispatcher.resume(
                prepared.workflow_id,
                prepared.live_research_control_command,
            )
        elif prepared.message_type == RuntimeCommandType.STOP:
            assert prepared.live_research_control_command is not None
            await dispatcher.stop(
                prepared.workflow_id,
                prepared.live_research_control_command,
            )
        elif prepared.message_type == RuntimeCommandType.WAKE:
            assert prepared.live_research_wake_command is not None
            await dispatcher.wake(
                prepared.workflow_id,
                prepared.live_research_wake_command,
            )
        else:
            raise RuntimeError(
                f"unsupported LIVE_SHADOW runtime message type: {prepared.message_type}"
            )
        return {}
    if prepared.execution_profile == ExecutionProfile.OFFLINE_REPLAY:
        dispatcher = AutopilotRuntimeDispatcherV1(client, task_queue=prepared.task_queue)
        if prepared.message_type == RuntimeCommandType.START:
            assert prepared.autopilot_input is not None
            handle = await dispatcher.start_root(
                prepared.workflow_id,
                prepared.autopilot_input,
            )
            return {
                "workflow_run_id": (handle.result_run_id or handle.first_execution_run_id or "")
            }
        if prepared.message_type == RuntimeCommandType.PAUSE:
            assert prepared.control_command is not None
            await dispatcher.pause(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.RESUME:
            assert prepared.control_command is not None
            await dispatcher.resume(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.STOP:
            assert prepared.control_command is not None
            await dispatcher.stop(prepared.workflow_id, prepared.control_command)
        elif prepared.message_type == RuntimeCommandType.WAKE:
            assert prepared.autopilot_wake_command is not None
            await dispatcher.wake(
                prepared.workflow_id,
                prepared.autopilot_wake_command,
            )
        else:
            raise RuntimeError(
                f"unsupported OFFLINE_REPLAY runtime message type: {prepared.message_type}"
            )
        return {}
    if prepared.execution_profile != ExecutionProfile.RUNTIME_PROBE:
        raise RuntimeError(f"unsupported runtime execution profile: {prepared.execution_profile}")
    dispatcher = TemporalRuntimeDispatcher(client, task_queue=prepared.task_queue)
    if prepared.message_type == RuntimeCommandType.START:
        assert prepared.supervisor_input is not None
        handle = await dispatcher.start_supervisor(
            prepared.workflow_id,
            prepared.supervisor_input,
        )
        return {"workflow_run_id": handle.result_run_id or handle.first_execution_run_id or ""}
    if prepared.message_type == RuntimeCommandType.PAUSE:
        assert prepared.control_command is not None
        await dispatcher.pause(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.RESUME:
        assert prepared.control_command is not None
        await dispatcher.resume(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.STOP:
        assert prepared.control_command is not None
        await dispatcher.stop(prepared.workflow_id, prepared.control_command)
    elif prepared.message_type == RuntimeCommandType.WAKE:
        assert prepared.wake_command is not None
        await dispatcher.wake(prepared.workflow_id, prepared.wake_command)
    elif prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN:
        assert prepared.cancel_command is not None
        await dispatcher.cancel_team_run(prepared.workflow_id, prepared.cancel_command)
    else:
        raise RuntimeError(f"unsupported runtime message type: {prepared.message_type}")
    return {}


async def _query_supervisor(
    *,
    namespace: str,
    task_queue: str,
    workflow_id: str,
    execution_profile: str,
):
    runtime_settings = RuntimeConnectionSettings(
        address=settings.GROWTH_TEMPORAL_ADDRESS,
        namespace=namespace,
        task_queue=task_queue,
    )
    client = await connect_runtime_client(runtime_settings)
    if execution_profile == ExecutionProfile.LIVE_SHADOW:
        runtime_lane = _live_shadow_runtime_lane(task_queue)
        if runtime_lane == LEGACY_LIVE_SHADOW_RUNTIME_LANE_V1:
            dispatcher = LiveShadowDispatcherV1(client, task_queue=task_queue)
            try:
                return await dispatcher.snapshot(workflow_id)
            except Exception as exc:
                raise LiveShadowRuntimeLaneError(
                    "LEGACY_LIVE_SHADOW_SUPERVISOR_UNAVAILABLE: Temporal could not "
                    "query the historical Supervisor. A supervisor-less search-only "
                    "binding must be retired only through the explicit zero-in-flight "
                    "retirement command."
                ) from exc
        dispatcher = LiveResearchSupervisorDispatcherV1(client, task_queue=task_queue)
        return await dispatcher.snapshot(workflow_id)
    if execution_profile == ExecutionProfile.OFFLINE_REPLAY:
        dispatcher = AutopilotRuntimeDispatcherV1(client, task_queue=task_queue)
        return await dispatcher.get_snapshot(workflow_id)
    if execution_profile != ExecutionProfile.RUNTIME_PROBE:
        raise RuntimeError(f"unsupported runtime execution profile: {execution_profile}")
    dispatcher = TemporalRuntimeDispatcher(client, task_queue=task_queue)
    return await dispatcher.get_snapshot(workflow_id)


@transaction.atomic
def _record_dispatch_success(
    prepared: PreparedRuntimeDispatch,
    runtime_result: dict[str, Any],
) -> None:
    now = timezone.now()
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related(
            "command",
            "runtime_binding",
            "command__team_run",
        )
        .get(pk=prepared.outbox_id)
    )
    if message.status == OutboxStatus.DELIVERED:
        return
    message.status = OutboxStatus.DELIVERED
    message.delivered_at = now
    message.leased_until = None
    message.last_error = ""
    message.save(
        update_fields=[
            "status",
            "delivered_at",
            "leased_until",
            "last_error",
            "updated_at",
        ]
    )
    command = message.command
    if command.status not in [RuntimeCommandStatus.APPLIED, RuntimeCommandStatus.FAILED]:
        command.status = RuntimeCommandStatus.DELIVERED
    command.delivered_at = now
    command.save(update_fields=["status", "delivered_at", "updated_at"])
    binding = message.runtime_binding
    if prepared.message_type == RuntimeCommandType.START:
        if binding.desired_state != RuntimeDesiredState.STOPPED and binding.observed_state in {
            RuntimeObservedState.PROVISIONED,
            RuntimeObservedState.STARTING,
        }:
            binding.observed_state = RuntimeObservedState.STARTING
        binding.latest_workflow_run_id = str(runtime_result.get("workflow_run_id", ""))
        binding.started_at = binding.started_at or now
        binding.last_heartbeat_at = now
        binding.save(
            update_fields=[
                "observed_state",
                "latest_workflow_run_id",
                "started_at",
                "last_heartbeat_at",
                "updated_at",
            ]
        )
    elif prepared.message_type == RuntimeCommandType.CANCEL_TEAM_RUN and command.team_run_id:
        team_run = command.team_run
        if team_run.status in [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING]:
            team_run.status = TeamRunStatus.CANCELLED
            team_run.completed_at = now
            team_run.save(update_fields=["status", "completed_at", "updated_at"])
            team_run.work_items.filter(
                status__in=[TeamWorkItemStatus.QUEUED, TeamWorkItemStatus.RUNNING]
            ).update(status=TeamWorkItemStatus.CANCELLED)
        command.status = RuntimeCommandStatus.APPLIED
        command.applied_at = now
        command.save(update_fields=["status", "applied_at", "updated_at"])
    elif (
        prepared.message_type == RuntimeCommandType.STOP
        and binding.execution_profile == ExecutionProfile.RUNTIME_PROBE
    ):
        cancel_open_runtime_probe_runs(binding_id=binding.id)

    if getattr(settings, "GROWTH_RUNTIME_AUTODISPATCH", True):
        transaction.on_commit(lambda: reconcile_runtime_binding.delay(str(binding.id)))


@transaction.atomic
def _record_dispatch_failure(message_id: uuid.UUID, exc: Exception) -> bool:
    message = (
        RuntimeOutboxMessage.objects.select_for_update(of=("self",))
        .select_related("command")
        .get(pk=message_id)
    )
    if message.status == OutboxStatus.DELIVERED:
        return True
    terminal = message.attempt_count >= message.max_attempts
    message.status = OutboxStatus.DEAD_LETTER if terminal else OutboxStatus.FAILED
    message.leased_until = None
    message.available_at = timezone.now() + timedelta(seconds=min(30, 2**message.attempt_count))
    message.last_error = f"{type(exc).__name__}: {str(exc)[:500]}"
    message.save(
        update_fields=[
            "status",
            "leased_until",
            "available_at",
            "last_error",
            "updated_at",
        ]
    )
    if terminal and message.command is not None:
        _mark_command_failed(message.command, "TEMPORAL_DISPATCH_FAILED", message.last_error)
    return terminal


def _mark_command_failed(command, error_code: str, details: str = "") -> None:
    command.status = RuntimeCommandStatus.FAILED
    command.failed_at = timezone.now()
    command.error_code = error_code
    command.error_details = {"message": details[:500]} if details else {}
    command.save(
        update_fields=[
            "status",
            "failed_at",
            "error_code",
            "error_details",
            "updated_at",
        ]
    )
