"""Idempotent Temporal dispatcher for one prepared LIVE content run.

This module starts a Workflow only.  It never executes the ContentSpecialist,
opens Catalog HTTP, or performs page I/O in the caller/Celery process.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from django.db.models import Count, DateTimeField, Exists, F, IntegerField, OuterRef, Q, Subquery
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast
from django.utils import timezone
from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from experiments.models import AutopilotCampaignStatus
from journeys.models import (
    DeliveryReadiness,
    EpistemicType,
    EvidenceObject,
    GateOutcome,
    JourneyStatus,
    ProspectJourney,
)
from portfolio.models import ProductMarketHypothesisStatus, ProductPromotionStatus
from team_runtime.models import (
    IdempotencyRecord,
    IdempotencyStatus,
    RuntimeDesiredState,
    RuntimeObservedState,
    TeamRun,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus

from .live_page_content_django_port import (
    LIVE_PAGE_CONTENT_WORK_TYPE_V1,
    prepare_live_page_content_run,
)
from .live_page_content_names import LIVE_PAGE_CONTENT_TASK_QUEUE_V1
from .live_page_content_runtime_contracts import (
    LivePageContentRunInputV1,
    LivePageContentRunResultV1,
    canonical_live_page_content_runtime_hash,
)
from .live_page_content_workflows import LivePageContentWorkflowV1

_REQUIRED_ACCOUNT_GATE_CODES = frozenset(
    {
        "ENTITY_IDENTITY",
        "DIRECT_PROCUREMENT_CHAIN",
        "APPLICATION_TECHNICAL_FIT",
        "REGION",
        "ACCOUNT_TYPE",
        "EXCLUSION",
    }
)
_DISPATCH_OPERATION_TYPE_V1 = "LIVE_PAGE_CONTENT_DISPATCH"
_DISPATCH_ATTEMPT_LEASE = timedelta(minutes=2)


@dataclass(frozen=True, slots=True)
class LivePageContentDispatchReceiptV1:
    organization_id: str
    journey_ref: str
    team_run_id: str
    workflow_id: str
    first_execution_run_id: str
    prepared_run_created: bool
    temporal_command: str = "START_OR_FOLLOW"
    agent_executed_in_dispatcher: bool = False
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


class LivePageContentDispatcherV1:
    """Start or follow the single Workflow ID frozen by PostgreSQL."""

    def __init__(
        self,
        client: Client,
        *,
        task_queue: str = LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
    ) -> None:
        if task_queue != LIVE_PAGE_CONTENT_TASK_QUEUE_V1:
            raise ValueError("LIVE page-content dispatcher requires its dedicated task queue")
        self._client = client
        self._task_queue = task_queue

    async def start_run(
        self,
        run_input: LivePageContentRunInputV1,
    ) -> WorkflowHandle[LivePageContentWorkflowV1, LivePageContentRunResultV1]:
        if not run_input.workflow_id.strip():
            raise ValueError("prepared LIVE page-content workflow ID is empty")
        try:
            return await self._client.start_workflow(
                LivePageContentWorkflowV1.run,
                run_input,
                id=run_input.workflow_id,
                task_queue=self._task_queue,
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except WorkflowAlreadyStartedError:
            # A previous delivery may have started (and even closed) the
            # Workflow before PostgreSQL recorded its first Run ID.  Follow
            # the exact stable ID; never select a new ID or issue a second
            # start under a duplicate-allowing reuse policy.
            return self.handle(run_input.workflow_id)

    async def resolve_first_execution_run_id(
        self,
        handle: WorkflowHandle[LivePageContentWorkflowV1, LivePageContentRunResultV1],
        *,
        expected_workflow_id: str,
    ) -> str:
        """Recover the first Run ID while fencing the stable Workflow ID."""

        handle_workflow_id = getattr(handle, "id", None)
        if handle_workflow_id != expected_workflow_id:
            raise RuntimeError("Temporal handle crossed the prepared page-content Workflow ID")
        direct_run_id = getattr(handle, "first_execution_run_id", None)
        if direct_run_id is not None and not isinstance(direct_run_id, str):
            raise RuntimeError("Temporal returned an invalid first execution Run ID")
        normalized_direct = (direct_run_id or "").strip()
        if normalized_direct:
            if len(normalized_direct) > 255:
                raise RuntimeError("Temporal returned an invalid first execution Run ID")
            return normalized_direct

        description = await handle.describe()
        if getattr(description, "id", None) != expected_workflow_id:
            raise RuntimeError("Temporal description crossed the prepared page-content Workflow ID")
        raw_description = getattr(description, "raw_description", None)
        workflow_info = getattr(raw_description, "workflow_execution_info", None)
        execution = getattr(workflow_info, "execution", None)
        described_workflow_id = getattr(execution, "workflow_id", None)
        if described_workflow_id != expected_workflow_id:
            raise RuntimeError("Temporal description crossed the prepared page-content Workflow ID")
        first_run_id = getattr(workflow_info, "first_run_id", None)
        if first_run_id is not None and not isinstance(first_run_id, str):
            raise RuntimeError("Temporal description returned an invalid first Run ID")
        fallback_run_id = getattr(description, "run_id", None)
        if fallback_run_id is not None and not isinstance(fallback_run_id, str):
            raise RuntimeError("Temporal description returned an invalid current Run ID")
        resolved = ((first_run_id or fallback_run_id) or "").strip()
        if not resolved or len(resolved) > 255:
            raise RuntimeError("Temporal description has no recoverable first execution Run ID")
        return resolved

    def handle(
        self,
        workflow_id: str,
    ) -> WorkflowHandle[LivePageContentWorkflowV1, LivePageContentRunResultV1]:
        if not workflow_id.strip():
            raise ValueError("workflow_id must not be empty")
        return self._client.get_workflow_handle_for(LivePageContentWorkflowV1.run, workflow_id)


def _team_run_uuid(run_input: LivePageContentRunInputV1) -> uuid.UUID:
    prefix = "team-run:"
    if not run_input.team_run_id.startswith(prefix):
        raise ValueError("prepared TeamRun reference is invalid")
    try:
        value = uuid.UUID(run_input.team_run_id.removeprefix(prefix))
    except (TypeError, ValueError) as exc:
        raise ValueError("prepared TeamRun reference is invalid") from exc
    if run_input.team_run_id != f"{prefix}{value}":
        raise ValueError("prepared TeamRun reference is not canonical")
    return value


def _expected_workflow_id(
    *,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
    journey_version: int,
) -> str:
    return f"live-page-content:{organization_id}:{journey_id}:v{journey_version}"


def _dispatch_operation_id(journey_id: uuid.UUID) -> str:
    return f"live-page-dispatch:{journey_id}"


def _dispatch_request_hash(
    *,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
    journey_version: int,
) -> str:
    return canonical_live_page_content_runtime_hash(
        {
            "schema_version": "showra.growth.live-page-content-dispatch-attempt.v1",
            "organization_id": f"organization:{organization_id}",
            "journey_ref": f"prospect-journey:{journey_id}",
            "journey_version": journey_version,
            "workflow_id": _expected_workflow_id(
                organization_id=organization_id,
                journey_id=journey_id,
                journey_version=journey_version,
            ),
        }
    )


@transaction.atomic
def _claim_dispatch_attempt(
    *,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
    journey_version: int,
    correlation_id: uuid.UUID,
) -> bool:
    """Claim one short broker-dispatch attempt with a durable retry lease."""

    now = timezone.now()
    logical_operation_id = _dispatch_operation_id(journey_id)
    idempotency_key = f"{logical_operation_id}:v{journey_version}"
    request_hash = _dispatch_request_hash(
        organization_id=organization_id,
        journey_id=journey_id,
        journey_version=journey_version,
    )
    record = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            logical_operation_id=logical_operation_id,
            action_version=journey_version,
        )
        .first()
    )
    if record is None:
        try:
            with transaction.atomic():
                IdempotencyRecord.objects.create(
                    organization_id=organization_id,
                    execution_mode=ExecutionMode.LIVE,
                    correlation_id=correlation_id,
                    simulation=False,
                    scenario_id=None,
                    logical_operation_id=logical_operation_id,
                    action_version=journey_version,
                    idempotency_key=idempotency_key,
                    operation_type=_DISPATCH_OPERATION_TYPE_V1,
                    target_entity_type="ProspectJourney",
                    target_entity_id=journey_id,
                    request_hash=request_hash,
                    status=IdempotencyStatus.IN_PROGRESS,
                    started_at=now,
                    expires_at=now + _DISPATCH_ATTEMPT_LEASE,
                )
        except IntegrityError:
            return False
        return True
    if any(
        (
            record.idempotency_key != idempotency_key,
            record.operation_type != _DISPATCH_OPERATION_TYPE_V1,
            record.target_entity_type != "ProspectJourney",
            record.target_entity_id != journey_id,
            record.request_hash != request_hash,
            record.execution_mode != ExecutionMode.LIVE,
            record.simulation,
            record.scenario_id is not None,
            record.correlation_id != correlation_id,
        )
    ):
        raise RuntimeError("LIVE page-content dispatch attempt drifted")
    if record.status == IdempotencyStatus.SUCCEEDED:
        return False
    if record.expires_at is not None and record.expires_at > now:
        return False
    record.status = IdempotencyStatus.IN_PROGRESS
    record.error_code = ""
    record.result_ref = ""
    record.started_at = now
    record.completed_at = None
    record.expires_at = now + _DISPATCH_ATTEMPT_LEASE
    record.save(
        update_fields=[
            "status",
            "error_code",
            "result_ref",
            "started_at",
            "completed_at",
            "expires_at",
            "updated_at",
        ]
    )
    return True


@transaction.atomic
def _settle_dispatch_attempt_failure(
    *,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
    journey_version: int,
) -> None:
    """Back off a failed broker publish so it cannot starve later Journeys."""

    now = timezone.now()
    IdempotencyRecord.objects.select_for_update().filter(
        organization_id=organization_id,
        logical_operation_id=_dispatch_operation_id(journey_id),
        action_version=journey_version,
        operation_type=_DISPATCH_OPERATION_TYPE_V1,
        status=IdempotencyStatus.IN_PROGRESS,
    ).update(
        status=IdempotencyStatus.FAILED,
        error_code="LIVE_PAGE_CONTENT_BROKER_DISPATCH_FAILED",
        completed_at=now,
        expires_at=now + _DISPATCH_ATTEMPT_LEASE,
        updated_at=now,
    )


@transaction.atomic
def settle_live_page_content_dispatch_failure_v1(
    *,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
) -> bool:
    """Close the current scanner claim when Celery preparation/start fails."""

    marker = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=organization_id,
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            operation_type=_DISPATCH_OPERATION_TYPE_V1,
            target_entity_type="ProspectJourney",
            target_entity_id=journey_id,
            status=IdempotencyStatus.IN_PROGRESS,
        )
        .order_by("-action_version", "-started_at")
        .first()
    )
    if marker is None:
        return False
    now = timezone.now()
    marker.status = IdempotencyStatus.FAILED
    marker.error_code = "LIVE_PAGE_CONTENT_TEMPORAL_DISPATCH_FAILED"
    marker.completed_at = now
    marker.expires_at = now + _DISPATCH_ATTEMPT_LEASE
    marker.save(
        update_fields=[
            "status",
            "error_code",
            "completed_at",
            "expires_at",
            "updated_at",
        ]
    )
    return True


def reconcile_pending_live_page_content_dispatches_v1(
    *,
    enqueue: Callable[[str, str], object],
    limit: int = 50,
) -> dict[str, int]:
    """Re-enqueue qualified Journeys until Temporal start has a durable receipt.

    The scan never prepares a run or executes an Agent.  A lost on-commit broker
    publish is therefore repaired by the next beat, while the stable Workflow
    ID and PostgreSQL preparation make duplicate Celery deliveries harmless.
    """

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("LIVE page-content dispatch reconciliation limit must be 1..100")
    usage_journey_version = Cast(
        KeyTextTransform("journey_version", KeyTransform("run_input", "usage")),
        IntegerField(),
    )
    durable_dispatch = (
        TeamRun.objects.filter(
            organization_id=OuterRef("organization_id"),
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            work_items__work_type=LIVE_PAGE_CONTENT_WORK_TYPE_V1,
            work_items__subject_type="PROSPECT_JOURNEY",
            work_items__subject_id=OuterRef("id"),
        )
        .annotate(_usage_journey_version=usage_journey_version)
        .filter(_usage_journey_version=OuterRef("version"))
        .exclude(child_workflow_run_id="")
        .values("id")
    )
    now = timezone.now()
    dispatch_attempts = IdempotencyRecord.objects.filter(
        organization_id=OuterRef("organization_id"),
        execution_mode=ExecutionMode.LIVE,
        simulation=False,
        scenario_id=None,
        operation_type=_DISPATCH_OPERATION_TYPE_V1,
        target_entity_type="ProspectJourney",
        target_entity_id=OuterRef("id"),
        action_version=OuterRef("version"),
    )
    active_dispatch_attempt = dispatch_attempts.filter(
        Q(status=IdempotencyStatus.SUCCEEDED)
        | Q(
            status__in=[
                IdempotencyStatus.IN_PROGRESS,
                IdempotencyStatus.FAILED,
                IdempotencyStatus.UNKNOWN,
            ],
            expires_at__gt=now,
        )
    )
    unsafe_or_expired_evidence = EvidenceObject.objects.filter(
        journey_id=OuterRef("id"),
    ).filter(
        Q(valid_until__lte=now)
        | ~Q(legal_basis__in=["PUBLIC_CORPORATE", "AUTHORIZED_COMMERCIAL"])
        | Q(source_type__iexact="SIMULATION_FIXTURE")
        | Q(provider_name__icontains="SIMULATION")
        | ~Q(
            epistemic_type__in=[
                EpistemicType.VERIFIED_FACT,
                EpistemicType.SUPPORTED_INFERENCE,
            ]
        )
    )
    candidates = list(
        ProspectJourney.objects.filter(
            execution_mode=ExecutionMode.LIVE,
            simulation=False,
            scenario_id=None,
            status=JourneyStatus.ELIGIBLE,
            account_gate_status=GateOutcome.PASS,
            delivery_readiness=DeliveryReadiness.NOT_READY,
            personalized_page_version__isnull=True,
            page_versions__isnull=True,
            stop_latch__isnull=True,
            campaign__status=AutopilotCampaignStatus.RUNNING,
            campaign__mandate_id=F("mandate_id"),
            campaign__mandate_version=F("mandate_version"),
            campaign__hypothesis_id=F("hypothesis_id"),
            campaign__product_snapshot_id=F("product_snapshot_id"),
            campaign__runtime_binding_id=F("runtime_binding_id"),
            campaign__activation_epoch=F("activation_epoch"),
            campaign__binding_generation=F("binding_generation"),
            runtime_binding__desired_state=RuntimeDesiredState.RUNNING,
            runtime_binding__observed_state=RuntimeObservedState.RUNNING,
            runtime_binding__activation_epoch=F("activation_epoch"),
            runtime_binding__generation=F("binding_generation"),
            runtime_binding__mandate_id=F("mandate_id"),
            runtime_binding__mandate_version=F("mandate_version"),
            runtime_binding__team__status=TeamStatus.ACTIVE,
            runtime_binding__team__active_runtime_binding_id=F("runtime_binding_id"),
            mandate__status=MandateStatus.ACTIVE,
            mandate__version=F("mandate_version"),
            mandate__effective_from__lte=now,
            hypothesis__status__in=[
                ProductMarketHypothesisStatus.SELECTED,
                ProductMarketHypothesisStatus.TESTING,
                ProductMarketHypothesisStatus.VALIDATED,
            ],
            hypothesis__stale_reason_codes=[],
            hypothesis__mandate_id=F("mandate_id"),
            hypothesis__product_snapshot_id=F("product_snapshot_id"),
            product_snapshot__publication_status="PUBLISHED",
            product_snapshot__simulation_override__isnull=True,
            product_snapshot__content_hash=F("product_snapshot__catalog_content_hash"),
            hypothesis__product_promotion_assessment__status=ProductPromotionStatus.READY,
            hypothesis__product_promotion_assessment__rule_bundle_version="STRICT_V2",
            hypothesis__product_promotion_assessment__product_snapshot_id=F("product_snapshot_id"),
            hypothesis__product_promotion_assessment__mandate_id=F("mandate_id"),
            hypothesis__product_promotion_assessment__mandate_version=F("mandate_version"),
        )
        .filter(Q(mandate__expires_at__isnull=True) | Q(mandate__expires_at__gt=now))
        .exclude(legal_entity_key="")
        .exclude(legal_entity_key__icontains="UNVERIFIED")
        .annotate(
            total_gate_count=Count("gate_results"),
            passing_gate_code_count=Count(
                "gate_results__gate_code",
                distinct=True,
                filter=Q(
                    gate_results__critical=True,
                    gate_results__outcome=GateOutcome.PASS,
                    gate_results__gate_code__in=_REQUIRED_ACCOUNT_GATE_CODES,
                ),
            ),
            has_durable_dispatch=Exists(durable_dispatch),
            has_active_dispatch_attempt=Exists(active_dispatch_attempt),
            last_dispatch_attempt_at=Subquery(
                dispatch_attempts.order_by("-updated_at").values("updated_at")[:1],
                output_field=DateTimeField(),
            ),
            has_unsafe_or_expired_evidence=Exists(unsafe_or_expired_evidence),
        )
        .filter(
            total_gate_count=len(_REQUIRED_ACCOUNT_GATE_CODES),
            passing_gate_code_count=len(_REQUIRED_ACCOUNT_GATE_CODES),
            has_durable_dispatch=False,
            has_active_dispatch_attempt=False,
            has_unsafe_or_expired_evidence=False,
        )
        # Never let an expired poison candidate monopolize the bounded head of
        # the queue.  Never-attempted Journeys come first; retries then rotate
        # by their durable dispatch-attempt timestamp across tenants.
        .order_by(
            F("last_dispatch_attempt_at").asc(nulls_first=True),
            "created_at",
            "id",
        )
        .values("id", "organization_id", "correlation_id", "version")[:limit]
    )
    workflow_ids = {
        _expected_workflow_id(
            organization_id=row["organization_id"],
            journey_id=row["id"],
            journey_version=row["version"],
        )
        for row in candidates
    }
    durable_runs = {
        workflow_id: first_execution_run_id
        for workflow_id, first_execution_run_id in TeamRun.objects.filter(
            child_workflow_id__in=workflow_ids,
        ).values_list("child_workflow_id", "child_workflow_run_id")
    }
    enqueued = 0
    already_dispatched = 0
    missing_team_runs = 0
    prepared_without_receipt = 0
    enqueue_failures = 0
    for row in candidates:
        workflow_id = _expected_workflow_id(
            organization_id=row["organization_id"],
            journey_id=row["id"],
            journey_version=row["version"],
        )
        # The database anti-join above removes durable starts before the
        # bounded slice.  Keep this defensive branch for a start receipt that
        # races the candidate read, without allowing long-running Workflows to
        # starve a later lost dispatch.
        if durable_runs.get(workflow_id):
            already_dispatched += 1
            continue
        if workflow_id in durable_runs:
            prepared_without_receipt += 1
        else:
            missing_team_runs += 1
        if not _claim_dispatch_attempt(
            organization_id=row["organization_id"],
            journey_id=row["id"],
            journey_version=row["version"],
            correlation_id=row["correlation_id"],
        ):
            already_dispatched += 1
            continue
        try:
            enqueue(str(row["organization_id"]), str(row["id"]))
        except Exception:
            enqueue_failures += 1
            _settle_dispatch_attempt_failure(
                organization_id=row["organization_id"],
                journey_id=row["id"],
                journey_version=row["version"],
            )
            continue
        enqueued += 1
    return {
        "examined_journey_count": len(candidates),
        "enqueued_dispatch_count": enqueued,
        "already_dispatched_count": already_dispatched,
        "missing_team_run_count": missing_team_runs,
        "prepared_without_receipt_count": prepared_without_receipt,
        "enqueue_failure_count": enqueue_failures,
        "agent_execution_count": 0,
        "provider_call_count": 0,
        "provider_send_count": 0,
        "customer_side_effect_count": 0,
    }


@transaction.atomic
def _record_first_execution_run_id(
    run_input: LivePageContentRunInputV1,
    first_execution_run_id: str,
) -> None:
    normalized_run_id = first_execution_run_id.strip()
    if not normalized_run_id or len(normalized_run_id) > 255:
        raise ValueError("Temporal first execution run ID is invalid")
    try:
        team_run = TeamRun.objects.select_for_update().get(id=_team_run_uuid(run_input))
    except TeamRun.DoesNotExist as exc:
        raise ValueError("prepared TeamRun is unavailable") from exc
    if team_run.child_workflow_id != run_input.workflow_id or team_run.usage.get(
        "run_input"
    ) != run_input.model_dump(mode="json"):
        raise ValueError("prepared TeamRun drifted before Temporal dispatch")
    if team_run.child_workflow_run_id and team_run.child_workflow_run_id != normalized_run_id:
        raise ValueError("Temporal execution run ID conflicts with the durable TeamRun")
    if not team_run.child_workflow_run_id:
        team_run.child_workflow_run_id = normalized_run_id
        team_run.save(update_fields=["child_workflow_run_id", "updated_at"])
    journey_id = uuid.UUID(run_input.journey_ref.removeprefix("prospect-journey:"))
    request_hash = _dispatch_request_hash(
        organization_id=team_run.organization_id,
        journey_id=journey_id,
        journey_version=run_input.journey_version,
    )
    logical_operation_id = _dispatch_operation_id(journey_id)
    idempotency_key = f"{logical_operation_id}:v{run_input.journey_version}"
    marker = (
        IdempotencyRecord.objects.select_for_update()
        .filter(
            organization_id=team_run.organization_id,
            logical_operation_id=logical_operation_id,
            action_version=run_input.journey_version,
        )
        .first()
    )
    now = timezone.now()
    if marker is None:
        IdempotencyRecord.objects.create(
            organization_id=team_run.organization_id,
            execution_mode=ExecutionMode.LIVE,
            correlation_id=team_run.correlation_id,
            simulation=False,
            scenario_id=None,
            logical_operation_id=logical_operation_id,
            action_version=run_input.journey_version,
            idempotency_key=idempotency_key,
            operation_type=_DISPATCH_OPERATION_TYPE_V1,
            target_entity_type="ProspectJourney",
            target_entity_id=journey_id,
            request_hash=request_hash,
            status=IdempotencyStatus.SUCCEEDED,
            result_ref=f"temporal-workflow:{run_input.workflow_id}",
            started_at=now,
            completed_at=now,
            expires_at=now + _DISPATCH_ATTEMPT_LEASE,
        )
    else:
        if any(
            (
                marker.idempotency_key != idempotency_key,
                marker.operation_type != _DISPATCH_OPERATION_TYPE_V1,
                marker.target_entity_type != "ProspectJourney",
                marker.target_entity_id != journey_id,
                marker.request_hash != request_hash,
                marker.execution_mode != ExecutionMode.LIVE,
                marker.simulation,
                marker.scenario_id is not None,
                marker.correlation_id != team_run.correlation_id,
            )
        ):
            raise ValueError("page-content dispatch marker drifted")
        expected_result_ref = f"temporal-workflow:{run_input.workflow_id}"
        if marker.status == IdempotencyStatus.SUCCEEDED and (
            marker.result_ref != expected_result_ref
        ):
            raise ValueError("page-content dispatch marker conflicts with Temporal receipt")
        marker.status = IdempotencyStatus.SUCCEEDED
        marker.result_ref = expected_result_ref
        marker.error_code = ""
        marker.completed_at = now
        marker.expires_at = now + _DISPATCH_ATTEMPT_LEASE
        marker.save(
            update_fields=[
                "status",
                "result_ref",
                "error_code",
                "completed_at",
                "expires_at",
                "updated_at",
            ]
        )


async def prepare_and_dispatch_live_page_content_v1(
    *,
    client: Client,
    organization_id: uuid.UUID,
    journey_id: uuid.UUID,
) -> LivePageContentDispatchReceiptV1:
    """Prepare PostgreSQL truth, then submit one idempotent Temporal start."""

    preparation = await sync_to_async(
        prepare_live_page_content_run,
        thread_sensitive=True,
    )(organization_id, journey_id)
    dispatcher = LivePageContentDispatcherV1(client)
    handle = await dispatcher.start_run(preparation.run_input)
    first_execution_run_id = await dispatcher.resolve_first_execution_run_id(
        handle,
        expected_workflow_id=preparation.run_input.workflow_id,
    )
    await sync_to_async(
        _record_first_execution_run_id,
        thread_sensitive=True,
    )(preparation.run_input, first_execution_run_id)
    return LivePageContentDispatchReceiptV1(
        organization_id=preparation.run_input.organization_id,
        journey_ref=preparation.run_input.journey_ref,
        team_run_id=preparation.run_input.team_run_id,
        workflow_id=preparation.run_input.workflow_id,
        first_execution_run_id=first_execution_run_id,
        prepared_run_created=preparation.created,
    )


__all__ = [
    "LivePageContentDispatchReceiptV1",
    "LivePageContentDispatcherV1",
    "prepare_and_dispatch_live_page_content_v1",
    "reconcile_pending_live_page_content_dispatches_v1",
    "settle_live_page_content_dispatch_failure_v1",
]
