from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from audit.models import AuditEvent
from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorControlCommandV1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_shadow_contracts import LiveShadowControlCommandV1
from growth_runtime.live_shadow_names import (
    LIVE_SHADOW_NAMESPACE_V1,
    LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
)
from organizations.models import OrganizationType
from organizations.services import create_organization
from team_runtime import legacy_live_shadow_retirement as legacy_retirement
from team_runtime import tasks
from team_runtime.legacy_live_shadow_retirement import (
    LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION,
    LEGACY_LIVE_SHADOW_RETIREMENT_REASON,
    LegacyLiveShadowRetirementError,
    retire_supervisorless_legacy_live_shadow_binding,
)
from team_runtime.models import (
    ExecutionProfile,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
)
from teams.live_research_team_services import authorize_and_start_live_research_team
from teams.live_shadow_services import (
    LIVE_RESEARCH_TEAM_SCOPE_V2,
    LIVE_SHADOW_RESEARCH_SCOPE,
    authorize_live_shadow_research,
)
from teams.models import ExecutionMode, MandateStatus, TeamStatus
from teams.services import control_team, create_growth_mandate, create_mandate_version

pytestmark = pytest.mark.django_db


def _legacy_graph(slug: str):
    actor = get_user_model().objects.create_user(
        username=f"{slug}@example.com",
        email=f"{slug}@example.com",
        password="test-password",
    )
    organization = create_organization(
        actor=actor,
        name=slug,
        slug=slug,
        organization_type=OrganizationType.SUPPLIER,
        request_id=f"create-{slug}",
    )
    mandate = create_growth_mandate(
        organization=organization,
        actor=actor,
        values={
            "execution_mode": ExecutionMode.LIVE,
            "portfolio_scope": dict(LIVE_SHADOW_RESEARCH_SCOPE),
            "allowed_product_ids": [str(uuid.uuid4())],
            "excluded_product_ids": [],
            "allowed_regions": ["CN-JS"],
            "blocked_regions": [],
            "blocked_industries": [],
            "allowed_account_types": ["POWDER_METALLURGY_PARTS_OEM"],
            "allowed_channels": [],
            "daily_delivery_limit": 0,
            "total_budget": "10.00",
            "budget_period": "LIVE_SHADOW_RESEARCH",
            "max_followups": 0,
            "allowed_claim_policy": {},
            "handoff_rules": {},
            "allow_auto_create_experiment": False,
            "allow_auto_promote": False,
            "max_active_experiments": 0,
            "max_active_programs": 0,
            "experiment_budget_cap": "0.00",
            "program_budget_cap": "0.00",
            "effective_from": timezone.now() - timedelta(minutes=1),
            "expires_at": timezone.now() + timedelta(days=1),
        },
        idempotency_key=f"{slug}:mandate:v1",
    )
    provision = authorize_live_shadow_research(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=f"{slug}:authorize:v1",
        request_id=f"authorize-{slug}",
    )
    binding = provision.runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.last_heartbeat_at = timezone.now()
    binding.save(update_fields=["observed_state", "last_heartbeat_at", "updated_at"])
    return actor, organization, mandate, binding


