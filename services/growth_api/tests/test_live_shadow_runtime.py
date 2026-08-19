from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer

import growth_runtime.live_shadow_runtime as live_shadow_runtime
from growth_runtime.live_shadow_activities import InMemoryLiveShadowRuntimePortV1
from growth_runtime.live_shadow_contracts import (
    LiveShadowControlCommandV1,
    LiveShadowRoundInputV1,
    LiveShadowSupervisorInputV1,
    LiveShadowSupervisorStatus,
)
from growth_runtime.live_shadow_names import (
    LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
    LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
    LIVE_SHADOW_TASK_QUEUE_V1,
    LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
)
from growth_runtime.live_shadow_runtime import (
    LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1,
    LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1,
    LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1,
    assert_live_shadow_activity_allowlist,
    build_live_shadow_network_worker,
    build_live_shadow_worker,
)
from growth_runtime.live_shadow_workflows import (
    LiveShadowRoundWorkflowV1,
    LiveShadowSupervisorWorkflowV1,
)

HASH = f"sha256:{'a' * 64}"


def _input(
    *,
    workflow_id: str,
    now: datetime | None = None,
    schedule_offsets: tuple[int, int, int] = (1, 2, 3),
    minimum_round_spacing_seconds: int = 60,
    source_fetch_policy_set_hash: str | None = None,
    max_source_fetches_per_round: int = 0,
    cost_limit_microunits: int = 1_000_000,
) -> LiveShadowSupervisorInputV1:
    now = now or datetime.now(UTC)
    return LiveShadowSupervisorInputV1(
        organization_id="organization-live-shadow-1",
        team_id="company-growth-team-live-shadow-1",
        runtime_binding_id="runtime-binding-live-shadow-1",
        supervisor_workflow_id=workflow_id,
        study_ref=f"study:{workflow_id}",
        activation_epoch=1,
        binding_generation=1,
        domain_revision=1,
        mandate_ref="growth-mandate-live-shadow-1",
        mandate_version=1,
        mandate_hash=HASH,
        product_snapshot_ref="product-snapshot-live-shadow-1",
        catalog_snapshot_id="catalog-snapshot-live-shadow-1",
        catalog_snapshot_version=1,
        catalog_snapshot_hash=HASH,
        hypothesis_ref="product-market-hypothesis-live-shadow-1",
        hypothesis_hash=HASH,
        provider_registry_hash=HASH,
        source_policy_set_hash=HASH,
        source_fetch_policy_set_hash=source_fetch_policy_set_hash,
        network_policy_hash=HASH,
        round_schedule=tuple(now + timedelta(seconds=offset) for offset in schedule_offsets),
        minimum_round_spacing_seconds=minimum_round_spacing_seconds,
        request_hard_limit=18,
        cost_limit_microunits=cost_limit_microunits,
        max_source_fetches_per_round=max_source_fetches_per_round,
    )


def _round_input(run_input: LiveShadowSupervisorInputV1) -> LiveShadowRoundInputV1:
    document = run_input.model_dump(
        exclude={
            "schema_version",
            "round_schedule",
            "minimum_round_spacing_seconds",
            "max_source_fetches_per_round",
            "checkpoint",
        }
    )
    return LiveShadowRoundInputV1.model_validate(
        {
            **document,
            "round_ordinal": 1,
            "scheduled_at": run_input.round_schedule[0],
            "max_source_fetches": run_input.max_source_fetches_per_round,
        }
    )


def _control(
    run_input: LiveShadowSupervisorInputV1,
    *,
    command_id: str,
    domain_revision: int,
    organization_id: str | None = None,
) -> LiveShadowControlCommandV1:
    return LiveShadowControlCommandV1(
        command_id=command_id,
        organization_id=organization_id or run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        supervisor_workflow_id=run_input.supervisor_workflow_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        domain_revision=domain_revision,
    )


async def _wait_for_snapshot(handle, predicate, *, description: str):
    for _ in range(500):
        snapshot = await handle.query(LiveShadowSupervisorWorkflowV1.snapshot)
        if predicate(snapshot):
            return snapshot
        await asyncio.sleep(0.01)
    raise TimeoutError(f"LIVE Shadow Supervisor did not reach {description}")


