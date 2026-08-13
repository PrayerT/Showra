from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.test import RequestFactory
from django.utils import timezone

from common.exceptions import GrowthConflict, GrowthPreconditionFailed
from common.idempotency import require_if_match_version
from organizations.models import Organization, OrganizationType
from organizations.services import create_organization
from portfolio.models import (
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    AgentArtifact,
    ExecutionProfile,
    IdempotencyRecord,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeDesiredState,
    RuntimeObservedState,
    RuntimeOutboxMessage,
    TeamEvent,
    TeamEventStatus,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
    TeamRunTriggerType,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from team_runtime.services import apply_supervisor_snapshot
from teams.models import CompanyGrowthTeam, ExecutionMode, MandateStatus, TeamStatus
from teams.services import (
    activate_growth_mandate,
    cancel_team_run,
    control_team,
    create_growth_mandate,
    create_mandate_version,
    provision_company_growth_team,
    set_growth_mandate_status,
    start_team,
    update_draft_mandate,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def actor():
    return get_user_model().objects.create_user(
        username=f"growth-owner-{uuid4()}@example.com",
        email="growth-owner@example.com",
        password="test-password",
    )


def _create_organization(*, actor, slug: str):
    return create_organization(
        actor=actor,
        name=slug,
        slug=slug,
        organization_type=OrganizationType.SUPPLIER,
        request_id=f"create-{slug}",
    )


def _create_mandate(*, organization, actor, status: str = MandateStatus.DRAFT):
    mandate = create_growth_mandate(
        organization=organization,
        actor=actor,
        values={
            "execution_mode": ExecutionMode.DRY_RUN,
            "budget_period": "MANDATE",
            "allowed_regions": ["CN-JS"],
            "daily_delivery_limit": 10,
            "total_budget": "1000.00",
            "max_followups": 1,
        },
    )
    if status == MandateStatus.ACTIVE:
        mandate = activate_growth_mandate(
            organization=organization,
            mandate_id=mandate.id,
            actor=actor,
        )
    return mandate


def _create_active_offline_scenario(*, organization, slug: str) -> SimulationScenario:
    scenario = SimulationScenario(
        organization=organization,
        name=f"{slug} scenario",
        version=1,
        execution_mode=ExecutionMode.DRY_RUN,
        execution_profile=ScenarioExecutionProfile.OFFLINE_REPLAY,
        seed=7,
        portfolio_manifest_ref=f"fixture://{slug}/manifest.v1.json",
        portfolio_manifest_hash=f"sha256:{'1' * 64}",
        expected_product_count=1,
        provider_fixture_versions={"catalog": "offline-v1"},
        clock_origin=timezone.now(),
        content_hash=f"sha256:{'2' * 64}",
        status=SimulationScenarioStatus.ACTIVE,
        validated_at=timezone.now(),
    )
    # This control-plane test exercises immutable profile/scenario fencing, not
    # the separate manifest-import validator.  bulk_create preserves that
    # boundary without fabricating a ProductSnapshot graph here.
    SimulationScenario.objects.bulk_create([scenario])
    return scenario


def _snapshot(*, binding, status: str, workflow_run_id: str):
    return {
        "organization_id": str(binding.organization_id),
        "team_id": str(binding.team_id),
        "runtime_binding_id": str(binding.id),
        "activation_epoch": binding.activation_epoch,
        "binding_generation": binding.generation,
        "last_applied_revision": binding.last_domain_revision,
        "causal_ordering_enabled": True,
        "status": status,
        "workflow_run_id": workflow_run_id,
    }


def test_organization_creation_auto_provisions_one_idempotent_team(actor):
    organization = _create_organization(actor=actor, slug="auto-provision-team")

    team = CompanyGrowthTeam.objects.get(organization=organization)
    assert team.status == TeamStatus.READY
    assert team.agent_roster_version

    replay = provision_company_growth_team(
        organization=organization,
        agent_roster_version="must-not-replace-existing-roster",
    )
    assert replay.id == team.id
    assert CompanyGrowthTeam.objects.filter(organization=organization).count() == 1
    replay.refresh_from_db()
    assert replay.agent_roster_version == team.agent_roster_version


def test_growth_control_plane_rejects_non_supplier_organization(actor):
    organization = Organization.objects.create(
        name="Platform tenant",
        slug="platform-tenant",
        type=OrganizationType.PLATFORM,
    )

    with pytest.raises(GrowthConflict) as error:
        provision_company_growth_team(organization=organization, actor=actor)

    assert error.value.get_codes() == "supplier_organization_required"
    assert not CompanyGrowthTeam.objects.filter(organization=organization).exists()


def test_mandate_draft_if_match_versioning_and_activation(actor):
    organization = _create_organization(actor=actor, slug="mandate-lifecycle")
    mandate = _create_mandate(organization=organization, actor=actor)
    assert mandate.status == MandateStatus.DRAFT
    assert mandate.version == 1

    request = RequestFactory().patch("/growth-mandates/1", HTTP_IF_MATCH='W/"1"')
    expected_version = require_if_match_version(request)
    updated = update_draft_mandate(
        organization=organization,
        mandate_id=mandate.id,
        expected_version=expected_version,
        actor=actor,
        values={"daily_delivery_limit": 5},
    )
    assert updated.id == mandate.id
    assert updated.version == 2
    assert updated.daily_delivery_limit == 5

    with pytest.raises(GrowthPreconditionFailed) as stale:
        update_draft_mandate(
            organization=organization,
            mandate_id=mandate.id,
            expected_version=1,
            actor=actor,
            values={"daily_delivery_limit": 6},
        )
    assert stale.value.status_code == 412
    assert stale.value.get_codes() == "mandate_version_mismatch"

    active = activate_growth_mandate(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
    )
    assert active.status == MandateStatus.ACTIVE
    assert active.activated_by_id == actor.id
    assert active.activated_at is not None

    with pytest.raises(GrowthConflict) as update_active:
        update_draft_mandate(
            organization=organization,
            mandate_id=mandate.id,
            expected_version=active.version,
            actor=actor,
            values={"daily_delivery_limit": 7},
        )
    assert update_active.value.get_codes() == "mandate_not_draft"

    successor = create_mandate_version(
        organization=organization,
        mandate_id=active.id,
        actor=actor,
        overrides={"daily_delivery_limit": 8},
    )
    assert successor.status == MandateStatus.DRAFT
    assert successor.version == 3
    assert successor.supersedes_id == active.id
    assert successor.daily_delivery_limit == 8

    activate_growth_mandate(
        organization=organization,
        mandate_id=successor.id,
        actor=actor,
    )
    active.refresh_from_db()
    successor.refresh_from_db()
    assert active.status == MandateStatus.SUPERSEDED
    assert successor.status == MandateStatus.ACTIVE


def test_stale_draft_mandate_cannot_supersede_a_newer_version(actor):
    organization = _create_organization(actor=actor, slug="mandate-stale-activation")
    first = _create_mandate(organization=organization, actor=actor)
    second = create_mandate_version(
        organization=organization,
        mandate_id=first.id,
        actor=actor,
    )
    third = create_mandate_version(
        organization=organization,
        mandate_id=first.id,
        actor=actor,
    )

    with pytest.raises(GrowthConflict) as stale:
        activate_growth_mandate(
            organization=organization,
            mandate_id=second.id,
            actor=actor,
        )

    assert stale.value.get_codes() == "mandate_stale_version"
    third.refresh_from_db()
    assert third.status == MandateStatus.DRAFT


def test_start_creates_complete_fenced_runtime_probe_graph(actor):
    organization = _create_organization(actor=actor, slug="start-runtime-probe")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )

    command = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="start-runtime-probe-1",
    )

    binding = TeamRuntimeBinding.objects.get(id=command.runtime_binding_id)
    team_run = TeamRun.objects.get(id=command.team_run_id)
    work_item = TeamWorkItem.objects.get(team_run=team_run)
    outbox = RuntimeOutboxMessage.objects.get(command=command)
    event = TeamEvent.objects.get(source_event_id=f"runtime-command:{command.id}")
    team = CompanyGrowthTeam.objects.get(organization=organization)

    assert command.command_type == RuntimeCommandType.START
    assert command.status == RuntimeCommandStatus.OUTBOXED
    assert command.target_generation == binding.generation
    assert outbox.status == OutboxStatus.PENDING
    assert outbox.runtime_binding_id == binding.id
    assert event.status == TeamEventStatus.ACCEPTED
    assert event.target_runtime_binding_id == binding.id
    assert event.target_generation == binding.generation
    assert team.active_runtime_binding_id == binding.id
    assert team.status == TeamStatus.ACTIVE

    assert binding.execution_mode == ExecutionMode.DRY_RUN
    assert binding.execution_profile == ExecutionProfile.RUNTIME_PROBE
    assert binding.simulation is False
    assert binding.scenario_id is None
    assert binding.scenario_version is None
    assert binding.scenario_content_hash == ""
    assert binding.desired_state == RuntimeDesiredState.RUNNING
    assert binding.observed_state == RuntimeObservedState.PROVISIONED

    assert team_run.execution_mode == ExecutionMode.DRY_RUN
    assert team_run.simulation is False
    assert team_run.scenario_id is None
    assert team_run.status == TeamRunStatus.QUEUED
    assert team_run.trigger_type == TeamRunTriggerType.ACTIVATION
    assert team_run.trigger_event_id == event.id
    assert work_item.status == TeamWorkItemStatus.QUEUED
    assert work_item.work_type == "RUNTIME_PROBE"
    assert work_item.simulation is False
    assert work_item.scenario_id is None
    assert IdempotencyRecord.objects.filter(
        organization=organization,
        idempotency_key="start-runtime-probe-1",
        target_entity_id=command.id,
    ).exists()
    assert AgentArtifact.objects.filter(organization=organization).count() == 0


