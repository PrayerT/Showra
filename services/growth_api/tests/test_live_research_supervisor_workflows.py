from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from temporalio.client import WorkflowContinuedAsNewError
from temporalio.common import WorkerDeploymentVersion
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker, WorkerDeploymentConfig

from growth_runtime.live_research_discovery_round_contracts import (
    LiveResearchDiscoveryRoundResultV2,
    LiveResearchDiscoveryRoundRunInputV2,
)
from growth_runtime.live_research_official_document_authority import (
    build_live_research_official_cycle_scope_v1,
    resolve_live_research_official_authorities_v1,
)
from growth_runtime.live_research_product_truth_activities import (
    LiveResearchProductTruthActivitiesV1,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthRunInputV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
    LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
    live_research_product_truth_child_workflow_id_v1,
)
from growth_runtime.live_research_product_truth_workflows import (
    LiveResearchProductTruthWorkflowV1,
)
from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorControlCommandV1,
    LiveResearchSupervisorInputV1,
    LiveResearchSupervisorSnapshotV1,
    LiveResearchSupervisorStatusV1,
    LiveResearchSupervisorWakeCommandV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
    live_research_supervisor_workflow_id_v1,
    live_research_team_child_workflow_id_v2,
)
from growth_runtime.live_research_supervisor_workflows import (
    LiveResearchSupervisorWorkflowV1,
)
from growth_runtime.live_research_team_activities import (
    InMemoryLiveResearchTeamRuntimePortV1,
    LiveResearchTeamRuntimeActivitiesV1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
    LiveResearchTeamTerminalStatusV2,
)
from growth_runtime.live_research_team_names import (
    LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    LIVE_RESEARCH_TEAM_WORKFLOW_V2,
)
from growth_runtime.live_research_team_runtime import (
    live_research_team_pydantic_ai_plugin_v1,
)
from growth_runtime.live_research_team_workflows import LiveResearchTeamRunWorkflowV2

pytestmark = pytest.mark.asyncio


