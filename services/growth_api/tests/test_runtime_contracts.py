from datetime import timedelta

import pytest
from pydantic import ValidationError
from pydantic_ai.models.test import TestModel

from growth_runtime.activities import (
    RUNTIME_PROBE_ACTIVITIES,
    record_runtime_probe_recovery,
    runtime_probe_recovery_delay,
)
from growth_runtime.agents import RUNTIME_PROBE_ACTIVITY_CONFIG, runtime_probe_agent
from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.contracts import (
    RuntimeControlCommandV1,
    RuntimeProbeArtifactV1,
    SupervisorInputV1,
    TeamRunInputV1,
    TeamRunRecoveryV1,
)
from growth_runtime.names import (
    COMPANY_GROWTH_SUPERVISOR_WORKFLOW_V1,
    COMPANY_GROWTH_TEAM_RUN_WORKFLOW_V1,
    FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1,
    MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1,
    PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1,
    RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1,
    RUNTIME_CANCEL_COMMAND_SCHEMA_V1,
    RUNTIME_PROBE_AGENT_V1,
    RUNTIME_PROBE_MODEL_ACTIVITY_V1,
    RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1,
    SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1,
    TEAM_RUN_RECOVERY_ACCOUNTING_PATCH_V1,
    TEAM_RUN_RECOVERY_DELAY_PATCH_V1,
)
from growth_runtime.profiles import RUNTIME_PROBE_PROFILE
from growth_runtime.runtime import assert_runtime_probe_registry
from growth_runtime.workflows import (
    RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY,
    RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY,
)


def _probe(**updates: object) -> TeamRunInputV1:
    values: dict[str, object] = {
        "organization_id": "org-alpha",
        "team_id": "team-alpha",
        "runtime_binding_id": "binding-alpha-1",
        "team_run_id": "team-run-alpha-1",
        "work_item_id": "work-item-alpha-1",
        "child_workflow_id": "growth-team-run:alpha:1",
        "activation_epoch": 1,
        "binding_generation": 1,
    }
    values.update(updates)
    return TeamRunInputV1.model_validate(values)


def test_runtime_probe_contract_fails_closed_outside_slice_one_profile() -> None:
    for field, value in (
        ("execution_mode", "LIVE"),
        ("execution_profile", "CONNECTED_AI"),
        ("scenario_id", "scenario-must-not-exist"),
        ("scenario_version", "v1"),
        ("scenario_content_hash", "abc123"),
    ):
        with pytest.raises(ValidationError):
            _probe(**{field: value})

    with pytest.raises(ValidationError):
        _probe(unexpected_business_provider="channel")


def test_supervisor_and_child_scope_must_match() -> None:
    probe = _probe()
    with pytest.raises(ValidationError, match="initial probe scope mismatch"):
        SupervisorInputV1(
            organization_id="org-other",
            team_id=probe.team_id,
            runtime_binding_id=probe.runtime_binding_id,
            activation_epoch=probe.activation_epoch,
            binding_generation=probe.binding_generation,
            initial_probe=probe,
        )


def test_runtime_probe_artifact_requires_all_fixed_safety_checks() -> None:
    with pytest.raises(ValidationError, match="complete fixed set"):
        RuntimeProbeArtifactV1(
            checks=(
                "TEST_MODEL_ONLY",
                "TEST_MODEL_ONLY",
                "NO_BUSINESS_PROVIDERS",
                "NO_CUSTOMER_SIDE_EFFECTS",
            )
        )


def test_registry_contains_only_test_model_and_no_business_provider() -> None:
    assert_runtime_probe_registry()
    assert isinstance(runtime_probe_agent.model, TestModel)
    assert runtime_probe_agent.name == RUNTIME_PROBE_AGENT_V1
    assert RUNTIME_PROBE_PROFILE.agent_names == (RUNTIME_PROBE_AGENT_V1,)
    assert RUNTIME_PROBE_PROFILE.provider_names == ()
    assert RUNTIME_PROBE_PROFILE.customer_side_effects_enabled is False
    assert RUNTIME_PROBE_PROFILE.scenario_required is False