def test_start_creates_explicit_offline_replay_binding_and_root_outbox(actor):
    organization = _create_organization(actor=actor, slug="start-offline-autopilot")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    scenario = _create_active_offline_scenario(
        organization=organization,
        slug="start-offline-autopilot",
    )

    command = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="start-offline-autopilot-1",
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        scenario_id=scenario.id,
    )

    binding = command.runtime_binding
    outbox = RuntimeOutboxMessage.objects.get(command=command)
    assert binding.execution_profile == ExecutionProfile.OFFLINE_REPLAY
    assert binding.execution_mode == ExecutionMode.DRY_RUN
    assert binding.simulation is True
    assert binding.scenario_id == scenario.id
    assert binding.scenario_version == scenario.version
    assert binding.scenario_content_hash == scenario.content_hash
    assert binding.task_queue == "showra-growth-portfolio-offline-replay-v1"
    assert binding.workflow_id.endswith(":v1")
    assert command.team_run_id is None
    assert command.payload["execution_profile"] == ExecutionProfile.OFFLINE_REPLAY
    assert command.payload["scenario_id"] == str(scenario.id)
    assert outbox.workflow_id == binding.workflow_id
    assert TeamRun.objects.filter(runtime_binding=binding).count() == 0


def test_start_can_attach_one_root_command_to_matching_legacy_business_binding(actor):
    organization = _create_organization(actor=actor, slug="attach-offline-autopilot")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    scenario = _create_active_offline_scenario(
        organization=organization,
        slug="attach-offline-autopilot",
    )
    team = mandate.company_growth_team
    binding = TeamRuntimeBinding.objects.create(
        organization=organization,
        execution_mode=ExecutionMode.DRY_RUN,
        simulation=True,
        scenario_id=scenario.id,
        team=team,
        activation_epoch=1,
        scenario_version=scenario.version,
        scenario_content_hash=scenario.content_hash,
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        mandate=mandate,
        mandate_version=mandate.version,
        temporal_namespace="showra-growth-dry-run-v1",
        task_queue="showra-growth-portfolio-offline-replay-v1",
        workflow_id=f"growth-supervisor:legacy-business:{team.id}:v1",
        generation=1,
        desired_state=RuntimeDesiredState.RUNNING,
        observed_state=RuntimeObservedState.RUNNING,
        last_domain_revision=3,
    )
    team.active_runtime_binding = binding
    team.status = TeamStatus.ACTIVE
    team.save(update_fields=["active_runtime_binding", "status", "updated_at"])

    command = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="attach-offline-autopilot-1",
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        scenario_id=scenario.id,
    )
    replay = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="attach-offline-autopilot-1",
        execution_profile=ExecutionProfile.OFFLINE_REPLAY,
        scenario_id=scenario.id,
    )

    assert command.id == replay.id
    assert command.runtime_binding_id == binding.id
    assert command.payload["attach_existing_binding"] is True
    assert (
        RuntimeCommand.objects.filter(
            runtime_binding=binding,
            command_type=RuntimeCommandType.START,
        ).count()
        == 1
    )
    assert RuntimeOutboxMessage.objects.filter(runtime_binding=binding).count() == 1

    with pytest.raises(GrowthConflict) as duplicate_start:
        start_team(
            organization=organization,
            mandate_id=mandate.id,
            actor=actor,
            idempotency_key="attach-offline-autopilot-2",
            execution_profile=ExecutionProfile.OFFLINE_REPLAY,
            scenario_id=scenario.id,
        )
    assert duplicate_start.value.get_codes() == "growth_team_already_running"


