import json
import os
import shutil
import subprocess
import uuid
from io import StringIO
from pathlib import Path

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from audit.models import AuditEvent
from growth_runtime.contracts import (
    RuntimeProbeArtifactV1,
    RuntimeProbeUsageV1,
    TeamRunInputV1,
    TeamRunRecoveryV1,
    TeamRunResultV1,
)
from growth_runtime.management.commands.run_growth_worker_recovery_probe import (
    CONTROL_ACTOR_USERNAME,
    ORGANIZATION_SLUG,
    RECOVERY_DELAY_SECONDS,
    Command,
)
from organizations.models import Membership, Organization, OrganizationType
from team_runtime.models import (
    AgentArtifact,
    OutboxStatus,
    RuntimeCommand,
    RuntimeCommandStatus,
    RuntimeCommandType,
    RuntimeObservedState,
    TeamRun,
    TeamRunStatus,
    TeamRuntimeBinding,
)
from team_runtime.services import (
    mark_runtime_probe_started,
    persist_runtime_probe_result,
    record_runtime_probe_recovery,
)
from teams.models import CompanyGrowthTeam, ExecutionMode, GrowthMandate
from teams.services import authorize_and_start_team, create_growth_mandate

REPO_ROOT = Path(__file__).resolve().parents[3]
RUNTIME_PROBE_CHECKS = (
    "TEST_MODEL_ONLY",
    "TEMPORAL_DURABILITY_ACTIVE",
    "NO_BUSINESS_PROVIDERS",
    "NO_CUSTOMER_SIDE_EFFECTS",
)


def _control_plane_counts():
    return {
        "users": get_user_model().objects.count(),
        "organizations": Organization.objects.count(),
        "memberships": Membership.objects.count(),
        "teams": CompanyGrowthTeam.objects.count(),
        "mandates": GrowthMandate.objects.count(),
        "commands": RuntimeCommand.objects.count(),
        "audits": AuditEvent.objects.count(),
    }


def _run_input(command: RuntimeCommand) -> TeamRunInputV1:
    team_run = command.team_run
    binding = command.runtime_binding
    work_item = team_run.work_items.get()
    return TeamRunInputV1(
        organization_id=str(command.organization_id),
        team_id=str(command.team_id),
        runtime_binding_id=str(binding.id),
        team_run_id=str(team_run.id),
        work_item_id=str(work_item.id),
        child_workflow_id=team_run.child_workflow_id,
        activation_epoch=binding.activation_epoch,
        binding_generation=binding.generation,
        recovery_delay_seconds=RECOVERY_DELAY_SECONDS,
    )


def _complete_probe(
    command: RuntimeCommand,
    *,
    recovery_count: int = 1,
) -> AgentArtifact:
    run_input = _run_input(command)
    mark_runtime_probe_started(run_input=run_input)
    if recovery_count:
        record_runtime_probe_recovery(
            recovery=TeamRunRecoveryV1(
                **run_input.model_dump(exclude={"schema_version"}),
                recovery_count=recovery_count,
            )
        )
    return persist_runtime_probe_result(
        result=TeamRunResultV1(
            organization_id=run_input.organization_id,
            team_id=run_input.team_id,
            runtime_binding_id=run_input.runtime_binding_id,
            team_run_id=run_input.team_run_id,
            work_item_id=run_input.work_item_id,
            activation_epoch=run_input.activation_epoch,
            binding_generation=run_input.binding_generation,
            artifact=RuntimeProbeArtifactV1(checks=RUNTIME_PROBE_CHECKS),
            usage=RuntimeProbeUsageV1(
                request_count=1,
                input_tokens=32,
                output_tokens=16,
                tool_call_count=0,
            ),
        )
    )


def _fake_runtime_delivery(command: RuntimeCommand) -> None:
    now = timezone.now()
    RuntimeCommand.objects.filter(pk=command.pk).update(
        status=RuntimeCommandStatus.DELIVERED,
        delivered_at=now,
    )
    command.outbox_messages.update(
        status=OutboxStatus.DELIVERED,
        delivered_at=now,
        leased_until=None,
    )
    if command.command_type == RuntimeCommandType.START:
        team_run = TeamRun.objects.get(pk=command.team_run_id)
        assert team_run.limits["recovery_delay_seconds"] == RECOVERY_DELAY_SECONDS
        TeamRun.objects.filter(pk=team_run.pk).update(
            status=TeamRunStatus.RUNNING,
            started_at=now,
        )
    elif command.command_type == RuntimeCommandType.STOP:
        TeamRuntimeBinding.objects.filter(pk=command.runtime_binding_id).update(
            observed_state=RuntimeObservedState.STOPPED,
            stopped_at=now,
        )


