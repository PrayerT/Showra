from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from asgiref.sync import async_to_sync
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from growth_runtime.live_page_content_dispatcher import (
    LivePageContentDispatcherV1,
    prepare_and_dispatch_live_page_content_v1,
)
from growth_runtime.live_page_content_django_port import prepare_live_page_content_run
from growth_runtime.live_page_content_names import LIVE_PAGE_CONTENT_TASK_QUEUE_V1
from growth_runtime.live_page_content_runtime_contracts import LivePageContentRunInputV1
from growth_runtime.live_page_content_workflows import LivePageContentWorkflowV1
from team_runtime.models import TeamRun
from tests.test_live_page_only_materialization import _real_eligible_subject


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[object, object, dict[str, object]]] = []
        self.handle = SimpleNamespace(first_execution_run_id=str(uuid4()))

    async def start_workflow(self, workflow, value, **kwargs):
        self.calls.append((workflow, value, kwargs))
        self.handle.id = kwargs["id"]
        return self.handle


class _DescribedHandle:
    def __init__(
        self,
        *,
        workflow_id: str,
        first_run_id: str,
        description_workflow_id: str | None = None,
        description_run_id: str | None = None,
    ) -> None:
        self.id = workflow_id
        self.first_execution_run_id = None
        self.describe_calls = 0
        raw_workflow_id = description_workflow_id or workflow_id
        described_run_id = description_run_id if description_run_id is not None else first_run_id
        self._description = SimpleNamespace(
            id=raw_workflow_id,
            run_id=described_run_id,
            raw_description=SimpleNamespace(
                workflow_execution_info=SimpleNamespace(
                    first_run_id=first_run_id,
                    execution=SimpleNamespace(
                        workflow_id=raw_workflow_id,
                        run_id=described_run_id,
                    ),
                )
            ),
        )

    async def describe(self):
        self.describe_calls += 1
        return self._description


class _ClosedExistingClient:
    def __init__(self, handle: _DescribedHandle) -> None:
        self.handle = handle
        self.start_calls: list[tuple[object, object, dict[str, object]]] = []
        self.handle_calls: list[tuple[object, str]] = []

    async def start_workflow(self, workflow, value, **kwargs):
        self.start_calls.append((workflow, value, kwargs))
        raise WorkflowAlreadyStartedError(
            kwargs["id"],
            "showra.growth.live-page-content-workflow.v1",
            run_id=self.handle._description.run_id,
        )

    def get_workflow_handle_for(self, workflow, workflow_id: str):
        self.handle_calls.append((workflow, workflow_id))
        return self.handle


def _run_input() -> LivePageContentRunInputV1:
    organization_id = uuid4()
    team_id = uuid4()
    binding_id = uuid4()
    run_id = uuid4()
    work_item_id = uuid4()
    journey_id = uuid4()
    product_id = uuid4()
    assessment_id = uuid4()
    return LivePageContentRunInputV1(
        organization_id=f"organization:{organization_id}",
        team_id=f"company-growth-team:{team_id}",
        runtime_binding_id=f"runtime-binding:{binding_id}",
        team_run_id=f"team-run:{run_id}",
        work_item_ref=f"team-work-item:{work_item_id}",
        workflow_id=f"live-page-content:{organization_id}:{journey_id}:v1",
        activation_epoch=1,
        binding_generation=1,
        mandate_ref=f"growth-mandate:{uuid4()}:v1",
        mandate_version=1,
        mandate_content_hash="a" * 64,
        journey_ref=f"prospect-journey:{journey_id}",
        journey_version=1,
        journey_content_hash="b" * 64,
        qualification_snapshot_ref=f"journey-qualification:{journey_id}:v1",
        qualification_snapshot_hash="c" * 64,
        catalog_product_ref=f"catalog-product:{uuid4()}",
        product_snapshot_ref=f"product-snapshot:{product_id}",
        product_snapshot_hash="d" * 64,
        promotion_assessment_ref=f"product-promotion-assessment:{assessment_id}",
        promotion_assessment_hash="e" * 64,
    )