def test_supervisorless_legacy_retirement_is_audited_and_idempotent() -> None:
    actor, organization, mandate, binding = _legacy_graph("legacy-live-shadow-retirement-success")

    result = retire_supervisorless_legacy_live_shadow_binding(
        organization=organization,
        binding_id=binding.id,
        confirmed_binding_id=binding.id,
        actor=actor,
        request_id="retire-legacy-test",
    )

    binding.refresh_from_db()
    binding.team.refresh_from_db()
    mandate.refresh_from_db()
    assert result.created is True
    assert result.failed_search_run_ids == ()
    assert result.temporal_signal_count == 0
    assert result.external_side_effect_count == 0
    assert binding.desired_state == RuntimeDesiredState.STOPPED
    assert binding.observed_state == RuntimeObservedState.STOPPED
    assert binding.stopped_at is not None
    assert binding.latest_workflow_run_id == ""
    assert binding.started_at is None
    assert binding.team.active_runtime_binding_id is None
    assert binding.team.status == TeamStatus.READY
    assert mandate.status == MandateStatus.REVOKED
    retirement = AuditEvent.objects.get(
        organization=organization,
        action=LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION,
        entity_id=binding.id,
    )
    assert retirement.after["reason_code"] == LEGACY_LIVE_SHADOW_RETIREMENT_REASON
    assert retirement.after["mandate_id"] == str(mandate.id)
    assert retirement.after["mandate_status_before"] == MandateStatus.ACTIVE
    assert retirement.after["mandate_status_after"] == MandateStatus.REVOKED
    assert retirement.after["temporal_signal_count"] == 0
    assert retirement.after["external_side_effect_count"] == 0

    replay = retire_supervisorless_legacy_live_shadow_binding(
        organization=organization,
        binding_id=binding.id,
        confirmed_binding_id=binding.id,
        actor=actor,
        request_id="retire-legacy-replay",
    )
    assert replay.created is False
    assert (
        AuditEvent.objects.filter(
            organization=organization,
            action=LEGACY_LIVE_SHADOW_RETIREMENT_AUDIT_ACTION,
            entity_id=binding.id,
        ).count()
        == 1
    )


def test_retired_legacy_mandate_can_version_into_the_agent_led_lane() -> None:
    actor, organization, mandate, legacy_binding = _legacy_graph(
        "legacy-live-shadow-agent-led-cutover"
    )
    retire_supervisorless_legacy_live_shadow_binding(
        organization=organization,
        binding_id=legacy_binding.id,
        confirmed_binding_id=legacy_binding.id,
        actor=actor,
        request_id="retire-before-agent-led-cutover",
    )
    draft = create_mandate_version(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        overrides={"portfolio_scope": LIVE_RESEARCH_TEAM_SCOPE_V2},
        idempotency_key="legacy-live-shadow-agent-led-cutover:mandate:v2",
    )

    started = authorize_and_start_live_research_team(
        organization=organization,
        mandate_id=draft.id,
        actor=actor,
        idempotency_key="legacy-live-shadow-agent-led-cutover:start:v2",
        request_id="start-agent-led-after-retirement",
    )

    mandate.refresh_from_db()
    draft.refresh_from_db()
    assert mandate.status == MandateStatus.REVOKED
    assert draft.status == MandateStatus.ACTIVE
    assert started.created is True
    assert started.runtime_binding.id != legacy_binding.id
    assert started.runtime_binding.activation_epoch == legacy_binding.activation_epoch + 1
    assert started.runtime_binding.task_queue == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
    assert started.runtime_command.command_type == RuntimeCommandType.START


def test_legacy_retirement_rejects_any_temporal_run_evidence() -> None:
    actor, organization, _mandate, binding = _legacy_graph(
        "legacy-live-shadow-retirement-temporal-run"
    )
    binding.latest_workflow_run_id = "temporal-run-that-must-not-be-retired-locally"
    binding.started_at = timezone.now()
    binding.save(update_fields=["latest_workflow_run_id", "started_at", "updated_at"])

    with pytest.raises(
        LegacyLiveShadowRetirementError,
        match="LEGACY_LIVE_SHADOW_RETIREMENT_BINDING_NOT_SUPERVISORLESS",
    ):
        retire_supervisorless_legacy_live_shadow_binding(
            organization=organization,
            binding_id=binding.id,
            confirmed_binding_id=binding.id,
            actor=actor,
        )

    binding.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.RUNNING
    assert binding.team.active_runtime_binding_id == binding.id


