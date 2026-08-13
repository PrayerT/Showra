"""Temporal-only dispatcher for a prepared controlled PageCase content run."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta

from asgiref.sync import sync_to_async
from django.db import transaction
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from journeys.controlled_private_page_content_services import (
    prepare_controlled_private_page_content_run,
)
from team_runtime.models import TeamRun

from .controlled_private_page_content_names import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_TASK_QUEUE_V1,
)
from .controlled_private_page_content_workflows import (
    ControlledPrivatePageContentWorkflowV1,
)


@dataclass(frozen=True, slots=True)
class ControlledPrivatePageContentDispatchReceiptV1:
    organization_id: str
    page_case_ref: str
    team_run_id: str
    workflow_id: str
    first_execution_run_id: str
    prepared_run_created: bool
    temporal_dispatch_call_count: int
    agent_executed_in_dispatcher: bool = False
    provider_call_count: int = 0
    provider_send_count: int = 0
    customer_side_effect_count: int = 0


async def prepare_and_dispatch_controlled_private_page_content_v1(
    *,
    client: Client,
    organization_id: uuid.UUID,
    case_id: uuid.UUID,
) -> ControlledPrivatePageContentDispatchReceiptV1:
    preparation = await sync_to_async(
        prepare_controlled_private_page_content_run,
        thread_sensitive=True,
    )(organization_id=organization_id, case_id=case_id)
    run = preparation.run_input
    # Rebuild the complete exact graph after preparation and immediately before
    # any Temporal command.  This closes the preflight->task gap and also lets a
    # duplicate task return without issuing a Workflow command or handle lookup.
    from .controlled_private_page_content_dispatch_operation import (
        CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY,
        preflight_controlled_private_page_content_dispatch_v1,
    )

    exact = await sync_to_async(
        preflight_controlled_private_page_content_dispatch_v1,
        thread_sensitive=True,
    )(organization_id=organization_id, case_id=case_id)
    if any(
        (
            exact.page_case_ref != run.page_case_ref,
            exact.team_run_ref != run.team_run_id,
            exact.work_item_ref != run.work_item_ref,
            exact.workflow_id != run.workflow_id,
            exact.model_manifest_hash != run.model_manifest_hash,
        )
    ):
        raise RuntimeError("prepared PageCase dispatch graph drifted before Temporal")
    if exact.state == CONTROLLED_PRIVATE_PAGE_CONTENT_DISPATCH_ALREADY:
        return ControlledPrivatePageContentDispatchReceiptV1(
            organization_id=run.organization_id,
            page_case_ref=run.page_case_ref,
            team_run_id=run.team_run_id,
            workflow_id=run.workflow_id,
            first_execution_run_id=exact.first_execution_run_id,
            prepared_run_created=preparation.created,
            temporal_dispatch_call_count=0,
        )
    try:
        handle = await client.start_workflow(
            ControlledPrivatePageContentWorkflowV1.run,
            run,
            id=run.workflow_id,
            task_queue=CONTROLLED_PRIVATE_PAGE_CONTENT_TASK_QUEUE_V1,
            task_timeout=timedelta(seconds=10),
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
        )
    except WorkflowAlreadyStartedError:
        handle = client.get_workflow_handle_for(
            ControlledPrivatePageContentWorkflowV1.run,
            run.workflow_id,
        )
    first_run_id = (getattr(handle, "first_execution_run_id", None) or "").strip()
    if not first_run_id:
        description = await handle.describe()
        raw = getattr(description, "raw_description", None)
        info = getattr(raw, "workflow_execution_info", None)
        first_run_id = (
            getattr(info, "first_run_id", None) or getattr(description, "run_id", None) or ""
        ).strip()
    if not first_run_id or len(first_run_id) > 255:
        raise RuntimeError("Temporal returned no canonical first execution Run ID")
    await sync_to_async(_record_first_run_id, thread_sensitive=True)(
        run.team_run_id,
        run.workflow_id,
        first_run_id,
    )
    return ControlledPrivatePageContentDispatchReceiptV1(
        organization_id=run.organization_id,
        page_case_ref=run.page_case_ref,
        team_run_id=run.team_run_id,
        workflow_id=run.workflow_id,
        first_execution_run_id=first_run_id,
        prepared_run_created=preparation.created,
        temporal_dispatch_call_count=1,
    )


@transaction.atomic
def _record_first_run_id(team_run_ref: str, workflow_id: str, first_run_id: str) -> None:
    try:
        run_id = uuid.UUID(team_run_ref.removeprefix("team-run:"))
    except (AttributeError, ValueError) as exc:
        raise ValueError("prepared TeamRun ref is invalid") from exc
    team_run = TeamRun.objects.select_for_update().get(
        id=run_id,
        child_workflow_id=workflow_id,
    )
    if team_run.child_workflow_run_id and team_run.child_workflow_run_id != first_run_id:
        raise RuntimeError("prepared TeamRun is bound to another Temporal Run")
    team_run.child_workflow_run_id = first_run_id
    team_run.save(update_fields=["child_workflow_run_id", "updated_at"])


__all__ = [
    "ControlledPrivatePageContentDispatchReceiptV1",
    "prepare_and_dispatch_controlled_private_page_content_v1",
]