def _team_run(
    team_run_id: str,
    *,
    cycle_enabled: bool = False,
) -> LiveResearchTeamRunInputV1:
    document_authority = None
    cycle_authority = None
    if cycle_enabled:
        document_authority, cycle_authority = resolve_live_research_official_authorities_v1(
            build_live_research_official_cycle_scope_v1()
        )
        assert cycle_authority is not None
    return LiveResearchTeamRunInputV1(
        organization_id="organization:live-research-supervisor-tests",
        team_id="company-growth-team:live-research-supervisor-tests",
        runtime_binding_id="runtime-binding:live-research-supervisor-tests",
        team_run_id=team_run_id,
        activation_epoch=2,
        binding_generation=4,
        mandate_ref="growth-mandate:live-research-supervisor-tests",
        mandate_version=6,
        mandate_content_hash="a" * 64,
        official_public_document_fetch_authority=document_authority,
        official_public_document_fetch_authority_hash=(
            document_authority.content_hash if document_authority is not None else None
        ),
        official_research_cycle_authority=cycle_authority,
        official_research_cycle_authority_hash=(
            cycle_authority.content_hash if cycle_authority is not None else None
        ),
        subject_ref="portfolio-snapshot:live-research-supervisor-tests",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{team_run_id}:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _supervisor_input(
    *,
    continue_as_new_every: int = 20,
    cycle_enabled: bool = False,
) -> LiveResearchSupervisorInputV1:
    initial = _team_run(
        "team-run:live-research-supervisor:initial",
        cycle_enabled=cycle_enabled,
    )
    workflow_id = live_research_supervisor_workflow_id_v1(
        team_id=initial.team_id,
        activation_epoch=initial.activation_epoch,
    )
    return LiveResearchSupervisorInputV1(
        organization_id=initial.organization_id,
        team_id=initial.team_id,
        runtime_binding_id=initial.runtime_binding_id,
        supervisor_workflow_id=workflow_id,
        activation_epoch=initial.activation_epoch,
        binding_generation=initial.binding_generation,
        mandate_ref=initial.mandate_ref,
        mandate_version=initial.mandate_version,
        mandate_content_hash=initial.mandate_content_hash,
        official_research_cycle_authority=initial.official_research_cycle_authority,
        official_research_cycle_authority_hash=(initial.official_research_cycle_authority_hash),
        initial_run_input=initial,
        continue_as_new_every=continue_as_new_every,
    )


def _control(
    run_input: LiveResearchSupervisorInputV1,
    *,
    command: str,
    revision: int,
) -> LiveResearchSupervisorControlCommandV1:
    return LiveResearchSupervisorControlCommandV1(
        command_id=f"runtime-command:{command}:{revision}",
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        supervisor_workflow_id=run_input.supervisor_workflow_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        domain_revision=revision,
    )


def _wake(
    supervisor: LiveResearchSupervisorInputV1,
    *,
    team_run_id: str,
    revision: int,
) -> LiveResearchSupervisorWakeCommandV1:
    return LiveResearchSupervisorWakeCommandV1(
        **_control(
            supervisor,
            command="wake",
            revision=revision,
        ).model_dump(exclude={"schema_version"}),
        wake_ref=f"team-event:wake:{revision}",
        run_input=_team_run(team_run_id),
    )


def _deployment(name: str, build_id: str) -> WorkerDeploymentConfig:
    return WorkerDeploymentConfig(
        version=WorkerDeploymentVersion(
            deployment_name=name,
            build_id=build_id,
        ),
        use_worker_versioning=True,
    )


def _supervisor_worker(client: Any) -> Worker:
    return Worker(
        client,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        workflows=[LiveResearchSupervisorWorkflowV1],
        max_cached_workflows=0,
        deployment_config=_deployment(
            "showra-growth-live-research-supervisor-tests",
            "live-research-supervisor-tests-v1",
        ),
    )


def _team_worker(
    client: Any,
    port: InMemoryLiveResearchTeamRuntimePortV1,
) -> Worker:
    activities = LiveResearchTeamRuntimeActivitiesV1(port)
    return Worker(
        client,
        task_queue=LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        workflows=[LiveResearchTeamRunWorkflowV2],
        activities=list(activities.registered_activities_v2),
        max_cached_workflows=0,
        deployment_config=_deployment(
            "showra-growth-live-research-supervisor-child-tests",
            "live-research-supervisor-child-tests-v2",
        ),
    )


def _product_truth_receipt(
    run_input: LiveResearchProductTruthRunInputV1,
) -> LiveResearchProductTruthReceiptV1:
    suffix = run_input.requesting_team_run_ref.replace(":", "-")
    return LiveResearchProductTruthReceiptV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        requesting_team_run_ref=run_input.requesting_team_run_ref,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        official_public_document_fetch_authority=(
            run_input.official_public_document_fetch_authority
        ),
        official_public_document_fetch_authority_hash=(
            run_input.official_public_document_fetch_authority_hash
        ),
        official_research_cycle_authority=run_input.official_research_cycle_authority,
        official_research_cycle_authority_hash=(run_input.official_research_cycle_authority_hash),
        effective_operator_ref="user:mandate-activator",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref=f"team-run:materialization-{suffix}",
        portfolio_snapshot_ref=f"portfolio-snapshot:{suffix}",
        portfolio_snapshot_hash="sha256:" + ("c" * 64),
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=f"product-promotion-assessment:{suffix}",
                content_hash="sha256:" + ("d" * 64),
                status="READY",
            ),
        ),
        status_counts=LiveResearchProductTruthStatusCountsV1(
            ready=1,
            not_ready=0,
            review_required=0,
        ),
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=0,
            review_required=0,
        ),
        ready_product_count=1,
        catalog_product_count=1,
        catalog_calls=LiveResearchCatalogCallCountsV1(
            fetch_portfolio_page=0,
            fetch_product_snapshot=0,
            fetch_product_evidence=0,
            fetch_product_event_page=0,
            total=0,
        ),
        portfolio_admitted=True,
        reason_codes=("LIVE_PRODUCT_TRUTH_READY",),
    )