def test_live_shadow_contract_and_activity_allowlist_are_fail_closed() -> None:
    run_input = _input(workflow_id="live-shadow-contract-v1")
    assert run_input.execution_mode == "LIVE"
    assert run_input.execution_profile == "LIVE_SHADOW"
    assert run_input.scenario_id is None
    assert len(run_input.round_schedule) == 3
    assert_live_shadow_activity_allowlist()
    assert len(LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1) == 14
    assert len(LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1) == 12
    assert len(LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1) == 2
    assert set(LIVE_SHADOW_LEDGER_ACTIVITY_ALLOWLIST_V1).isdisjoint(
        LIVE_SHADOW_NETWORK_ACTIVITY_ALLOWLIST_V1
    )
    assert (
        len(
            {
                LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
                LIVE_SHADOW_LEDGER_TASK_QUEUE_V1,
                LIVE_SHADOW_NETWORK_TASK_QUEUE_V1,
            }
        )
        == 3
    )
    assert LIVE_SHADOW_TASK_QUEUE_V1 == LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
    assert not any(
        forbidden in name.casefold()
        for name in LIVE_SHADOW_ACTIVITY_ALLOWLIST_V1
        for forbidden in ("channel", "delivery", "send", "publish", "webhook")
    )

    with pytest.raises(ValidationError):
        LiveShadowSupervisorInputV1.model_validate(
            {
                **run_input.model_dump(),
                "execution_mode": "DRY_RUN",
                "scenario_id": "simulation-1",
            }
        )
    with pytest.raises(ValidationError, match="strictly increasing"):
        LiveShadowSupervisorInputV1.model_validate(
            {
                **run_input.model_dump(),
                "round_schedule": (
                    run_input.round_schedule[0],
                    run_input.round_schedule[0],
                    run_input.round_schedule[2],
                ),
            }
        )
    zero_cost_input = _input(
        workflow_id="live-shadow-zero-cost-contract-v1",
        cost_limit_microunits=0,
    )
    assert zero_cost_input.cost_limit_microunits == 0
    assert _round_input(zero_cost_input).cost_limit_microunits == 0
    with pytest.raises(ValidationError):
        LiveShadowSupervisorInputV1.model_validate(
            {**run_input.model_dump(), "cost_limit_microunits": -1}
        )
    with pytest.raises(ValidationError):
        LiveShadowRoundInputV1.model_validate(
            {**_round_input(run_input).model_dump(), "cost_limit_microunits": -1}
        )
    with pytest.raises(RuntimeError, match="customer_side_effects=False"):
        build_live_shadow_network_worker(object(), port=object())  # type: ignore[arg-type]


def test_network_worker_accepts_declared_public_web_read_only_port(monkeypatch) -> None:
    class _PublicWebReadOnlyPort:
        customer_side_effects = False
        public_web_read_only = True

        async def execute_search(self, request, **kwargs):
            del request, kwargs
            raise AssertionError("worker construction must not execute Search")

        async def fetch_source(self, request, **kwargs):
            del request, kwargs
            raise AssertionError("worker construction must not execute SourceFetch")

    captured: dict[str, object] = {}

    def _worker(client, **kwargs):
        captured["client"] = client
        captured.update(kwargs)
        return captured

    monkeypatch.setattr(live_shadow_runtime, "Worker", _worker)
    client = object()
    worker = build_live_shadow_network_worker(client, port=_PublicWebReadOnlyPort())

    assert worker is captured
    assert captured["client"] is client
    assert captured["task_queue"] == LIVE_SHADOW_NETWORK_TASK_QUEUE_V1
    assert len(captured["activities"]) == 2


@pytest.mark.asyncio
async def test_zero_budget_rejects_a_positive_cost_research_path() -> None:
    run_input = _input(
        workflow_id="live-shadow-zero-budget-costful-path-v1",
        cost_limit_microunits=0,
    )
    port = InMemoryLiveShadowRuntimePortV1(research_path_cost_microunits=1)

    with pytest.raises(ApplicationError, match="exceeds its frozen cost limit"):
        await port.plan_round(_round_input(run_input))


async def _supervisor_histories(environment, workflow_id: str, first_run_id: str):
    histories = []
    run_id: str | None = first_run_id
    while run_id is not None:
        history = await environment.client.get_workflow_handle(
            workflow_id,
            run_id=run_id,
        ).fetch_history()
        histories.append(history)
        next_run_id = None
        for event in history.events:
            if event.HasField("workflow_execution_continued_as_new_event_attributes"):
                candidate = (
                    event.workflow_execution_continued_as_new_event_attributes.new_execution_run_id
                )
                next_run_id = candidate or None
        run_id = next_run_id
    return histories