def test_command_idempotency_replays_same_request_and_conflicts_on_reuse(actor):
    organization = _create_organization(actor=actor, slug="command-idempotency")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )

    original = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="same-command-key",
    )
    replay = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="same-command-key",
    )

    assert replay.id == original.id
    assert RuntimeCommand.objects.filter(organization=organization).count() == 1
    assert RuntimeOutboxMessage.objects.filter(organization=organization).count() == 1

    with pytest.raises(GrowthConflict) as reused:
        control_team(
            organization=organization,
            actor=actor,
            command_type=RuntimeCommandType.PAUSE,
            idempotency_key="same-command-key",
        )
    assert reused.value.status_code == 409
    assert reused.value.get_codes() == "idempotency_key_reused"


def test_pause_resume_wake_stop_and_nonrunning_wake_rejection(actor):
    organization = _create_organization(actor=actor, slug="team-control-state")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    start = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="control-start",
    )
    binding = start.runtime_binding
    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=_snapshot(binding=binding, status="RUNNING", workflow_run_id="run-start"),
    )

    pause = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.PAUSE,
        idempotency_key="control-pause",
    )
    binding.refresh_from_db()
    assert pause.expected_state == RuntimeObservedState.PAUSED
    assert binding.desired_state == RuntimeDesiredState.PAUSED
    assert CompanyGrowthTeam.objects.get(id=binding.team_id).status == TeamStatus.PAUSED
    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=_snapshot(binding=binding, status="PAUSED", workflow_run_id="run-pause"),
    )

    resume = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.RESUME,
        idempotency_key="control-resume",
    )
    binding.refresh_from_db()
    assert resume.expected_state == RuntimeObservedState.RUNNING
    assert binding.desired_state == RuntimeDesiredState.RUNNING
    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=_snapshot(binding=binding, status="RUNNING", workflow_run_id="run-resume"),
    )
    initial_run = start.team_run
    initial_run.status = TeamRunStatus.COMPLETED
    initial_run.completed_at = timezone.now()
    initial_run.save(update_fields=["status", "completed_at", "updated_at"])

    run_count = TeamRun.objects.filter(runtime_binding=binding).count()
    wake = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.WAKE,
        idempotency_key="control-wake",
    )
    assert wake.team_run is not None
    assert wake.team_run.trigger_type == TeamRunTriggerType.MANUAL_WAKE
    assert TeamRun.objects.filter(runtime_binding=binding).count() == run_count + 1

    stop = control_team(
        organization=organization,
        actor=actor,
        command_type=RuntimeCommandType.STOP,
        idempotency_key="control-stop",
    )
    binding.refresh_from_db()
    assert stop.expected_state == RuntimeObservedState.STOPPED
    assert binding.desired_state == RuntimeDesiredState.STOPPED
    with pytest.raises(GrowthConflict) as stopping_cancel:
        cancel_team_run(
            organization=organization,
            team_run_id=wake.team_run_id,
            actor=actor,
            idempotency_key="cancel-after-stop",
        )
    assert stopping_cancel.value.get_codes() == "growth_team_stopping"
    apply_supervisor_snapshot(
        binding_id=binding.id,
        snapshot=_snapshot(binding=binding, status="STOPPED", workflow_run_id="run-stop"),
    )
    binding.refresh_from_db()
    team = CompanyGrowthTeam.objects.get(id=binding.team_id)
    assert binding.observed_state == RuntimeObservedState.STOPPED
    assert binding.stopped_at is not None
    assert team.status == TeamStatus.READY
    assert team.active_runtime_binding_id is None

    with pytest.raises(GrowthConflict) as not_running:
        control_team(
            organization=organization,
            actor=actor,
            command_type=RuntimeCommandType.WAKE,
            idempotency_key="wake-after-stop",
        )
    assert not_running.value.get_codes() == "growth_team_not_running"