@pytest.mark.asyncio
async def test_dispatcher_starts_only_the_frozen_workflow_on_the_dedicated_queue() -> None:
    client = _FakeClient()
    run_input = _run_input()

    handle = await LivePageContentDispatcherV1(client).start_run(run_input)  # type: ignore[arg-type]

    assert handle is client.handle
    assert client.calls == [
        (
            LivePageContentWorkflowV1.run,
            run_input,
            {
                "id": run_input.workflow_id,
                "task_queue": LIVE_PAGE_CONTENT_TASK_QUEUE_V1,
                "task_timeout": timedelta(seconds=10),
                "id_reuse_policy": WorkflowIDReusePolicy.REJECT_DUPLICATE,
                "id_conflict_policy": WorkflowIDConflictPolicy.USE_EXISTING,
            },
        )
    ]


def test_dispatcher_rejects_every_shared_or_send_queue() -> None:
    with pytest.raises(ValueError, match="dedicated task queue"):
        LivePageContentDispatcherV1(  # type: ignore[arg-type]
            _FakeClient(),
            task_queue="showra-growth-live-send-v1",
        )


@pytest.mark.django_db
def test_prepare_and_dispatch_records_temporal_run_id_without_running_agent() -> None:
    subject = _real_eligible_subject("content-dispatch")
    client = _FakeClient()

    receipt = async_to_sync(prepare_and_dispatch_live_page_content_v1)(
        client=client,  # type: ignore[arg-type]
        organization_id=subject["organization"].id,
        journey_id=subject["journey"].id,
    )

    team_run = TeamRun.objects.get(id=receipt.team_run_id.removeprefix("team-run:"))
    assert receipt.prepared_run_created is True
    assert receipt.agent_executed_in_dispatcher is False
    assert receipt.provider_call_count == 0
    assert receipt.provider_send_count == 0
    assert team_run.child_workflow_run_id == client.handle.first_execution_run_id
    assert len(client.calls) == 1


@pytest.mark.django_db
def test_prepare_and_dispatch_is_idempotent_for_the_same_journey_version() -> None:
    subject = _real_eligible_subject("content-dispatch-replay")
    client = _FakeClient()

    first = async_to_sync(prepare_and_dispatch_live_page_content_v1)(
        client=client,  # type: ignore[arg-type]
        organization_id=subject["organization"].id,
        journey_id=subject["journey"].id,
    )
    second = async_to_sync(prepare_and_dispatch_live_page_content_v1)(
        client=client,  # type: ignore[arg-type]
        organization_id=subject["organization"].id,
        journey_id=subject["journey"].id,
    )

    assert first.team_run_id == second.team_run_id
    assert first.workflow_id == second.workflow_id
    assert first.prepared_run_created is True
    assert second.prepared_run_created is False
    assert TeamRun.objects.filter(child_workflow_id=first.workflow_id).count() == 1


@pytest.mark.django_db
def test_closed_existing_workflow_recovers_receipt_without_second_start() -> None:
    subject = _real_eligible_subject("content-dispatch-closed-recovery")
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    expected_workflow_id = preparation.run_input.workflow_id
    prepared_team_run = TeamRun.objects.get(
        id=preparation.run_input.team_run_id.removeprefix("team-run:")
    )
    assert prepared_team_run.child_workflow_run_id == ""
    first_run_id = str(uuid4())
    handle = _DescribedHandle(
        workflow_id=expected_workflow_id,
        first_run_id=first_run_id,
    )
    client = _ClosedExistingClient(handle)

    receipt = async_to_sync(prepare_and_dispatch_live_page_content_v1)(
        client=client,  # type: ignore[arg-type]
        organization_id=subject["organization"].id,
        journey_id=subject["journey"].id,
    )

    team_run = TeamRun.objects.get(id=receipt.team_run_id.removeprefix("team-run:"))
    assert receipt.workflow_id == expected_workflow_id
    assert receipt.first_execution_run_id == first_run_id
    assert receipt.prepared_run_created is False
    assert team_run.child_workflow_run_id == first_run_id
    assert len(client.start_calls) == 1
    assert client.handle_calls == [(LivePageContentWorkflowV1.run, expected_workflow_id)]
    assert handle.describe_calls == 1