class _ProductTruthPort:
    def __init__(self) -> None:
        self.calls: list[LiveResearchProductTruthRunInputV1] = []

    async def materialize(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        self.calls.append(run_input)
        return _product_truth_receipt(run_input)


class _PermanentlyFailingAgentInputPort(InMemoryLiveResearchTeamRuntimePortV1):
    async def load_agent_input(self, request: Any) -> Any:
        raise ApplicationError(
            "focused permanent Team child activity failure",
            type="FocusedPermanentTeamChildFailure",
            non_retryable=True,
        )


def _product_truth_worker(client: Any, port: _ProductTruthPort) -> Worker:
    activities = LiveResearchProductTruthActivitiesV1(port)
    return Worker(
        client,
        task_queue=LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
        workflows=[LiveResearchProductTruthWorkflowV1],
        activities=list(activities.registered_activities),
        max_cached_workflows=0,
        deployment_config=_deployment(
            "showra-growth-live-research-product-truth-tests",
            "live-research-product-truth-tests-v1",
        ),
    )


async def _wait_for_snapshot(
    handle: Any,
    predicate: Callable[[LiveResearchSupervisorSnapshotV1], bool],
    *,
    description: str,
) -> LiveResearchSupervisorSnapshotV1:
    async def wait() -> LiveResearchSupervisorSnapshotV1:
        while True:
            snapshot = await handle.query(LiveResearchSupervisorWorkflowV1.snapshot)
            if predicate(snapshot):
                return snapshot
            await asyncio.sleep(0.01)

    try:
        return await asyncio.wait_for(wait(), timeout=10)
    except TimeoutError as exc:
        raise AssertionError(description) from exc


def _child_start_events(history: Any) -> list[Any]:
    return [
        event.start_child_workflow_execution_initiated_event_attributes
        for event in history.events
        if event.HasField("start_child_workflow_execution_initiated_event_attributes")
    ]


async def test_supervisor_runs_initial_then_pause_wake_resume_stop_and_replays() -> None:
    supervisor = _supervisor_input()
    port = InMemoryLiveResearchTeamRuntimePortV1(admitted=False)
    product_truth_port = _ProductTruthPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[live_research_team_pydantic_ai_plugin_v1()]
        ) as environment,
        _supervisor_worker(environment.client),
        _product_truth_worker(environment.client, product_truth_port),
        _team_worker(environment.client, port),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchSupervisorWorkflowV1.run,
            supervisor,
            id=supervisor.supervisor_workflow_id,
            task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        )
        initial = await _wait_for_snapshot(
            handle,
            lambda value: (
                value.completed_team_runs == 1
                and value.status == LiveResearchSupervisorStatusV1.WAITING
            ),
            description="initial bounded TeamRun completion",
        )
        assert initial.active_child_workflow_id is None
        assert initial.causal_ordering_enabled is True

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.pause,
            _control(supervisor, command="pause", revision=1),
        )
        paused = await _wait_for_snapshot(
            handle,
            lambda value: value.status == LiveResearchSupervisorStatusV1.PAUSED,
            description="paused Supervisor",
        )
        assert paused.pause_requested is True

        next_team_run_id = "team-run:live-research-supervisor:next"
        await handle.signal(
            LiveResearchSupervisorWorkflowV1.wake,
            _wake(supervisor, team_run_id=next_team_run_id, revision=2),
        )
        queued = await _wait_for_snapshot(
            handle,
            lambda value: value.pending_wake_count == 1,
            description="queued next TeamRun while paused",
        )
        assert queued.completed_team_runs == 1

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.resume,
            _control(supervisor, command="resume", revision=3),
        )
        completed = await _wait_for_snapshot(
            handle,
            lambda value: (
                value.completed_team_runs == 2
                and value.status == LiveResearchSupervisorStatusV1.WAITING
            ),
            description="woken bounded TeamRun completion",
        )
        assert completed.last_team_run_id == next_team_run_id
        assert completed.pending_wake_count == 0

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.stop,
            _control(supervisor, command="stop", revision=4),
        )
        result = await handle.result()
        parent_history = await handle.fetch_history()
        child_histories = []
        for team_run_id in (
            supervisor.initial_run_input.team_run_id,
            next_team_run_id,
        ):
            child_id = live_research_team_child_workflow_id_v2(
                team_id=supervisor.team_id,
                activation_epoch=supervisor.activation_epoch,
                team_run_id=team_run_id,
            )
            child_histories.append(
                await environment.client.get_workflow_handle(child_id).fetch_history()
            )
            product_truth_child_id = live_research_product_truth_child_workflow_id_v1(
                team_id=supervisor.team_id,
                activation_epoch=supervisor.activation_epoch,
                requesting_team_run_ref=team_run_id,
            )
            child_histories.append(
                await environment.client.get_workflow_handle(product_truth_child_id).fetch_history()
            )

    assert result.final_status == LiveResearchSupervisorStatusV1.STOPPED
    assert result.completed_team_runs == 2
    assert result.failed_team_runs == 0
    assert result.supervisor_provider_call_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert result.external_side_effect_count == 0
    assert port.network_call_count == 0
    assert port.provider_send_count == 0
    assert port.customer_side_effect_count == 0
    assert port.external_side_effect_count == 0

    starts = _child_start_events(parent_history)
    assert len(starts) == 4
    assert [event.workflow_type.name for event in starts] == [
        LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
        LIVE_RESEARCH_TEAM_WORKFLOW_V2,
        LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
        LIVE_RESEARCH_TEAM_WORKFLOW_V2,
    ]
    assert [event.task_queue.name for event in starts] == [
        LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
        LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
        LIVE_RESEARCH_PRODUCT_TRUTH_TASK_QUEUE_V1,
        LIVE_RESEARCH_TEAM_TASK_QUEUE_V2,
    ]
    assert len(product_truth_port.calls) == 2
    assert all(call.customer_side_effects_enabled is False for call in product_truth_port.calls)
    replayer = Replayer(
        workflows=[
            LiveResearchSupervisorWorkflowV1,
            LiveResearchProductTruthWorkflowV1,
            LiveResearchTeamRunWorkflowV2,
        ],
        plugins=[live_research_team_pydantic_ai_plugin_v1()],
    )
    assert (await replayer.replay_workflow(parent_history)).replay_failure is None
    for history in child_histories:
        assert (await replayer.replay_workflow(history)).replay_failure is None