@pytest.mark.asyncio
async def test_three_rounds_continue_as_new_retry_and_replay_without_writes() -> None:
    run_input = _input(
        workflow_id="live-shadow-three-rounds-v1",
        cost_limit_microunits=0,
    )
    port = InMemoryLiveShadowRuntimePortV1(transient_search_failures=2)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-runtime-test-v1",
        ),
    ):
        handle = await environment.client.start_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=run_input.supervisor_workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None
        result = await handle.result()
        supervisor_histories = await _supervisor_histories(
            environment,
            run_input.supervisor_workflow_id,
            first_run_id,
        )
        child_histories = [
            await environment.client.get_workflow_handle(
                f"{run_input.study_ref}:round:{ordinal}"
            ).fetch_history()
            for ordinal in range(1, 4)
        ]

    assert result.final_status == "COMPLETED"
    assert result.completed_round_count == 3
    assert result.continuation_count == 2
    assert result.external_read_request_count == 9
    assert result.customer_write_operation_count == 0
    assert result.channel_send_count == 0
    assert result.page_publish_count == 0
    assert result.last_strategy == "INCONCLUSIVE"
    assert port.search_activity_calls == 9
    assert port.search_reservation_calls == 9
    assert port.search_begin_calls == 9
    assert port.search_failure_settlement_calls == 6
    assert port.search_commit_calls == 3
    assert port.fetch_activity_calls == 0
    assert port.source_fetch_commit_calls == 0
    assert port.maximum_active_network_calls == 1
    assert port.search_temporal_attempts == [1] * 9
    assert len(port.search_attempts) == 9
    assert len(set(port.search_attempts)) == 9
    assert sorted(port.search_attempt_statuses.values()).count("FAILED_RETRYABLE") == 6
    assert sorted(port.search_attempt_statuses.values()).count("SUCCEEDED") == 3
    assert len(supervisor_histories) == 3

    replayer = Replayer(
        workflows=[LiveShadowSupervisorWorkflowV1, LiveShadowRoundWorkflowV1],
        data_converter=pydantic_data_converter,
    )
    for history in (*supervisor_histories, *child_histories):
        assert (await replayer.replay_workflow(history)).replay_failure is None


@pytest.mark.asyncio
async def test_retryable_search_exhaustion_is_settled_and_inconclusive() -> None:
    run_input = _input(workflow_id="live-shadow-search-exhausted-v1")
    port = InMemoryLiveShadowRuntimePortV1(transient_search_failures=3)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-search-exhausted-test-v1",
        ),
    ):
        result = await environment.client.execute_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=run_input.supervisor_workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )

    assert result.final_status == "COMPLETED"
    assert result.completed_round_count == 3
    assert result.last_strategy == "INCONCLUSIVE"
    assert result.external_read_request_count == 9
    assert port.search_reservation_calls == 9
    assert port.search_begin_calls == 9
    assert port.search_activity_calls == 9
    assert port.search_failure_settlement_calls == 9
    assert port.search_commit_calls == 0
    assert port.search_temporal_attempts == [1] * 9
    assert set(port.search_attempt_statuses.values()) == {"FAILED_RETRYABLE"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "port_kwargs",
    (
        {"terminal_search_failure": True},
        {"ambiguous_search_activity_failure": True},
    ),
    ids=("terminal-provider-outcome", "ambiguous-activity-failure"),
)
async def test_terminal_or_ambiguous_search_stops_after_one_settled_attempt(
    port_kwargs: dict[str, bool],
) -> None:
    workflow_id = "live-shadow-search-stop-" + next(iter(port_kwargs))
    run_input = _input(workflow_id=workflow_id)
    port = InMemoryLiveShadowRuntimePortV1(**port_kwargs)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-search-stop-test-v1",
        ),
    ):
        result = await environment.client.execute_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=run_input.supervisor_workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )

    assert result.final_status == "STOPPED"
    assert result.completed_round_count == 1
    assert result.last_strategy == "STOP"
    assert result.external_read_request_count == 1
    assert port.search_reservation_calls == 1
    assert port.search_begin_calls == 1
    assert port.search_activity_calls == 1
    assert port.search_failure_settlement_calls == 1
    assert port.search_commit_calls == 0
    assert port.search_temporal_attempts == [1]