def _create_other_open_team_run(*, status: str) -> TeamRun:
    suffix = uuid.uuid4().hex[:12]
    actor = get_user_model().objects.create_user(
        username=f"other-recovery-runtime-{suffix}@example.com",
        email=f"other-recovery-runtime-{suffix}@example.com",
        password="test-password",
    )
    organization = Organization.objects.create(
        name=f"Other recovery runtime {suffix}",
        slug=f"other-recovery-runtime-{suffix}",
        type=OrganizationType.SUPPLIER,
    )
    mandate = create_growth_mandate(
        organization=organization,
        actor=actor,
        values={
            "execution_mode": ExecutionMode.DRY_RUN,
            "budget_period": "RECOVERY_EXCLUSIVITY_TEST",
            "daily_delivery_limit": 0,
            "total_budget": 0,
        },
    )
    command = authorize_and_start_team(
        organization=organization,
        mandate_id=mandate.id,
        actor=actor,
        idempotency_key=f"other-recovery-runtime-{suffix}:start",
    )
    TeamRun.objects.filter(pk=command.team_run_id).update(status=status)
    return TeamRun.objects.get(pk=command.team_run_id)


def test_worker_recovery_command_rejects_non_uuid_probe_id():
    with pytest.raises(CommandError, match="must be a UUID"):
        call_command(
            "run_growth_worker_recovery_probe",
            "preflight",
            probe_id="not-a-uuid",
        )


def test_worker_recovery_script_kills_only_the_validated_child_pid():
    source = (REPO_ROOT / "scripts" / "growth" / "worker-recovery-check.sh").read_text()

    assert 'child_parent="$(ps -p "$child_pid" -o ppid=' in source
    assert 'if [ "$child_parent" != "$wrapper_pid" ]' in source
    assert 'kill -KILL "$child_pid"' in source
    assert 'assert_single_local_worker_child "$child_pid"' in source
    assert source.index('assert_single_local_worker_child "$child_pid"') < source.index(
        'kill -KILL "$child_pid"'
    )
    assert source.index("stat -c '%u %h'") < source.index("stat -f '%u %l'")
    assert 'if [ "$owner" != "$(id -u)" ] || [ "$link_count" != "1" ]' in source
    assert source.index("recovery_attempt_started=true") < source.index("run_probe_command prepare")
    assert '[ "$recovery_attempt_started" = true ]' in source
    assert "probe_id=${probe_id}" in source
    assert "stop_recovery_worker" in source
    assert "nohup" not in source
    assert "pkill" not in source
    assert "killall" not in source


def test_worker_recovery_trap_recovers_when_prepare_takes_worker_down(
    tmp_path: Path,
) -> None:
    fake_repo = tmp_path / "repo"
    fake_scripts = fake_repo / "scripts" / "growth"
    fake_scripts.mkdir(parents=True)
    recovery_script = fake_scripts / "worker-recovery-check.sh"
    shutil.copyfile(
        REPO_ROOT / "scripts" / "growth" / "worker-recovery-check.sh",
        recovery_script,
    )
    recovery_script.chmod(0o755)
    (fake_scripts / "runtime-env.sh").write_text("#!/usr/bin/env bash\n")
    fake_growth_api = fake_repo / "services" / "growth_api"
    fake_growth_api.mkdir(parents=True)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    healthy_marker = tmp_path / "worker-healthy"
    worker_pid_file = tmp_path / "fake-worker.pid"
    worker_start_marker = tmp_path / "worker-started"
    cleanup_marker = tmp_path / "cleanup-ran"
    healthy_marker.touch()

    fake_worker_wrapper = fake_scripts / "agent-worker.sh"
    fake_worker_wrapper.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"healthy_marker={str(healthy_marker)!r}\n"
        f"worker_pid_file={str(worker_pid_file)!r}\n"
        f"worker_start_marker={str(worker_start_marker)!r}\n"
        'case "${1:-}" in\n'
        '  health) [ -f "$healthy_marker" ] ;;\n'
        "  run)\n"
        '    printf "%s\\n" "$$" > "$worker_pid_file"\n'
        '    touch "$worker_start_marker" "$healthy_marker"\n'
        '    trap \'rm -f "$healthy_marker" "$worker_pid_file"; exit 0\' TERM INT\n'
        "    while :; do sleep 0.1; done\n"
        "    ;;\n"
        "  stop)\n"
        '    if [ -f "$worker_pid_file" ]; then\n'
        '      kill "$(cat "$worker_pid_file")" 2>/dev/null || true\n'
        "    fi\n"
        '    rm -f "$healthy_marker"\n'
        "    ;;\n"
        "esac\n"
    )
    fake_worker_wrapper.chmod(0o755)

    fake_uv = fake_bin / "uv"
    fake_uv.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"healthy_marker={str(healthy_marker)!r}\n"
        f"cleanup_marker={str(cleanup_marker)!r}\n"
        'case " $* " in\n'
        '  *" preflight "*) exit 0 ;;\n'
        '  *" prepare "*) rm -f "$healthy_marker"; exit 42 ;;\n'
        '  *" cleanup "*) touch "$cleanup_marker"; exit 0 ;;\n'
        "esac\n"
        "exit 0\n"
    )
    fake_uv.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "TMPDIR": str(tmp_path),
            "GROWTH_WORKER_RECOVERY_PROBE_ID": "00000000-0000-4000-8000-000000000001",
            "GROWTH_WORKER_RECOVERY_TIMEOUT": "10",
        }
    )
    result = subprocess.run(
        ["bash", str(recovery_script)],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=10,
    )

    assert result.returncode == 42
    assert worker_start_marker.exists()
    assert cleanup_marker.exists()
    assert not healthy_marker.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("status", [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING])
