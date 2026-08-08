from pathlib import Path

import pytest
from pydantic import ValidationError
from temporalio.exceptions import ApplicationError

from growth_runtime.journey_activities_v2 import (
    InMemoryOfflineReplayProgramJourneyPort,
    ProgramJourneyRuntimeActivitiesV2,
)
from growth_runtime.journey_contracts_v2 import ProgramJourneyRunInputV2
from growth_runtime.journey_names import PROGRAM_JOURNEY_OFFLINE_REPLAY_WORKFLOW_V2
from growth_runtime.journey_runtime import (
    PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE,
    _journey_build_sources,
    assert_program_journey_offline_replay_registry,
    program_journey_offline_replay_build_id,
)
from tests.program_journey_runtime_fixtures import program_journey_run_input


def test_program_journey_contract_is_strict_ref_only_and_fingerprinted() -> None:
    value = program_journey_run_input()
    payload = value.model_dump(mode="json")

    assert payload["schema_version"].endswith(".v2")
    assert payload["parent_kind"] == "GROWTH_PROGRAM"
    assert payload["parent_ref"].startswith("growth-program:")
    assert payload["parent_ref"].endswith(":v1")
    assert payload["parent_fingerprint"] == f"sha256:{'1' * 64}"
    assert payload["campaign_fingerprint"] == f"sha256:{'2' * 64}"
    assert payload["program_memory_ref"].startswith("memory-record:")
    assert payload["program_memory_content_hash"] == f"sha256:{'3' * 64}"
    assert payload["program_memory_version"] == 1
    assert payload["program_memory_expires_at"].endswith("+00:00")
    assert "experiment_ref" not in payload
    assert "accounts" not in payload
    assert "credentials" not in payload

    for key, invalid in (
        ("parent_kind", "MARKET_EXPERIMENT"),
        ("parent_ref", "market-experiment:123:v1"),
        ("parent_fingerprint", "1" * 64),
        ("campaign_fingerprint", "sha256:not-a-digest"),
        ("program_memory_ref", "memory-record:latest"),
        ("program_memory_content_hash", "3" * 64),
        ("program_memory_version", 0),
        ("program_memory_expires_at", "2026-09-05"),
    ):
        with pytest.raises(ValidationError):
            ProgramJourneyRunInputV2.model_validate({**payload, key: invalid})


def test_program_journey_registry_is_distinct_v2_and_zero_side_effect() -> None:
    assert_program_journey_offline_replay_registry()
    assert PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE.parent_kind == "GROWTH_PROGRAM"
    assert PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE.customer_side_effects_enabled is False
    assert PROGRAM_JOURNEY_OFFLINE_REPLAY_PROFILE.live_credentials_loaded is False
    assert PROGRAM_JOURNEY_OFFLINE_REPLAY_WORKFLOW_V2.endswith(".v2")


def test_program_journey_build_identity_covers_v2_sources(monkeypatch) -> None:
    monkeypatch.delenv("GROWTH_PROGRAM_JOURNEY_RUNTIME_BUILD_ID", raising=False)
    service_root = Path(__file__).resolve().parents[1]
    paths = {
        source.relative_to(service_root).as_posix()
        for source in _journey_build_sources(service_root)
    }
    assert {
        "growth_runtime/journey_contracts_v2.py",
        "growth_runtime/journey_activities_v2.py",
        "growth_runtime/journey_workflows_v2.py",
    }.issubset(paths)
    assert program_journey_offline_replay_build_id().startswith("slice4-program-journey-")


@pytest.mark.asyncio
async def test_program_journey_port_replays_admission_without_side_effect() -> None:
    value = program_journey_run_input()
    port = InMemoryOfflineReplayProgramJourneyPort()
    first = await port.admit_run(value)
    second = await port.admit_run(value)
    assert first == second
    assert first.parent_ref == value.parent_ref
    assert first.parent_fingerprint == value.parent_fingerprint
    assert first.campaign_fingerprint == value.campaign_fingerprint
    assert port.external_side_effect_count == 0


@pytest.mark.asyncio
async def test_program_journey_activity_rejects_parent_fence_drift() -> None:
    class DriftedParentPort(InMemoryOfflineReplayProgramJourneyPort):
        async def admit_run(self, run_input):
            receipt = await super().admit_run(run_input)
            return receipt.model_copy(update={"parent_fingerprint": f"sha256:{'9' * 64}"})

    run_input = program_journey_run_input()
    activities = ProgramJourneyRuntimeActivitiesV2(DriftedParentPort())
    with pytest.raises(
        ApplicationError,
        match="immutable parent boundary",
    ):
        await activities.admit_run(run_input)
