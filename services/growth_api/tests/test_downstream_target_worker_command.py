from __future__ import annotations

import pytest
from django.core.management.base import CommandError

from growth_runtime.downstream_target_names import (
    DOWNSTREAM_TARGET_TASK_QUEUE_V1,
    EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
)
from growth_runtime.downstream_target_runtime import (
    DOWNSTREAM_TARGET_RUNTIME_PROFILE_V1,
)
from growth_runtime.management.commands import run_growth_downstream_target_worker as command


def test_worker_registry_has_fetch_and_evaluate_lanes_and_no_send_capability() -> None:
    profile = DOWNSTREAM_TARGET_RUNTIME_PROFILE_V1

    assert profile.workflow_name == "showra.growth.downstream-target-workflow.v1"
    assert profile.task_queue == DOWNSTREAM_TARGET_TASK_QUEUE_V1
    assert profile.activity_names == (
        FETCH_DOWNSTREAM_TARGET_ACTIVITY_V1,
        EVALUATE_DOWNSTREAM_TARGET_ACTIVITY_V1,
    )
    assert len(profile.agent_names) == 1
    assert profile.search_provider_names == ()
    assert profile.source_fetch_provider_names == ()
    assert profile.channel_provider_names == ()
    assert profile.send_provider_names == ()
    assert profile.provider_send_enabled is False
    assert profile.customer_side_effects_enabled is False


def test_worker_feature_gate_is_disabled_by_default(settings) -> None:
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = False

    with pytest.raises(CommandError, match="DOWNSTREAM_TARGET_DISABLED"):
        command.Command().handle()


def test_worker_refuses_search_or_smtp_enablement(settings, monkeypatch) -> None:
    settings.GROWTH_DOWNSTREAM_TARGET_ENABLED = True
    monkeypatch.setenv("GROWTH_LIVE_SEARCH_PROVIDER", "unexpected-search-provider")

    with pytest.raises(CommandError, match="refuses Search/channel/send settings"):
        command.Command().handle()