async def test_supervisor_continue_as_new_keeps_stable_root_and_replays_each_run() -> None:
    supervisor = _supervisor_input(continue_as_new_every=1, cycle_enabled=True)
    port = InMemoryLiveResearchTeamRuntimePortV1(admitted=False)
    product_truth_port = _ProductTruthPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[live_research_team_pydantic_ai_plugin_v1()]
        ) as environment,
        _supervisor_worker(environment.client),
        _product_truth_worker(environment.client, product_truth_port),
        _team_worker(environment.client, port),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchSupervisorWorkflowV1.run,
            supervisor,
            id=supervisor.supervisor_workflow_id,
            task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None
        try:
            await handle.result(follow_runs=False)
        except WorkflowContinuedAsNewError as continued:
            second_run_id = continued.new_execution_run_id
        else:
            raise AssertionError("LIVE research Supervisor did not Continue-As-New")

        continued_snapshot = await _wait_for_snapshot(
            handle,
            lambda value: value.continuation_count == 1,
            description="continued LIVE research Supervisor",
        )
        assert continued_snapshot.completed_team_runs == 1
        assert continued_snapshot.workflow_run_id == second_run_id
        assert continued_snapshot.active_child_workflow_id is None

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.stop,
            _control(supervisor, command="stop-after-can", revision=1),
        )
        result = await handle.result()
        first_history = await environment.client.get_workflow_handle(
            supervisor.supervisor_workflow_id,
            run_id=first_run_id,
        ).fetch_history()
        second_history = await environment.client.get_workflow_handle(
            supervisor.supervisor_workflow_id,
            run_id=second_run_id,
        ).fetch_history()

    assert result.continuation_count == 1
    assert result.completed_team_runs == 1
    assert result.external_side_effect_count == 0
    assert product_truth_port.calls[0].official_research_cycle_authority is not None
    replayer = Replayer(
        workflows=[
            LiveResearchSupervisorWorkflowV1,
            LiveResearchProductTruthWorkflowV1,
            LiveResearchTeamRunWorkflowV2,
        ],
        plugins=[live_research_team_pydantic_ai_plugin_v1()],
    )
    assert (await replayer.replay_workflow(first_history)).replay_failure is None
    assert (await replayer.replay_workflow(second_history)).replay_failure is None


