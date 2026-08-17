from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.utils import timezone

from growth_runtime import tasks as runtime_tasks
from growth_runtime.downstream_target_dispatch_operation import (
    dispatch_downstream_target_v1,
)
from growth_runtime.downstream_target_dispatcher import downstream_target_workflow_id
from market_research.downstream_target_dispatch_services import (
    stage_downstream_target_dispatch,
)
from market_research.models import (
    DownstreamTargetDispatchIntent,
    DownstreamTargetDispatchStatus,
)
from tests.test_market_research_ledger import _search_graph

pytestmark = pytest.mark.django_db

_FAKE_RUN_ID = "run-fake-123"


def _run_input(org_id, cand_id, **overrides):
    base = {
        "schema_version": "showra.downstream-target-runtime.v1",
        "organization_id": str(org_id),
        "candidate_observation_id": str(cand_id),
        "platform": "GONGCHANG",
        "company_name": "济南元懿液压设备有限公司",
        "profile_url": "https://qiye.gongchang.com/jinanyy/",
        "produced_at": "2026-08-17T00:00:00Z",
    }
    base.update(overrides)
    return base


def _workflow_id(org_id, cand_id):
    return f"downstream-target:{org_id}:{cand_id}"


class _FakeClient:
    async def close(self):
        pass


class _FakeDispatcher:
    def __init__(self, client):
        self.client = client

    async def start_run(self, run_input):
        return SimpleNamespace(
            id=downstream_target_workflow_id(run_input),
            first_execution_run_id=_FAKE_RUN_ID,
        )

    async def resolve_first_execution_run_id(self, handle, *, expected_workflow_id):
        assert handle.id == expected_workflow_id
        return _FAKE_RUN_ID


def _stage(org, cand):
    now = timezone.now()
    return stage_downstream_target_dispatch(
        organization_id=org.id,
        candidate_observation_id=cand.id,
        workflow_id=_workflow_id(org.id, cand.id),
        run_input=_run_input(org.id, cand.id),
        produced_at=now,
    )


def _patch_dispatch(monkeypatch, connect_calls=None):
    monkeypatch.setenv("GROWTH_TEMPORAL_ADDRESS", "127.0.0.1:7233")
    monkeypatch.setenv("GROWTH_TEMPORAL_NAMESPACE", "showra-growth-live-shadow-v1")
    monkeypatch.setenv("GROWTH_TEMPORAL_TASK_QUEUE", "showra-growth-downstream-target-v1")

    async def fake_connect(*, address, namespace):
        if connect_calls is not None:
            connect_calls.append((address, namespace))
        return _FakeClient()

    monkeypatch.setattr(
        "growth_runtime.downstream_target_runtime.connect_downstream_target_runtime_client_v1",
        fake_connect,
    )
    monkeypatch.setattr(
        "growth_runtime.downstream_target_dispatcher.DownstreamTargetDispatcherV1",
        _FakeDispatcher,
    )


def test_dispatch_task_drains_intent_into_temporal(settings, monkeypatch):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    org, _run, cand, _evidence, _entity, _now = _search_graph("task-dispatch")
    intent = _stage(org, cand)
    _patch_dispatch(monkeypatch)

    result = runtime_tasks.dispatch_downstream_target_task(str(intent.id))

    refreshed = DownstreamTargetDispatchIntent.objects.get(id=intent.id)
    assert refreshed.status == DownstreamTargetDispatchStatus.DISPATCHED
    assert refreshed.first_execution_run_id == _FAKE_RUN_ID
    assert result["workflow_id"] == _workflow_id(org.id, cand.id)
    assert result["first_execution_run_id"] == _FAKE_RUN_ID
    assert result["temporal_command"] == "START_OR_FOLLOW"
    assert result["provider_send_count"] == 0
    assert result["customer_side_effect_count"] == 0


def test_dispatch_task_is_idempotent_for_already_dispatched(settings, monkeypatch):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    org, _run, cand, _evidence, _entity, _now = _search_graph("task-idempotent")
    intent = _stage(org, cand)
    connect_calls = []
    _patch_dispatch(monkeypatch, connect_calls=connect_calls)

    runtime_tasks.dispatch_downstream_target_task(str(intent.id))
    assert len(connect_calls) == 1

    # Second call short-circuits before connecting to Temporal again.
    result = runtime_tasks.dispatch_downstream_target_task(str(intent.id))
    assert len(connect_calls) == 1
    assert result["temporal_dispatch_call_count"] == 0
    assert result["first_execution_run_id"] == _FAKE_RUN_ID


def test_dispatch_task_is_fail_closed_when_disabled(settings):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = False
    org, _run, cand, _evidence, _entity, _now = _search_graph("task-disabled")
    intent = _stage(org, cand)
    with pytest.raises(RuntimeError, match="DOWNSTREAM_TARGET_DISABLED"):
        runtime_tasks.dispatch_downstream_target_task(str(intent.id))


def test_reconcile_enqueues_due_intents(settings, monkeypatch):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    org, _run, cand, _evidence, _entity, _now = _search_graph("task-reconcile")
    intent = _stage(org, cand)

    enqueued = []
    monkeypatch.setattr(
        runtime_tasks,
        "dispatch_downstream_target_task",
        SimpleNamespace(delay=lambda intent_id: enqueued.append(intent_id)),
    )

    result = runtime_tasks.reconcile_downstream_target_dispatches_task(limit=10)

    assert result["enqueued_dispatch_count"] == 1
    assert enqueued == [str(intent.id)]


def test_reconcile_is_fail_closed_when_disabled(settings, monkeypatch):
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = False
    org, _run, cand, _evidence, _entity, _now = _search_graph("task-reconcile-disabled")
    _stage(org, cand)

    enqueued = []
    monkeypatch.setattr(
        runtime_tasks,
        "dispatch_downstream_target_task",
        SimpleNamespace(delay=lambda intent_id: enqueued.append(intent_id)),
    )

    result = runtime_tasks.reconcile_downstream_target_dispatches_task(limit=10)

    assert result["enqueued_dispatch_count"] == 0
    assert enqueued == []


def test_dispatch_operation_stages_and_enqueues_idempotently():
    org, _run, cand, _evidence, _entity, now = _search_graph("op-dispatch")
    enqueued = []

    def _enqueue(intent_id):
        enqueued.append(intent_id)

    first = dispatch_downstream_target_v1(
        organization_id=str(org.id),
        candidate_observation_id=str(cand.id),
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        produced_at=now,
        enqueue=_enqueue,
    )

    assert first.workflow_id == f"downstream-target:{org.id}:{cand.id}"
    assert enqueued == [str(first.id)]
    assert DownstreamTargetDispatchIntent.objects.count() == 1

    # Re-dispatch the same candidate: the outbox row is idempotent, the enqueue
    # repeats (safe — the dispatcher follows the existing Workflow ID).
    second = dispatch_downstream_target_v1(
        organization_id=str(org.id),
        candidate_observation_id=str(cand.id),
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        produced_at=now,
        enqueue=_enqueue,
    )

    assert second.id == first.id
    assert DownstreamTargetDispatchIntent.objects.count() == 1
    assert enqueued == [str(first.id), str(first.id)]