@pytest.mark.asyncio
async def test_pause_controls_resume_missed_rounds_sequentially_with_minimum_spacing() -> None:
    workflow_id = "live-shadow-pause-resume-v1"
    spacing_seconds = 600
    port = InMemoryLiveShadowRuntimePortV1()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-pause-resume-test-v1",
        ),
    ):
        environment_now = await environment.get_current_time()
        run_input = _input(
            workflow_id=workflow_id,
            now=environment_now,
            schedule_offsets=(3_600, 7_200, 10_800),
            minimum_round_spacing_seconds=spacing_seconds,
        )
        handle = await environment.client.start_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )
        first_run_id = handle.first_execution_run_id or handle.result_run_id
        assert first_run_id is not None
        await _wait_for_snapshot(
            handle,
            lambda value: value.status is LiveShadowSupervisorStatus.WAITING,
            description="initial scheduled wait",
        )

        pause = _control(run_input, command_id="pause-2", domain_revision=2)
        await handle.signal(LiveShadowSupervisorWorkflowV1.pause, pause)
        await _wait_for_snapshot(
            handle,
            lambda value: value.status is LiveShadowSupervisorStatus.PAUSED,
            description="pause",
        )
        await handle.signal(LiveShadowSupervisorWorkflowV1.pause, pause)
        await handle.signal(
            LiveShadowSupervisorWorkflowV1.pause,
            _control(
                run_input,
                command_id="wrong-tenant-3",
                domain_revision=3,
                organization_id="organization-live-shadow-other",
            ),
        )
        await handle.signal(
            LiveShadowSupervisorWorkflowV1.resume,
            _control(run_input, command_id="low-revision-1", domain_revision=1),
        )
        paused = await _wait_for_snapshot(
            handle,
            lambda value: (
                value.status is LiveShadowSupervisorStatus.PAUSED
                and value.duplicate_command_count == 1
                and value.rejected_command_count == 2
            ),
            description="duplicate and rejected control accounting",
        )
        assert paused.last_applied_revision == 2
        assert paused.completed_round_count == 0

        # Advance beyond all three absolute schedule timestamps.  The workflow
        # is blocked on the pause condition, so no search may be admitted.
        await environment.sleep(timedelta(hours=4))
        still_paused = await handle.query(LiveShadowSupervisorWorkflowV1.snapshot)
        assert still_paused.status is LiveShadowSupervisorStatus.PAUSED
        assert still_paused.completed_round_count == 0
        assert still_paused.external_read_request_count == 0
        assert port.search_activity_calls == 0
        assert port.fetch_activity_calls == 0

        await handle.signal(
            LiveShadowSupervisorWorkflowV1.resume,
            _control(run_input, command_id="resume-3", domain_revision=3),
        )
        result = await handle.result()
        supervisor_histories = await _supervisor_histories(
            environment,
            workflow_id,
            first_run_id,
        )
        child_histories = [
            await environment.client.get_workflow_handle(
                f"{run_input.study_ref}:round:{ordinal}"
            ).fetch_history()
            for ordinal in range(1, 4)
        ]

    assert result.final_status == "COMPLETED"
    assert result.completed_round_count == 3
    assert result.continuation_count == 2
    assert result.customer_write_operation_count == 0
    assert result.channel_send_count == 0
    assert result.page_publish_count == 0
    assert port.search_activity_calls == 3
    assert port.search_commit_calls == 3
    assert port.fetch_activity_calls == 0
    assert port.source_fetch_commit_calls == 0
    assert port.maximum_active_network_calls == 1
    assert len(port.search_scheduled_times) == 3
    assert all(
        later - earlier >= timedelta(seconds=spacing_seconds)
        for earlier, later in zip(
            port.search_scheduled_times[:-1],
            port.search_scheduled_times[1:],
            strict=True,
        )
    )

    replayer = Replayer(
        workflows=[LiveShadowSupervisorWorkflowV1, LiveShadowRoundWorkflowV1],
        data_converter=pydantic_data_converter,
    )
    for history in (*supervisor_histories, *child_histories):
        assert (await replayer.replay_workflow(history)).replay_failure is None