def test_preflight_requires_global_exclusivity_across_organizations(status):
    other_run = _create_other_open_team_run(status=status)

    with pytest.raises(CommandError, match="requires exclusive runtime ownership") as exc_info:
        call_command(
            "run_growth_worker_recovery_probe",
            "preflight",
            probe_id=str(uuid.uuid4()),
        )

    message = str(exc_info.value)
    assert str(other_run.id) in message
    assert status in message


@pytest.mark.django_db
def test_prepare_is_idempotent_and_leaves_probe_running_before_kill(monkeypatch):
    monkeypatch.setattr(Command, "_deliver", staticmethod(_fake_runtime_delivery))
    probe_id = str(uuid.uuid4())

    preflight_output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "preflight",
        probe_id=probe_id,
        stdout=preflight_output,
    )
    assert json.loads(preflight_output.getvalue())["status"] == "ready"

    first_output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "prepare",
        probe_id=probe_id,
        settle_seconds=0.2,
        stdout=first_output,
    )
    second_output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "prepare",
        probe_id=probe_id,
        settle_seconds=0.2,
        stdout=second_output,
    )

    first = json.loads(first_output.getvalue())
    second = json.loads(second_output.getvalue())
    assert first["status"] == "running_before_worker_kill"
    assert second["status"] == "running_before_worker_kill"
    assert first["team_run_id"] == second["team_run_id"]

    organization = Organization.objects.get(slug=ORGANIZATION_SLUG)
    assert GrowthMandate.objects.filter(organization=organization).count() == 1
    assert TeamRuntimeBinding.objects.filter(organization=organization).count() == 1
    assert (
        TeamRun.objects.filter(
            organization=organization,
            status=TeamRunStatus.RUNNING,
        ).count()
        == 1
    )
    team_run = TeamRun.objects.get(organization=organization)
    assert team_run.limits["recovery_delay_seconds"] == RECOVERY_DELAY_SECONDS
    assert AgentArtifact.objects.filter(team_run=team_run).count() == 0
    assert (
        RuntimeCommand.objects.filter(
            organization=organization,
            command_type=RuntimeCommandType.START,
        ).count()
        == 1
    )


@pytest.mark.django_db
@pytest.mark.parametrize("status", [TeamRunStatus.QUEUED, TeamRunStatus.RUNNING])
def test_prepare_rechecks_global_exclusivity_immediately_before_worker_kill(
    monkeypatch,
    status,
):
    other_runs = []

    def deliver_and_open_other_runtime(command):
        _fake_runtime_delivery(command)
        if command.command_type == RuntimeCommandType.START and not other_runs:
            other_runs.append(_create_other_open_team_run(status=status))

    monkeypatch.setattr(Command, "_deliver", staticmethod(deliver_and_open_other_runtime))
    probe_id = str(uuid.uuid4())

    with pytest.raises(CommandError, match="requires exclusive runtime ownership") as exc_info:
        call_command(
            "run_growth_worker_recovery_probe",
            "prepare",
            probe_id=probe_id,
            settle_seconds=0.2,
        )

    recovery_run = TeamRun.objects.get(organization__slug=ORGANIZATION_SLUG)
    other_run = other_runs[0]
    message = str(exc_info.value)
    assert str(other_run.id) in message
    assert str(recovery_run.id) not in message


@pytest.mark.django_db
@pytest.mark.parametrize("action", ["wait", "cleanup"])
@pytest.mark.parametrize("existing_organization", [False, True])
def test_unknown_probe_lookup_never_provisions_control_plane(action, existing_organization):
    if existing_organization:
        Organization.objects.create(
            name="Existing Recovery Organization",
            slug=ORGANIZATION_SLUG,
            type=OrganizationType.SUPPLIER,
        )
    before = _control_plane_counts()
    probe_id = str(uuid.uuid4())

    for _ in range(2):
        output = StringIO()
        if action == "wait":
            with pytest.raises(CommandError, match="No prepared recovery probe"):
                call_command(
                    "run_growth_worker_recovery_probe",
                    action,
                    probe_id=probe_id,
                    stdout=output,
                )
        else:
            call_command(
                "run_growth_worker_recovery_probe",
                action,
                probe_id=probe_id,
                stdout=output,
            )
            assert json.loads(output.getvalue())["status"] == "not_prepared"

    assert _control_plane_counts() == before
    assert not get_user_model().objects.filter(username=CONTROL_ACTOR_USERNAME).exists()