@pytest.mark.django_db
def test_use_existing_response_without_run_id_is_described_and_receipted() -> None:
    subject = _real_eligible_subject("content-dispatch-use-existing")
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    expected_workflow_id = preparation.run_input.workflow_id
    first_run_id = str(uuid4())
    client = _FakeClient()
    client.handle = _DescribedHandle(
        workflow_id=expected_workflow_id,
        first_run_id=first_run_id,
    )

    receipt = async_to_sync(prepare_and_dispatch_live_page_content_v1)(
        client=client,  # type: ignore[arg-type]
        organization_id=subject["organization"].id,
        journey_id=subject["journey"].id,
    )

    team_run = TeamRun.objects.get(id=receipt.team_run_id.removeprefix("team-run:"))
    assert receipt.first_execution_run_id == first_run_id
    assert receipt.prepared_run_created is False
    assert team_run.child_workflow_run_id == first_run_id
    assert len(client.calls) == 1
    assert client.handle.describe_calls == 1


@pytest.mark.django_db
def test_recovered_run_id_cannot_overwrite_a_different_durable_receipt() -> None:
    subject = _real_eligible_subject("content-dispatch-receipt-drift")
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    expected_workflow_id = preparation.run_input.workflow_id
    prepared_team_run = TeamRun.objects.get(
        id=preparation.run_input.team_run_id.removeprefix("team-run:")
    )
    durable_run_id = str(uuid4())
    prepared_team_run.child_workflow_run_id = durable_run_id
    prepared_team_run.save(update_fields=["child_workflow_run_id", "updated_at"])
    recovered_run_id = str(uuid4())
    client = _ClosedExistingClient(
        _DescribedHandle(
            workflow_id=expected_workflow_id,
            first_run_id=recovered_run_id,
        )
    )

    with pytest.raises(ValueError, match="conflicts with the durable TeamRun"):
        async_to_sync(prepare_and_dispatch_live_page_content_v1)(
            client=client,  # type: ignore[arg-type]
            organization_id=subject["organization"].id,
            journey_id=subject["journey"].id,
        )

    prepared_team_run.refresh_from_db()
    assert prepared_team_run.child_workflow_run_id == durable_run_id
    assert len(client.start_calls) == 1


@pytest.mark.asyncio
async def test_recovered_description_workflow_id_drift_fails_closed() -> None:
    run_input = _run_input()
    handle = _DescribedHandle(
        workflow_id=run_input.workflow_id,
        first_run_id=str(uuid4()),
        description_workflow_id="live-page-content:drifted",
    )
    dispatcher = LivePageContentDispatcherV1(_FakeClient())  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="description crossed"):
        await dispatcher.resolve_first_execution_run_id(
            handle,  # type: ignore[arg-type]
            expected_workflow_id=run_input.workflow_id,
        )


@pytest.mark.asyncio
async def test_recovered_description_without_any_run_id_fails_closed() -> None:
    run_input = _run_input()
    handle = _DescribedHandle(
        workflow_id=run_input.workflow_id,
        first_run_id="",
        description_run_id="",
    )
    dispatcher = LivePageContentDispatcherV1(_FakeClient())  # type: ignore[arg-type]

    with pytest.raises(RuntimeError, match="no recoverable first execution Run ID"):
        await dispatcher.resolve_first_execution_run_id(
            handle,  # type: ignore[arg-type]
            expected_workflow_id=run_input.workflow_id,
        )