def test_activating_new_mandate_version_stops_the_pinned_old_runtime(actor):
    organization = _create_organization(actor=actor, slug="mandate-switch-stop")
    original = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    start = start_team(
        organization=organization,
        mandate_id=original.id,
        actor=actor,
        idempotency_key="mandate-switch-start",
    )
    binding = start.runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    successor = create_mandate_version(
        organization=organization,
        mandate_id=original.id,
        actor=actor,
        overrides={"daily_delivery_limit": 3},
        idempotency_key="mandate-switch-version",
    )

    activated = activate_growth_mandate(
        organization=organization,
        mandate_id=successor.id,
        actor=actor,
        idempotency_key="mandate-switch-activate",
    )
    replay = activate_growth_mandate(
        organization=organization,
        mandate_id=successor.id,
        actor=actor,
        idempotency_key="mandate-switch-activate",
    )

    original.refresh_from_db()
    binding.refresh_from_db()
    team = CompanyGrowthTeam.objects.get(pk=binding.team_id)
    stop_commands = RuntimeCommand.objects.filter(
        runtime_binding=binding,
        command_type=RuntimeCommandType.STOP,
    )
    assert replay.id == activated.id
    assert original.status == MandateStatus.SUPERSEDED
    assert activated.status == MandateStatus.ACTIVE
    assert binding.desired_state == RuntimeDesiredState.STOPPED
    assert team.status == TeamStatus.PAUSED
    assert team.pause_reason == "MANDATE_SUPERSEDED"
    assert stop_commands.count() == 1
    assert stop_commands.get().payload["activated_mandate_id"] == str(successor.id)


