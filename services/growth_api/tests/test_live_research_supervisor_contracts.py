from __future__ import annotations

import pytest
from pydantic import ValidationError

from growth_runtime.live_research_supervisor_contracts import (
    LiveResearchSupervisorCheckpointV1,
    LiveResearchSupervisorInputV1,
    LiveResearchSupervisorWakeCommandV1,
)
from growth_runtime.live_research_supervisor_names import (
    live_research_supervisor_workflow_id_v1,
    live_research_team_child_workflow_id_v2,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
)


def _run_input(
    *,
    team_run_id: str = "team-run:supervisor-contract:initial",
    runtime_binding_id: str = "runtime-binding:supervisor-contract",
) -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:supervisor-contract",
        team_id="company-growth-team:supervisor-contract",
        runtime_binding_id=runtime_binding_id,
        team_run_id=team_run_id,
        activation_epoch=3,
        binding_generation=5,
        mandate_ref="growth-mandate:supervisor-contract",
        mandate_version=7,
        mandate_content_hash="a" * 64,
        subject_ref="portfolio-snapshot:supervisor-contract",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{team_run_id}:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _workflow_id(run_input: LiveResearchTeamRunInputV1) -> str:
    return live_research_supervisor_workflow_id_v1(
        team_id=run_input.team_id,
        activation_epoch=run_input.activation_epoch,
    )


def _wake(
    run_input: LiveResearchTeamRunInputV1,
    *,
    revision: int = 2,
) -> LiveResearchSupervisorWakeCommandV1:
    return LiveResearchSupervisorWakeCommandV1(
        command_id=f"runtime-command:wake:{revision}",
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        supervisor_workflow_id=_workflow_id(run_input),
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        domain_revision=revision,
        wake_ref=f"team-event:wake:{revision}",
        run_input=run_input,
    )


def test_supervisor_input_freezes_initial_team_run_and_root_lineage() -> None:
    initial = _run_input()
    supervisor = LiveResearchSupervisorInputV1(
        organization_id=initial.organization_id,
        team_id=initial.team_id,
        runtime_binding_id=initial.runtime_binding_id,
        supervisor_workflow_id=_workflow_id(initial),
        activation_epoch=initial.activation_epoch,
        binding_generation=initial.binding_generation,
        mandate_ref=initial.mandate_ref,
        mandate_version=initial.mandate_version,
        mandate_content_hash=initial.mandate_content_hash,
        initial_run_input=initial,
    )

    assert supervisor.initial_run_input.team_run_id == initial.team_run_id
    assert supervisor.execution_mode == "LIVE"
    assert supervisor.execution_profile == "LIVE_SHADOW"
    assert supervisor.checkpoint.pending_wakes == ()


def test_wake_rejects_a_team_run_outside_the_runtime_binding_fence() -> None:
    run_input = _run_input(runtime_binding_id="runtime-binding:wrong")

    with pytest.raises(ValidationError, match="Supervisor control fence"):
        LiveResearchSupervisorWakeCommandV1(
            command_id="runtime-command:wake:wrong-binding",
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id="runtime-binding:expected",
            supervisor_workflow_id=_workflow_id(run_input),
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            domain_revision=2,
            wake_ref="team-event:wake:wrong-binding",
            run_input=run_input,
        )


def test_checkpoint_rejects_duplicate_pending_team_run_refs() -> None:
    next_run = _run_input(team_run_id="team-run:supervisor-contract:next")
    first = _wake(next_run, revision=2)
    second = first.model_copy(
        update={
            "command_id": "runtime-command:wake:3",
            "wake_ref": "team-event:wake:3",
            "domain_revision": 3,
        }
    )

    with pytest.raises(ValidationError, match="pending TeamRun IDs must be unique"):
        LiveResearchSupervisorCheckpointV1(
            initial_run_consumed=True,
            pending_wakes=(first, second),
            seen_command_ids=(first.command_id, second.command_id),
            seen_wake_refs=(first.wake_ref, second.wake_ref),
            accepted_team_run_ids=(next_run.team_run_id,),
            last_applied_revision=3,
        )


def test_contracts_are_closed_and_side_effect_budget_cannot_be_added() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        LiveResearchSupervisorCheckpointV1.model_validate(
            {
                "provider_send_budget": 1,
            }
        )


def test_v2_child_id_normalizes_prefixed_and_raw_runtime_refs() -> None:
    prefixed = live_research_team_child_workflow_id_v2(
        team_id="company-growth-team:7d219fa1",
        activation_epoch=3,
        team_run_id="team-run:10be092a",
    )
    raw = live_research_team_child_workflow_id_v2(
        team_id="7d219fa1",
        activation_epoch=3,
        team_run_id="10be092a",
    )

    assert prefixed == raw
    assert prefixed.endswith("team-run-10be092a:v2")


def test_root_id_normalizes_prefixed_and_raw_team_refs() -> None:
    prefixed = live_research_supervisor_workflow_id_v1(
        team_id="company-growth-team:7d219fa1",
        activation_epoch=3,
    )
    raw = live_research_supervisor_workflow_id_v1(
        team_id="7d219fa1",
        activation_epoch=3,
    )

    assert prefixed == raw
    assert prefixed.endswith("7d219fa1:epoch-3:v1")
