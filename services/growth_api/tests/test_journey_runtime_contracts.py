from datetime import timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from pydantic_ai.models.function import FunctionModel

from growth_runtime.journey_activities import InMemoryOfflineReplayJourneyPort
from growth_runtime.journey_agents import (
    JOURNEY_AGENT_ACTIVITY_CONFIG,
    JOURNEY_OFFLINE_AGENTS,
)
from growth_runtime.journey_contracts import (
    JOURNEY_AGENT_ORDER,
    JourneyAgentRole,
    JourneyRunInputV1,
)
from growth_runtime.journey_names import JOURNEY_OFFLINE_REPLAY_WORKFLOW_V1
from growth_runtime.journey_runtime import (
    JOURNEY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES,
    JOURNEY_OFFLINE_REPLAY_PROFILE,
    _journey_build_sources,
    assert_journey_offline_replay_registry,
    journey_offline_replay_build_id,
)
from tests.journey_runtime_fixtures import journey_run_input


def test_journey_run_contract_is_ref_only_and_strict() -> None:
    value = journey_run_input()
    payload = value.model_dump(mode="json")

    assert payload["execution_mode"] == "DRY_RUN"
    assert payload["expected_account_count"] == 8
    assert payload["expected_delivery_count"] == 6
    assert "accounts" not in payload
    assert "documents" not in payload
    assert "credentials" not in payload
    with pytest.raises(ValidationError):
        JourneyRunInputV1.model_validate({**payload, "execution_mode": "LIVE"})
    with pytest.raises(ValidationError):
        JourneyRunInputV1.model_validate({**payload, "expected_account_count": 7})
    with pytest.raises(ValidationError):
        JourneyRunInputV1.model_validate({**payload, "secret": "forbidden"})


def test_journey_worker_registry_is_fixed_four_role_simulation_only() -> None:
    assert_journey_offline_replay_registry()
    assert JOURNEY_AGENT_ORDER == (
        JourneyAgentRole.ACCOUNT_RESEARCHER,
        JourneyAgentRole.CONTENT_SPECIALIST,
        JourneyAgentRole.EXPERIMENT_MANAGER,
        JourneyAgentRole.ENGAGEMENT_AGENT,
    )
    assert len(JOURNEY_OFFLINE_REPLAY_PROFILE.provider_names) == 4
    assert JOURNEY_OFFLINE_REPLAY_PROFILE.customer_side_effects_enabled is False
    assert JOURNEY_OFFLINE_REPLAY_PROFILE.live_credentials_loaded is False
    assert [type(agent.model) for agent in JOURNEY_OFFLINE_AGENTS] == [FunctionModel] * 4
    assert JOURNEY_AGENT_ACTIVITY_CONFIG["schedule_to_close_timeout"] == timedelta(seconds=20)
    assert JOURNEY_AGENT_ACTIVITY_CONFIG["retry_policy"].maximum_attempts == 2
    assert JOURNEY_OFFLINE_REPLAY_WORKFLOW_V1.endswith("offline_replay.v1")


def test_journey_build_identity_covers_domain_and_provider_sources(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_JOURNEY_RUNTIME_BUILD_ID", raising=False)
    service_root = Path(__file__).resolve().parents[1]
    paths = tuple(
        source.relative_to(service_root).as_posix()
        for source in _journey_build_sources(service_root)
    )
    assert paths == tuple(sorted(set(paths)))
    assert {
        "growth_runtime/journey_workflows.py",
        "journeys/policies.py",
        "providers/contracts.py",
        "experiments/models.py",
        "pyproject.toml",
        "uv.lock",
    }.issubset(paths)
    for package in JOURNEY_OFFLINE_REPLAY_LOCAL_SOURCE_PACKAGES:
        assert any(path.startswith(f"{package}/") for path in paths)
    assert journey_offline_replay_build_id().startswith("slice3-journey-")


@pytest.mark.asyncio
async def test_in_memory_journey_port_is_idempotent_and_zero_side_effect() -> None:
    value = journey_run_input()
    port = InMemoryOfflineReplayJourneyPort()
    first = await port.admit_run(value)
    second = await port.admit_run(value)
    assert first == second
    assert first.admitted is True
    assert port.external_side_effect_count == 0