def test_paused_mandate_cannot_be_bypassed_by_direct_team_resume(actor):
    organization = _create_organization(actor=actor, slug="paused-mandate-fence")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    start = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="paused-mandate-start",
    )
    start.runtime_binding.observed_state = RuntimeObservedState.RUNNING
    start.runtime_binding.save(update_fields=["observed_state", "updated_at"])

    change = set_growth_mandate_status(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        target_status=MandateStatus.PAUSED,
        idempotency_key="paused-mandate-command",
    )
    assert change.runtime_command.command_type == RuntimeCommandType.PAUSE

    with pytest.raises(GrowthConflict) as blocked:
        control_team(
            organization=organization,
            actor=actor,
            command_type=RuntimeCommandType.RESUME,
            idempotency_key="forbidden-direct-resume",
        )
    assert blocked.value.get_codes() == "active_mandate_required"


def test_pause_and_stop_close_private_preview_eligibility_before_control(actor) -> None:
    organization = _create_organization(actor=actor, slug="private-preview-control-fence")
    mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    start = start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key="private-preview-control-start",
    )
    start.runtime_binding.observed_state = RuntimeObservedState.RUNNING
    start.runtime_binding.save(update_fields=["observed_state", "updated_at"])

    with patch(
        "teams.services._close_controlled_private_pages_for_control_transition"
    ) as close_pages:
        set_growth_mandate_status(
            organization=organization,
            mandate_id=mandate.id,
            actor=actor,
            target_status=MandateStatus.PAUSED,
            idempotency_key="private-preview-mandate-pause",
        )
        close_pages.assert_called_once_with(
            organization_id=organization.id,
            mandate_id=mandate.id,
            reason_code="MANDATE_PAUSED",
        )
        close_pages.reset_mock()

        control_team(
            organization=organization,
            actor=actor,
            command_type=RuntimeCommandType.STOP,
            idempotency_key="private-preview-runtime-stop",
        )
        close_pages.assert_called_once_with(
            organization_id=organization.id,
            mandate_id=mandate.id,
            reason_code="RUNTIME_STOPPED",
        )


def test_status_change_does_not_control_a_binding_pinned_to_another_mandate(actor):
    organization = _create_organization(actor=actor, slug="mandate-target-fence")
    dry_mandate = _create_mandate(
        organization=organization,
        actor=actor,
        status=MandateStatus.ACTIVE,
    )
    start = start_team(
        organization=organization,
        mandate_id=dry_mandate.id,
        actor=actor,
        idempotency_key="target-fence-start",
    )
    binding = start.runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    other = create_growth_mandate(
        organization=organization,
        actor=actor,
        idempotency_key="target-fence-live-create",
        values={
            "execution_mode": ExecutionMode.LIVE,
            "budget_period": "MANDATE",
            "allowed_regions": ["CN-JS"],
            "daily_delivery_limit": 0,
            "total_budget": "0.00",
            "max_followups": 0,
        },
    )
    other = activate_growth_mandate(
        organization=organization,
        mandate_id=other.id,
        actor=actor,
        idempotency_key="target-fence-live-activate",
    )

    change = set_growth_mandate_status(
        organization=organization,
        mandate_id=other.id,
        actor=actor,
        target_status=MandateStatus.PAUSED,
        idempotency_key="target-fence-live-pause",
    )

    binding.refresh_from_db()
    assert change.runtime_command is None
    assert binding.desired_state == RuntimeDesiredState.RUNNING
    assert not RuntimeCommand.objects.filter(
        runtime_binding=binding,
        command_type=RuntimeCommandType.PAUSE,
    ).exists()