async def test_stop_as_start_signal_prevents_initial_child_creation() -> None:
    supervisor = _supervisor_input()
    port = InMemoryLiveResearchTeamRuntimePortV1(admitted=False)
    product_truth_port = _ProductTruthPort()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[live_research_team_pydantic_ai_plugin_v1()]
        ) as environment,
        _supervisor_worker(environment.client),
        _product_truth_worker(environment.client, product_truth_port),
        _team_worker(environment.client, port),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchSupervisorWorkflowV1.run,
            supervisor,
            id=supervisor.supervisor_workflow_id,
            task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            start_signal=LIVE_RESEARCH_SUPERVISOR_STOP_SIGNAL_V1,
            start_signal_args=[_control(supervisor, command="stop-at-start", revision=1)],
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.completed_team_runs == 0
    assert _child_start_events(history) == []
    assert port.admission_calls == []
    assert product_truth_port.calls == []
    assert (
        await Replayer(
            workflows=[
                LiveResearchSupervisorWorkflowV1,
                LiveResearchProductTruthWorkflowV1,
                LiveResearchTeamRunWorkflowV2,
            ],
            plugins=[live_research_team_pydantic_ai_plugin_v1()],
        ).replay_workflow(history)
    ).replay_failure is None


@pytest.mark.parametrize(
    ("field_name", "tampered_value"),
    (
        ("activation_epoch", 99),
        ("binding_generation", 99),
        ("mandate_ref", "growth-mandate:tampered"),
        ("mandate_version", 99),
        ("status", "FAILED"),
        ("qualification_grant_count", 1),
        ("page_write_count", 1),
        ("external_side_effect_count", 1),
    ),
)
async def test_supervisor_rejects_tampered_continuation_result(
    field_name: str,
    tampered_value: object,
) -> None:
    run_input = LiveResearchDiscoveryRoundRunInputV2.model_construct(
        organization_id="organization:continuation-boundary",
        team_id="company-growth-team:continuation-boundary",
        runtime_binding_id="runtime-binding:continuation-boundary",
        team_run_id="team-run:continuation-boundary",
        activation_epoch=2,
        binding_generation=4,
        mandate_ref="growth-mandate:continuation-boundary",
        mandate_version=6,
        research_cycle_plan=SimpleNamespace(
            research_cycle_ref="official-research-cycle:continuation-boundary"
        ),
        round_plan=SimpleNamespace(round_number=2),
        limits=SimpleNamespace(max_source_verifier_model_requests=5),
    )
    result = LiveResearchDiscoveryRoundResultV2.model_construct(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        team_run_id=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        research_cycle_ref=run_input.research_cycle_plan.research_cycle_ref,
        round_number=run_input.round_plan.round_number,
        status="COMPLETED",
        outcome="NOOP",
        search_provider_call_count=1,
        proposal_model_request_count=0,
        source_verifier_model_request_count=0,
        qualification_grant_count=0,
        journey_write_count=0,
        page_write_count=0,
        channel_write_count=0,
        provider_send_count=0,
        customer_side_effect_count=0,
        external_side_effect_count=0,
        result_ref="discovery-round-result:continuation-boundary",
        result_hash="1" * 64,
    ).model_copy(update={field_name: tampered_value})

    with pytest.raises(
        ApplicationError,
        match="continuation discovery result crossed the Supervisor fence",
    ):
        LiveResearchSupervisorWorkflowV1()._accept_child_result(run_input, result)