def test_legacy_retirement_fails_each_drained_running_search_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = uuid.uuid4()
    second_id = uuid.uuid4()

    class FakeQuerySet:
        def __init__(self, values=()):
            self.values = list(values)

        def select_for_update(self, **_kwargs):
            return self

        def filter(self, **_kwargs):
            return self

        def order_by(self, *_fields):
            return self.values

        def values_list(self, field, *, flat=False):
            assert field == "id"
            assert flat
            return [item.id for item in self.values]

        def exists(self):
            return bool(self.values)

    class FakeRunModel:
        objects = FakeQuerySet(
            [
                type("Run", (), {"id": first_id, "status": "RUNNING"})(),
                type("Run", (), {"id": second_id, "status": "RUNNING"})(),
            ]
        )

    class EmptyModel:
        objects = FakeQuerySet()

    completed: list[tuple[uuid.UUID, str]] = []

    def complete(**kwargs):
        completed.append((kwargs["search_run_id"], kwargs["error_code"]))

    monkeypatch.setattr(legacy_retirement, "SearchRun", FakeRunModel)
    monkeypatch.setattr(legacy_retirement, "SearchAttempt", EmptyModel)
    monkeypatch.setattr(legacy_retirement, "SourceFetchAttempt", EmptyModel)
    monkeypatch.setattr(legacy_retirement, "LiveShadowTenantAccessLease", EmptyModel)
    monkeypatch.setattr(legacy_retirement, "complete_search_run", complete)

    failed = legacy_retirement._fail_drained_search_runs(
        organization=type("Organization", (), {"id": uuid.uuid4()})(),
        binding=object(),
    )

    assert failed == (first_id, second_id)
    assert completed == [
        (first_id, legacy_retirement.LEGACY_LIVE_SHADOW_SEARCH_RUN_FAILURE),
        (second_id, legacy_retirement.LEGACY_LIVE_SHADOW_SEARCH_RUN_FAILURE),
    ]


def test_legacy_stop_claim_and_dispatch_use_the_historical_dispatcher(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.GROWTH_RUNTIME_AUTODISPATCH = False
    settings.GROWTH_TEMPORAL_ADDRESS = "temporal.invalid:7233"
    actor, organization, _mandate, binding = _legacy_graph("legacy-stop-routing")
    command = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.STOP,
        idempotency_key="legacy-stop-routing:stop:v1",
    )
    prepared = tasks._claim_and_prepare(command.outbox_messages.get().id)

    assert prepared is not None
    assert prepared.task_queue == LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
    assert isinstance(
        prepared.legacy_live_shadow_control_command,
        LiveShadowControlCommandV1,
    )
    assert prepared.live_research_control_command is None
    assert prepared.legacy_live_shadow_control_command.runtime_binding_id == str(binding.id)

    calls: list[tuple[str, object]] = []

    async def connect(_settings):
        return object()

    class FakeLegacyDispatcher:
        def __init__(self, _client, *, task_queue: str) -> None:
            calls.append(("legacy_init", task_queue))

        async def stop(self, workflow_id: str, value: object) -> None:
            calls.append(("legacy_stop", (workflow_id, value)))

    class RejectNewDispatcher:
        def __init__(self, *_args, **_kwargs) -> None:
            raise AssertionError("new Agent-led dispatcher must not receive legacy STOP")

    monkeypatch.setattr(tasks, "connect_runtime_client", connect)
    monkeypatch.setattr(tasks, "LiveShadowDispatcherV1", FakeLegacyDispatcher)
    monkeypatch.setattr(tasks, "LiveResearchSupervisorDispatcherV1", RejectNewDispatcher)

    assert asyncio.run(tasks._dispatch_to_temporal(prepared)) == {}
    assert [name for name, _value in calls] == ["legacy_init", "legacy_stop"]


def test_new_live_research_stop_stays_on_the_agent_led_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control = LiveResearchSupervisorControlCommandV1(
        command_id="runtime-command:new-lane-stop",
        organization_id="organization:new-lane",
        team_id="company-growth-team:new-lane",
        runtime_binding_id="runtime-binding:new-lane",
        supervisor_workflow_id="showra-growth-live-research-supervisor:new-lane:epoch-1:v1",
        activation_epoch=1,
        binding_generation=1,
        domain_revision=2,
    )
    prepared = tasks.PreparedRuntimeDispatch(
        outbox_id=uuid.uuid4(),
        command_id=uuid.uuid4(),
        message_type=RuntimeCommandType.STOP,
        workflow_id=control.supervisor_workflow_id,
        namespace=LIVE_SHADOW_NAMESPACE_V1,
        task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
        execution_profile=ExecutionProfile.LIVE_SHADOW,
        live_research_control_command=control,
    )
    calls: list[str] = []

    async def connect(_settings):
        return object()

    class FakeNewDispatcher:
        def __init__(self, _client, *, task_queue: str) -> None:
            assert task_queue == LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1
            calls.append("new_init")

        async def stop(self, workflow_id: str, value: object) -> None:
            assert workflow_id == prepared.workflow_id
            assert value is control
            calls.append("new_stop")

    class RejectLegacyDispatcher:
        def __init__(self, *_args, **_kwargs) -> None:
            raise AssertionError("legacy dispatcher must not receive new lane STOP")

    monkeypatch.setattr(tasks, "connect_runtime_client", connect)
    monkeypatch.setattr(tasks, "LiveResearchSupervisorDispatcherV1", FakeNewDispatcher)
    monkeypatch.setattr(tasks, "LiveShadowDispatcherV1", RejectLegacyDispatcher)

    assert asyncio.run(tasks._dispatch_to_temporal(prepared)) == {}
    assert calls == ["new_init", "new_stop"]