@pytest.mark.asyncio
async def test_source_fetch_crosses_network_staging_and_ledger_commit_queues() -> None:
    workflow_id = "live-shadow-source-fetch-transfer-v1"
    port = InMemoryLiveShadowRuntimePortV1(source_fetch_count=1)
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-source-fetch-transfer-test-v1",
        ),
    ):
        run_input = _input(
            workflow_id=workflow_id,
            now=await environment.get_current_time(),
            source_fetch_policy_set_hash=HASH,
            max_source_fetches_per_round=1,
        )
        handle = await environment.client.start_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )
        result = await handle.result()

    assert result.final_status == "COMPLETED"
    assert result.completed_round_count == 3
    assert result.last_strategy == "ITERATE"
    assert result.external_read_request_count == 6
    assert port.search_activity_calls == 3
    assert port.search_reservation_calls == 3
    assert port.search_begin_calls == 3
    assert port.search_failure_settlement_calls == 0
    assert port.search_commit_calls == 3
    assert port.fetch_activity_calls == 3
    assert port.source_fetch_reservation_calls == 3
    assert port.source_fetch_begin_calls == 3
    assert port.source_fetch_failure_settlement_calls == 0
    assert port.source_fetch_commit_calls == 3
    assert port.maximum_active_network_calls == 1


@pytest.mark.asyncio
async def test_source_fetch_retries_are_each_reserved_begun_and_settled() -> None:
    workflow_id = "live-shadow-source-fetch-retry-ledger-v1"
    port = InMemoryLiveShadowRuntimePortV1(
        source_fetch_count=1,
        transient_source_fetch_failures=2,
    )
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-source-fetch-retry-test-v1",
        ),
    ):
        run_input = _input(
            workflow_id=workflow_id,
            now=await environment.get_current_time(),
            source_fetch_policy_set_hash=HASH,
            max_source_fetches_per_round=1,
        )
        result = await environment.client.execute_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )

    assert result.final_status == "COMPLETED"
    assert result.completed_round_count == 3
    assert result.last_strategy == "ITERATE"
    assert result.external_read_request_count == 12
    assert port.fetch_activity_calls == 9
    assert port.source_fetch_reservation_calls == 9
    assert port.source_fetch_begin_calls == 9
    assert port.source_fetch_failure_settlement_calls == 6
    assert port.source_fetch_commit_calls == 3
    assert port.source_fetch_temporal_attempts == [1] * 9


@pytest.mark.asyncio
async def test_stop_before_schedule_terminates_without_reads_or_customer_writes() -> None:
    workflow_id = "live-shadow-stop-before-round-v1"
    port = InMemoryLiveShadowRuntimePortV1()
    async with (
        await WorkflowEnvironment.start_time_skipping(
            data_converter=pydantic_data_converter
        ) as environment,
        build_live_shadow_worker(
            environment.client,
            port=port,
            build_id="live-shadow-stop-test-v1",
        ),
    ):
        environment_now = await environment.get_current_time()
        run_input = _input(
            workflow_id=workflow_id,
            now=environment_now,
            schedule_offsets=(3_600, 7_200, 10_800),
        )
        handle = await environment.client.start_workflow(
            LiveShadowSupervisorWorkflowV1.run,
            run_input,
            id=workflow_id,
            task_queue=LIVE_SHADOW_TASK_QUEUE_V1,
        )
        await _wait_for_snapshot(
            handle,
            lambda value: value.status is LiveShadowSupervisorStatus.WAITING,
            description="initial scheduled wait",
        )
        await handle.signal(
            LiveShadowSupervisorWorkflowV1.stop,
            _control(run_input, command_id="stop-2", domain_revision=2),
        )
        result = await handle.result()
        history = await handle.fetch_history()

    assert result.final_status == "STOPPED"
    assert result.completed_round_count == 0
    assert result.continuation_count == 0
    assert result.external_read_request_count == 0
    assert result.customer_write_operation_count == 0
    assert result.channel_send_count == 0
    assert result.page_publish_count == 0
    assert port.search_activity_calls == 0
    assert port.search_commit_calls == 0
    assert port.fetch_activity_calls == 0
    assert port.source_fetch_commit_calls == 0
    assert port.maximum_active_network_calls == 0
    assert (
        await Replayer(
            workflows=[LiveShadowSupervisorWorkflowV1, LiveShadowRoundWorkflowV1],
            data_converter=pydantic_data_converter,
        ).replay_workflow(history)
    ).replay_failure is None