@pytest.mark.parametrize(
    ("field_name", "tampered_value"),
    (
        ("mandate_ref", "growth-mandate:tampered-wake"),
        ("mandate_version", 99),
        ("mandate_content_hash", "9" * 64),
        ("official_research_cycle_authority", None),
        ("official_research_cycle_authority_hash", "8" * 64),
    ),
)
async def test_supervisor_rejects_wake_with_drifted_root_authority(
    field_name: str,
    tampered_value: object,
) -> None:
    supervisor = _supervisor_input(cycle_enabled=True)
    next_run = supervisor.initial_run_input.model_copy(
        update={"team_run_id": "team-run:drifted-authority-wake"}
    )
    next_run = next_run.model_copy(update={field_name: tampered_value})
    command = LiveResearchSupervisorWakeCommandV1.model_construct(
        **_control(supervisor, command="drifted-wake", revision=1).model_dump(
            exclude={"schema_version"}
        ),
        wake_ref="team-event:drifted-authority-wake",
        run_input=next_run,
    )
    workflow_instance = LiveResearchSupervisorWorkflowV1()
    workflow_instance._input = supervisor
    workflow_instance._restore(supervisor)
    workflow_instance._signals_initialized = True

    await workflow_instance.wake(command)

    assert workflow_instance._pending_wakes == []
    assert workflow_instance._rejected_command_count == 1
    assert workflow_instance._last_applied_revision == 0
    assert workflow_instance._seen_command_ids == []

    await workflow_instance.stop(_control(supervisor, command="valid-stop-after-drift", revision=1))
    assert workflow_instance._stop_requested is True
    assert workflow_instance._last_applied_revision == 1


async def test_failed_team_children_terminalize_and_supervisor_accepts_next_wake() -> None:
    supervisor = _supervisor_input()
    port = _PermanentlyFailingAgentInputPort()
    product_truth_port = _ProductTruthPort()
    next_team_run_id = "team-run:live-research-supervisor:after-failure"
    async with (
        await WorkflowEnvironment.start_time_skipping(
            plugins=[live_research_team_pydantic_ai_plugin_v1()]
        ) as environment,
        _supervisor_worker(environment.client),
        _product_truth_worker(environment.client, product_truth_port),
        _team_worker(environment.client, port),
    ):
        handle = await environment.client.start_workflow(
            LiveResearchSupervisorWorkflowV1.run,
            supervisor,
            id=supervisor.supervisor_workflow_id,
            task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        )
        first_failure = await _wait_for_snapshot(
            handle,
            lambda value: (
                value.failed_team_runs == 1
                and value.status == LiveResearchSupervisorStatusV1.DEGRADED
            ),
            description="first failed Team child terminalization",
        )
        assert first_failure.active_team_run_id is None

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.wake,
            _wake(supervisor, team_run_id=next_team_run_id, revision=1),
        )
        second_failure = await _wait_for_snapshot(
            handle,
            lambda value: value.failed_team_runs == 2,
            description="WAKE after failed Team child",
        )
        assert second_failure.last_failure_reason_code == "BOUNDED_TEAM_RUN_CHILD_FAILED"

        await handle.signal(
            LiveResearchSupervisorWorkflowV1.stop,
            _control(supervisor, command="stop-after-failures", revision=2),
        )
        result = await handle.result()
        parent_history = await handle.fetch_history()
        child_histories = []
        for team_run_id in (
            supervisor.initial_run_input.team_run_id,
            next_team_run_id,
        ):
            child_id = live_research_team_child_workflow_id_v2(
                team_id=supervisor.team_id,
                activation_epoch=supervisor.activation_epoch,
                team_run_id=team_run_id,
            )
            child_histories.append(
                await environment.client.get_workflow_handle(child_id).fetch_history()
            )

    assert result.failed_team_runs == 2
    assert result.completed_team_runs == 0
    assert len(port.terminalization_calls) == 4
    assert all(
        request.requested_status == LiveResearchTeamTerminalStatusV2.FAILED
        for request in port.terminalization_calls
    )
    assert {request.run_input.team_run_id for request in port.terminalization_calls} == {
        supervisor.initial_run_input.team_run_id,
        next_team_run_id,
    }
    assert len(product_truth_port.calls) == 2
    replayer = Replayer(
        workflows=[
            LiveResearchSupervisorWorkflowV1,
            LiveResearchProductTruthWorkflowV1,
            LiveResearchTeamRunWorkflowV2,
        ],
        plugins=[live_research_team_pydantic_ai_plugin_v1()],
    )
    assert (await replayer.replay_workflow(parent_history)).replay_failure is None
    for history in child_histories:
        assert (await replayer.replay_workflow(history)).replay_failure is None