def test_snapshot_query_routes_by_the_two_explicit_live_shadow_queues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    async def connect(_settings):
        return object()

    class FakeLegacyDispatcher:
        def __init__(self, _client, *, task_queue: str) -> None:
            calls.append(("legacy_init", task_queue))

        async def snapshot(self, workflow_id: str):
            calls.append(("legacy_snapshot", workflow_id))
            return {"lane": "legacy"}

    class FakeNewDispatcher:
        def __init__(self, _client, *, task_queue: str) -> None:
            calls.append(("new_init", task_queue))

        async def snapshot(self, workflow_id: str):
            calls.append(("new_snapshot", workflow_id))
            return {"lane": "agent-led"}

    monkeypatch.setattr(tasks, "connect_runtime_client", connect)
    monkeypatch.setattr(tasks, "LiveShadowDispatcherV1", FakeLegacyDispatcher)
    monkeypatch.setattr(tasks, "LiveResearchSupervisorDispatcherV1", FakeNewDispatcher)

    legacy = asyncio.run(
        tasks._query_supervisor(
            namespace=LIVE_SHADOW_NAMESPACE_V1,
            task_queue=LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1,
            workflow_id="legacy-workflow",
            execution_profile=ExecutionProfile.LIVE_SHADOW,
        )
    )
    new = asyncio.run(
        tasks._query_supervisor(
            namespace=LIVE_SHADOW_NAMESPACE_V1,
            task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            workflow_id="new-workflow",
            execution_profile=ExecutionProfile.LIVE_SHADOW,
        )
    )

    assert legacy == {"lane": "legacy"}
    assert new == {"lane": "agent-led"}
    assert calls == [
        ("legacy_init", LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1),
        ("legacy_snapshot", "legacy-workflow"),
        ("new_init", LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1),
        ("new_snapshot", "new-workflow"),
    ]


def test_legacy_reconcile_routes_query_through_legacy_normalization(
    settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.GROWTH_TEMPORAL_ADDRESS = "temporal.invalid:7233"
    _actor, _organization, _mandate, binding = _legacy_graph("legacy-reconcile-routing")
    normalized: list[object] = []

    async def query(**kwargs):
        assert kwargs["task_queue"] == LIVE_SHADOW_WORKFLOW_TASK_QUEUE_V1
        return {"legacy": "snapshot"}

    def normalize(*, binding, snapshot):
        normalized.append(snapshot)
        return {
            "organization_id": f"organization:{binding.organization_id}",
            "team_id": f"company-growth-team:{binding.team_id}",
            "runtime_binding_id": f"runtime-binding:{binding.id}",
            "activation_epoch": binding.activation_epoch,
            "binding_generation": binding.generation,
            "status": "RUNNING",
            "workflow_run_id": "legacy-temporal-run-1",
            "last_applied_revision": 0,
            "causal_ordering_enabled": False,
        }

    monkeypatch.setattr(tasks, "_query_supervisor", query)
    monkeypatch.setattr(tasks, "_normalize_legacy_live_shadow_snapshot", normalize)

    response = tasks.reconcile_runtime_binding.run(str(binding.id))

    assert response == {"status": "reconciled", "binding_id": str(binding.id)}
    assert normalized == [{"legacy": "snapshot"}]
    binding.refresh_from_db()
    assert binding.observed_state == RuntimeObservedState.RUNNING
    assert binding.latest_workflow_run_id == "legacy-temporal-run-1"