@pytest.mark.django_db
def test_wait_and_cleanup_are_idempotent_and_preserve_zero_side_effects(monkeypatch):
    monkeypatch.setattr(Command, "_deliver", staticmethod(_fake_runtime_delivery))
    probe_id = str(uuid.uuid4())
    prepare_output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "prepare",
        probe_id=probe_id,
        settle_seconds=0.2,
        stdout=prepare_output,
    )
    prepared = json.loads(prepare_output.getvalue())
    command = RuntimeCommand.objects.get(
        team_run_id=prepared["team_run_id"],
        command_type=RuntimeCommandType.START,
    )
    artifact = _complete_probe(command)

    first_wait = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "wait",
        probe_id=probe_id,
        stdout=first_wait,
    )
    writes_after_first_wait = _control_plane_counts()

    for action in ("wait", "cleanup", "cleanup"):
        output = StringIO()
        call_command(
            "run_growth_worker_recovery_probe",
            action,
            probe_id=probe_id,
            stdout=output,
        )
        expected_status = "recovered" if action == "wait" else "stopped"
        assert json.loads(output.getvalue())["status"] == expected_status

    assert json.loads(first_wait.getvalue())["status"] == "recovered"
    assert _control_plane_counts() == writes_after_first_wait
    assert (
        RuntimeCommand.objects.filter(
            command_type=RuntimeCommandType.START,
        ).count()
        == 1
    )
    assert (
        RuntimeCommand.objects.filter(
            command_type=RuntimeCommandType.STOP,
        ).count()
        == 1
    )
    artifact.refresh_from_db()
    assert artifact.structured_payload["business_provider_call_count"] == 0
    assert artifact.structured_payload["external_side_effect_count"] == 0
    assert AgentArtifact.objects.filter(team_run=command.team_run).count() == 1
    command.team_run.refresh_from_db()
    assert command.team_run.recovery_count == 1


@pytest.mark.django_db
def test_wait_fails_closed_and_stops_probe_if_artifact_reports_side_effect(monkeypatch):
    monkeypatch.setattr(Command, "_deliver", staticmethod(_fake_runtime_delivery))
    probe_id = str(uuid.uuid4())
    output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "prepare",
        probe_id=probe_id,
        settle_seconds=0.2,
        stdout=output,
    )
    command = RuntimeCommand.objects.get(
        team_run_id=json.loads(output.getvalue())["team_run_id"],
        command_type=RuntimeCommandType.START,
    )
    artifact = _complete_probe(command)
    corrupted_payload = dict(artifact.structured_payload)
    corrupted_payload["external_side_effect_count"] = 1
    AgentArtifact.objects.filter(pk=artifact.pk).update(structured_payload=corrupted_payload)

    with pytest.raises(CommandError, match="violated the runtime probe contract"):
        call_command(
            "run_growth_worker_recovery_probe",
            "wait",
            probe_id=probe_id,
        )

    command.runtime_binding.refresh_from_db()
    assert command.runtime_binding.observed_state == RuntimeObservedState.STOPPED
    assert (
        RuntimeCommand.objects.filter(
            command_type=RuntimeCommandType.STOP,
        ).count()
        == 1
    )


@pytest.mark.django_db
def test_wait_fails_closed_if_probe_completed_without_worker_recovery(monkeypatch):
    monkeypatch.setattr(Command, "_deliver", staticmethod(_fake_runtime_delivery))
    probe_id = str(uuid.uuid4())
    output = StringIO()
    call_command(
        "run_growth_worker_recovery_probe",
        "prepare",
        probe_id=probe_id,
        settle_seconds=0.2,
        stdout=output,
    )
    command = RuntimeCommand.objects.get(
        team_run_id=json.loads(output.getvalue())["team_run_id"],
        command_type=RuntimeCommandType.START,
    )
    _complete_probe(command, recovery_count=0)

    with pytest.raises(CommandError, match="did not record an in-flight Worker recovery"):
        call_command(
            "run_growth_worker_recovery_probe",
            "wait",
            probe_id=probe_id,
        )

    command.team_run.refresh_from_db()
    command.runtime_binding.refresh_from_db()
    assert command.team_run.recovery_count == 0
    assert command.runtime_binding.observed_state == RuntimeObservedState.STOPPED