def test_temporal_identifiers_and_activity_limits_are_explicit() -> None:
    assert COMPANY_GROWTH_SUPERVISOR_WORKFLOW_V1 == ("showra.growth.company_growth_supervisor.v1")
    assert COMPANY_GROWTH_TEAM_RUN_WORKFLOW_V1 == "showra.growth.company_growth_team_run.v1"
    assert RUNTIME_PROBE_MODEL_ACTIVITY_V1 == (
        "agent__showra_growth_runtime_probe_v1__model_request"
    )
    assert MARK_RUNTIME_PROBE_STARTED_ACTIVITY_V1 == ("showra.growth.runtime_probe.mark_started.v1")
    assert PERSIST_RUNTIME_PROBE_RESULT_ACTIVITY_V1 == (
        "showra.growth.runtime_probe.persist_result.v1"
    )
    assert FINALIZE_RUNTIME_PROBE_TERMINAL_ACTIVITY_V1 == (
        "showra.growth.runtime_probe.finalize_terminal.v1"
    )
    assert RUNTIME_CANCEL_COMMAND_SCHEMA_V1 == "showra.growth.runtime-cancel-command.v1"
    assert RUNTIME_PROBE_RECOVERY_DELAY_ACTIVITY_V1 == (
        "showra.growth.runtime_probe.recovery_delay.v1"
    )
    assert RECORD_RUNTIME_PROBE_RECOVERY_ACTIVITY_V1 == (
        "showra.growth.runtime_probe.record_recovery.v1"
    )
    assert TEAM_RUN_RECOVERY_DELAY_PATCH_V1 == "showra-growth-team-run-recovery-delay-v1"
    assert TEAM_RUN_RECOVERY_ACCOUNTING_PATCH_V1 == (
        "showra-growth-team-run-recovery-accounting-v1"
    )
    assert SUPERVISOR_SIGNAL_INITIALIZATION_BARRIER_PATCH_V1 == (
        "showra-growth-supervisor-signal-initialization-barrier-v1"
    )
    assert RUNTIME_PROBE_ACTIVITY_CONFIG["start_to_close_timeout"] == timedelta(seconds=10)
    assert RUNTIME_PROBE_ACTIVITY_CONFIG["schedule_to_close_timeout"] == timedelta(seconds=30)
    retry_policy = RUNTIME_PROBE_ACTIVITY_CONFIG["retry_policy"]
    assert retry_policy is not None
    assert retry_policy.maximum_attempts == 2
    assert RUNTIME_PROBE_PERSISTENCE_RETRY_POLICY.maximum_attempts == 3
    assert runtime_probe_recovery_delay in RUNTIME_PROBE_ACTIVITIES
    assert record_runtime_probe_recovery in RUNTIME_PROBE_ACTIVITIES


def test_causal_revision_defaults_keep_legacy_temporal_payloads_decodable() -> None:
    probe = _probe()
    supervisor = SupervisorInputV1(
        organization_id=probe.organization_id,
        team_id=probe.team_id,
        runtime_binding_id=probe.runtime_binding_id,
        activation_epoch=probe.activation_epoch,
        binding_generation=probe.binding_generation,
        initial_probe=probe,
    )
    legacy_control = RuntimeControlCommandV1(
        command_id="legacy-pause",
        organization_id=probe.organization_id,
        team_id=probe.team_id,
        runtime_binding_id=probe.runtime_binding_id,
        activation_epoch=probe.activation_epoch,
        binding_generation=probe.binding_generation,
    )

    assert supervisor.domain_revision == 1
    assert supervisor.checkpoint.last_applied_revision == 0
    assert legacy_control.domain_revision == 0


def test_recovery_delay_defaults_keep_legacy_team_run_inputs_decodable() -> None:
    legacy_payload = _probe().model_dump(mode="json")
    legacy_payload.pop("recovery_delay_seconds")

    assert TeamRunInputV1.model_validate(legacy_payload).recovery_delay_seconds == 0
    assert _probe(recovery_delay_seconds=30).recovery_delay_seconds == 30
    with pytest.raises(ValidationError):
        _probe(recovery_delay_seconds=-1)
    with pytest.raises(ValidationError):
        _probe(recovery_delay_seconds=31)


def test_recovery_count_matches_recovery_activity_retry_budget() -> None:
    probe = _probe()
    recovery_payload = probe.model_dump(exclude={"schema_version"})
    maximum_recoveries = RUNTIME_PROBE_RECOVERY_DELAY_RETRY_POLICY.maximum_attempts - 1

    recovery = TeamRunRecoveryV1(
        **recovery_payload,
        recovery_count=maximum_recoveries,
    )
    assert recovery.recovery_count == 2

    with pytest.raises(ValidationError):
        TeamRunRecoveryV1(
            **recovery_payload,
            recovery_count=maximum_recoveries + 1,
        )


def test_runtime_connection_settings_require_all_three_environment_values() -> None:
    with pytest.raises(RuntimeConfigurationError, match="GROWTH_TEMPORAL_NAMESPACE"):
        RuntimeConnectionSettings.from_environment(
            {
                "GROWTH_TEMPORAL_ADDRESS": "temporal:7233",
                "GROWTH_TEMPORAL_TASK_QUEUE": "showra-growth-runtime-probe-v1",
            }
        )

    settings = RuntimeConnectionSettings.from_environment(
        {
            "GROWTH_TEMPORAL_ADDRESS": "temporal:7233",
            "GROWTH_TEMPORAL_NAMESPACE": "showra-growth-dry-run",
            "GROWTH_TEMPORAL_TASK_QUEUE": "showra-growth-runtime-probe-v1",
        }
    )
    assert settings.address == "temporal:7233"
    assert settings.namespace == "showra-growth-dry-run"
    assert settings.task_queue == "showra-growth-runtime-probe-v1"
