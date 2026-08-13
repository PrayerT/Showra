import asyncio
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management.base import CommandError

from growth_runtime.company_names import COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1
from growth_runtime.config import RuntimeConnectionSettings
from growth_runtime.management.commands import run_growth_agent_worker as worker_command
from growth_runtime.management.commands import run_growth_company_worker as company_worker_command
from growth_runtime.management.commands import run_growth_portfolio_worker as company_worker_impl
from growth_runtime.runtime import (
    RUNTIME_PROBE_LOCAL_SOURCE_PACKAGES,
    _runtime_probe_build_sources,
    runtime_probe_build_id,
)
from team_runtime.management.commands import check_growth_worker_drained as drain_command

GROWTH_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = GROWTH_ROOT.parents[1]
AGENT_WORKER_SOURCE = REPO_ROOT / "scripts" / "growth" / "agent-worker.sh"
COMPANY_WORKER_SOURCE = REPO_ROOT / "scripts" / "growth" / "company-worker.sh"
LIVE_RESEARCH_WORKER_SOURCE = REPO_ROOT / "scripts" / "growth" / "live-research-worker.sh"
RUNTIME_ENV_SOURCE = REPO_ROOT / "scripts" / "growth" / "runtime-env.sh"


def _copy_worker_wrapper(tmp_path: Path) -> Path:
    worker_wrapper = tmp_path / "scripts" / "growth" / "agent-worker.sh"
    worker_wrapper.parent.mkdir(parents=True)
    shutil.copyfile(AGENT_WORKER_SOURCE, worker_wrapper)
    return worker_wrapper


def _copy_company_worker_wrappers(tmp_path: Path) -> tuple[Path, Path]:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    company_wrapper = tmp_path / "scripts" / "growth" / "company-worker.sh"
    shutil.copyfile(COMPANY_WORKER_SOURCE, company_wrapper)
    worker_wrapper.chmod(0o755)
    company_wrapper.chmod(0o755)
    return worker_wrapper, company_wrapper


def _copy_live_research_worker_wrapper(tmp_path: Path) -> Path:
    script_dir = tmp_path / "scripts" / "growth"
    script_dir.mkdir(parents=True)
    worker_wrapper = script_dir / "live-research-worker.sh"
    shutil.copyfile(LIVE_RESEARCH_WORKER_SOURCE, worker_wrapper)
    shutil.copyfile(RUNTIME_ENV_SOURCE, script_dir / "runtime-env.sh")
    worker_wrapper.chmod(0o755)
    return worker_wrapper


def _stop_environment(pid_file: Path) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", "/tmp"),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "GROWTH_AGENT_WORKER_PID_FILE": str(pid_file),
        "GROWTH_AGENT_WORKER_FORCE_STOP": "1",
    }


def test_runtime_probe_build_id_covers_slice1_local_dependency_closure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GROWTH_RUNTIME_BUILD_ID", raising=False)
    sources = _runtime_probe_build_sources(GROWTH_ROOT)
    relative_sources = tuple(source.relative_to(GROWTH_ROOT).as_posix() for source in sources)

    assert relative_sources == tuple(sorted(set(relative_sources)))
    assert {
        "audit/models.py",
        "common/exceptions.py",
        "common/models.py",
        "config/settings.py",
        "growth_runtime/activities.py",
        "growth_runtime/supervisor.py",
        "growth_runtime/workflows.py",
        "organizations/models.py",
        "team_runtime/models.py",
        "team_runtime/services.py",
        "teams/models.py",
        "pyproject.toml",
        "uv.lock",
    }.issubset(relative_sources)
    for package_name in RUNTIME_PROBE_LOCAL_SOURCE_PACKAGES:
        expected_package_sources = {
            source.relative_to(GROWTH_ROOT).as_posix()
            for source in (GROWTH_ROOT / package_name).rglob("*.py")
        }
        assert expected_package_sources.issubset(relative_sources)

    first_build_id = runtime_probe_build_id()
    second_build_id = runtime_probe_build_id()
    assert first_build_id == second_build_id
    assert first_build_id.startswith("slice1-runtime-probe-")
    assert len(first_build_id.removeprefix("slice1-runtime-probe-")) == 16


def test_normal_worker_stop_refuses_queued_and_running_team_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeQuery:
        def filter(self, **kwargs):
            captured.update(kwargs)
            return self

        def order_by(self, field):
            assert field == "created_at"
            return self

        def values_list(self, field, *, flat):
            assert (field, flat) == ("id", True)
            return self

        def __getitem__(self, item):
            assert item == slice(None, 10)
            return ["queued-run-id"]

    monkeypatch.setattr(
        drain_command,
        "TeamRun",
        SimpleNamespace(objects=FakeQuery()),
    )

    with pytest.raises(CommandError, match="排队或执行"):
        drain_command.Command().handle()
    assert set(captured["status__in"]) == {
        drain_command.TeamRunStatus.QUEUED,
        drain_command.TeamRunStatus.RUNNING,
    }


def test_normal_worker_stop_scopes_drainage_to_its_task_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeQuery:
        def filter(self, **kwargs):
            captured.update(kwargs)
            return self

        def order_by(self, field):
            assert field == "created_at"
            return self

        def values_list(self, field, *, flat):
            assert (field, flat) == ("id", True)
            return self

        def __getitem__(self, item):
            assert item == slice(None, 10)
            return []

    monkeypatch.setattr(
        drain_command,
        "TeamRun",
        SimpleNamespace(objects=FakeQuery()),
    )

    drain_command.Command().handle(task_queue="company-offline-queue")

    assert captured["runtime_binding__task_queue"] == "company-offline-queue"


@pytest.mark.parametrize(
    ("replacement_takes_over", "expected_current_build"),
    [
        pytest.param(False, "old-company-build", id="no-replacement-rolls-back"),
        pytest.param(
            True,
            "fixture-company-build-id",
            id="same-build-replacement-preserves-current",
        ),
    ],
)
def test_company_worker_replays_before_current_and_cleans_up_safely(
    tmp_path: Path,
    replacement_takes_over: bool,
    expected_current_build: str,
) -> None:
    _worker_wrapper, company_wrapper = _copy_company_worker_wrappers(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    event_log = tmp_path / "events.log"
    hash_environment = tmp_path / "hash-environment.txt"
    hash_code = tmp_path / "hash-code.txt"
    worker_environment = tmp_path / "worker-environment.txt"
    worker_command = tmp_path / "worker-command.txt"
    company_pid_file = tmp_path / "company-worker.pid"
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"event_log={str(event_log)!r}\n"
        f"hash_environment={str(hash_environment)!r}\n"
        f"hash_code={str(hash_code)!r}\n"
        f"worker_environment={str(worker_environment)!r}\n"
        f"worker_command={str(worker_command)!r}\n"
        f"real_python={sys.executable!r}\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  if [[ "${2:-}" == *"company_offline_replay_build_id"* ]]; then\n'
        '    env | sort > "$hash_environment"\n'
        '    printf "%s\\n" "${2:-}" > "$hash_code"\n'
        '    echo "fixture-company-build-id"\n'
        "    exit 0\n"
        "  fi\n"
        '  exec "$real_python" "$@"\n'
        "fi\n"
        'if [ "${1:-}" = "manage.py" ] '
        '&& [ "${2:-}" = "replay_growth_runtime_history" ]; then\n'
        '  echo "replay" >> "$event_log"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "${1:-}" = "manage.py" ] '
        '&& [ "${2:-}" = "run_growth_company_worker" ]; then\n'
        '  env | sort > "$worker_environment"\n'
        '  printf "%s\\n" "$*" > "$worker_command"\n'
        '  echo "worker" >> "$event_log"\n'
        "  sleep 2\n"
        "  exit 0\n"
        "fi\n"
        "exit 97\n"
    )
    growth_python.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker_command = tmp_path / "docker-command.txt"
    current_build = tmp_path / "current-build.txt"
    current_build.write_text("old-company-build\n")
    poller_check_count = tmp_path / "poller-check-count.txt"
    poller_check_count.write_text("0\n")
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"replacement_takes_over={'true' if replacement_takes_over else 'false'}\n"
        f"event_log={str(event_log)!r}\n"
        f"docker_command={str(docker_command)!r}\n"
        f"current_build={str(current_build)!r}\n"
        f"poller_check_count={str(poller_check_count)!r}\n"
        f"child_pid_file={str(company_pid_file)!r}.child\n"
        'if [ "${1:-}" = "compose" ]; then\n'
        '  echo "temporal-fixture"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"task-queue describe"* ]]; then\n'
        '  now="$(date +%s)"\n'
        '  child_pid="$(tr -d \'[:space:]\' < "$child_pid_file")"\n'
        '  check_count="$(tr -d \'[:space:]\' < "$poller_check_count")"\n'
        "  check_count=$((check_count + 1))\n"
        '  printf "%s\\n" "$check_count" > "$poller_check_count"\n'
        '  if [ "$check_count" -eq 1 ]; then child_pid=99998; fi\n'
        '  replacement_poller=""\n'
        '  if [ "$replacement_takes_over" = true ]; then\n'
        '    replacement_poller=", {\\"identity\\": '
        '\\"88888@fixture\\", \\"last_access_time\\": '
        '{\\"seconds\\": ${now}, \\"nanos\\": 0}, '
        '\\"deployment_options\\": '
        '{\\"deployment_name\\": '
        '\\"showra-growth-portfolio-offline-replay\\", '
        '\\"build_id\\": \\"fixture-company-build-id\\"}}"\n'
        "  fi\n"
        '  echo "{\\"pollers\\": [{\\"identity\\": \\"${child_pid}@fixture\\", '
        '\\"last_access_time\\": {\\"seconds\\": ${now}, \\"nanos\\": 0}, '
        '\\"deployment_options\\": '
        '{\\"deployment_name\\": \\"showra-growth-portfolio-offline-replay\\", '
        '\\"build_id\\": \\"fixture-company-build-id\\"}}, '
        '{\\"identity\\": \\"99999@fixture\\", '
        '\\"last_access_time\\": {\\"seconds\\": ${now}, \\"nanos\\": 0}, '
        '\\"deployment_options\\": '
        '{\\"deployment_name\\": \\"showra-growth-portfolio-offline-replay\\", '
        '\\"build_id\\": \\"old-company-build\\"}}${replacement_poller}]}"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"deployment describe"* ]]; then\n'
        '  selected_build="$(tr -d \'[:space:]\' < "$current_build")"\n'
        '  echo "{\\"versions\\": [{\\"BuildID\\": '
        '\\"fixture-company-build-id\\"}, {\\"BuildID\\": '
        '\\"old-company-build\\"}], \\"currentVersionBuildID\\": '
        '\\"${selected_build}\\"}"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"deployment set-current-version"* ]]; then\n'
        '  args=("$@")\n'
        "  for ((index=0; index<${#args[@]}; index+=1)); do\n"
        '    if [ "${args[$index]}" = "--build-id" ]; then\n'
        '      selected_build="${args[$((index + 1))]}"\n'
        '      printf "%s\\n" "$selected_build" > "$current_build"\n'
        '      echo "set-current:${selected_build}" >> "$event_log"\n'
        "    fi\n"
        "  done\n"
        '  printf "%s\\n" "$*" >> "$docker_command"\n'
        "  exit 0\n"
        "fi\n"
        "exit 98\n"
    )
    fake_docker.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "GROWTH_COMPANY_WORKER_PID_FILE": str(company_pid_file),
            "GROWTH_AGENT_DATABASE_URL": "postgresql://dry-run-role:fixture@db/growth",
            "GROWTH_TEMPORAL_TASK_QUEUE": "must-not-share-runtime-probe-queue",
            "OPENAI_API_KEY": "must-not-propagate",
            "LIVE_PROVIDER_TOKEN": "must-not-propagate",
            "UNRELATED_RUNTIME_MARKER": "must-not-reach-worker",
        }
    )
    environment.pop("GROWTH_COMPANY_RUNTIME_BUILD_ID", None)

    result = subprocess.run(
        ["bash", str(company_wrapper), "run"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr
    events = event_log.read_text().splitlines()
    assert events.index("replay") < events.index("set-current:fixture-company-build-id")
    if replacement_takes_over:
        assert "set-current:old-company-build" not in events
        assert "同一 build 已由其他健康 Worker 接管，保留 current" in result.stderr
    else:
        assert events.index("set-current:fixture-company-build-id") < events.index(
            "set-current:old-company-build"
        )
    assert "company_offline_replay_build_id" in hash_code.read_text()
    captured_hash_environment = hash_environment.read_text()
    assert "OPENAI_API_KEY=" not in captured_hash_environment
    assert "GROWTH_AGENT_DATABASE_URL=" not in captured_hash_environment
    captured_worker_environment = worker_environment.read_text()
    assert "OPENAI_API_KEY=" not in captured_worker_environment
    assert "LIVE_PROVIDER_TOKEN=" not in captured_worker_environment
    assert "UNRELATED_RUNTIME_MARKER=" not in captured_worker_environment
    assert "GROWTH_EXECUTION_MODE=DRY_RUN" in captured_worker_environment
    assert (
        "GROWTH_TEMPORAL_TASK_QUEUE=showra-growth-portfolio-offline-replay-v1"
        in captured_worker_environment
    )
    assert "GROWTH_COMPANY_RUNTIME_BUILD_ID=fixture-company-build-id" in (
        captured_worker_environment
    )
    assert "GROWTH_RUNTIME_BUILD_ID=" not in captured_worker_environment
    assert worker_command.read_text().strip() == "manage.py run_growth_company_worker"
    current_commands = docker_command.read_text()
    assert "--deployment-name showra-growth-portfolio-offline-replay" in current_commands
    assert "--build-id fixture-company-build-id" in current_commands
    if replacement_takes_over:
        assert "--build-id old-company-build" not in current_commands
    else:
        assert "--build-id old-company-build" in current_commands
    assert current_build.read_text().strip() == expected_current_build
    assert not (tmp_path / "company-worker.pid").exists()
    assert not (tmp_path / "company-worker.pid.child").exists()
    assert not (tmp_path / "company-worker.pid.build-id").exists()


def test_company_worker_command_checks_mode_role_and_forces_its_queue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    management_calls: list[tuple[str, dict[str, str]]] = []
    observed_settings: list[RuntimeConnectionSettings] = []
    registry_checks: list[bool] = []

    monkeypatch.setattr(company_worker_impl, "unsafe_worker_environment_names", tuple)
    monkeypatch.setattr(
        company_worker_impl,
        "call_command",
        lambda name, **options: management_calls.append((name, options)),
    )
    monkeypatch.setattr(
        company_worker_impl.RuntimeConnectionSettings,
        "from_environment",
        classmethod(
            lambda cls: RuntimeConnectionSettings(
                address="temporal.test:7233",
                namespace="showra-growth-dry-run-v1",
                task_queue="runtime-probe-queue-must-be-replaced",
            )
        ),
    )
    monkeypatch.setattr(
        company_worker_impl,
        "assert_company_offline_replay_registry",
        lambda: registry_checks.append(True),
    )

    async def fake_run(settings: RuntimeConnectionSettings) -> None:
        observed_settings.append(settings)

    monkeypatch.setattr(company_worker_command.Command, "_run", staticmethod(fake_run))

    company_worker_command.Command().handle()

    assert management_calls == [
        (
            "check_growth_mode_isolation",
            {
                "expected_mode": "DRY_RUN",
                "expected_role": "showra_growth_dry_run",
            },
        )
    ]
    assert registry_checks == [True]
    assert observed_settings == [
        RuntimeConnectionSettings(
            address="temporal.test:7233",
            namespace="showra-growth-dry-run-v1",
            task_queue=COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1,
        )
    ]


def test_worker_health_uses_the_started_build_id_after_source_drift(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    unexpected_hash_call = tmp_path / "unexpected-hash-call"
    management_calls = tmp_path / "management-calls.txt"
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"unexpected_hash_call={str(unexpected_hash_call)!r}\n"
        f"management_calls={str(management_calls)!r}\n"
        f"real_python={sys.executable!r}\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  if [[ "${2:-}" == *"runtime_probe_build_id"* ]]; then\n'
        '    touch "$unexpected_hash_call"\n'
        '    echo "changed-source-build"\n'
        "    exit 0\n"
        "  fi\n"
        '  exec "$real_python" "$@"\n'
        "fi\n"
        'printf "%s\\n" "$*" >> "$management_calls"\n'
        "exit 0\n"
    )
    growth_python.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    health_child_pid_file = tmp_path / "worker.pid.child"
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"child_pid_file={str(health_child_pid_file)!r}\n"
        'if [ "${1:-}" = "compose" ]; then\n'
        '  echo "temporal-fixture"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"task-queue describe"* ]]; then\n'
        '  now="$(date +%s)"\n'
        '  child_pid="$(tr -d \'[:space:]\' < "$child_pid_file")"\n'
        '  echo "{\\"pollers\\": [{\\"identity\\": \\"${child_pid}@fixture\\", '
        '\\"last_access_time\\": {\\"seconds\\": ${now}, \\"nanos\\": 0}, '
        '\\"deployment_options\\": {\\"deployment_name\\": '
        '\\"showra-growth-agent-runtime-probe\\", '
        '\\"build_id\\": \\"started-build\\"}}]}"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"deployment describe"* ]]; then\n'
        '  echo \'{"versionSummaries": [{"BuildID": "started-build"}], '
        '"currentVersionBuildID": "started-build"}\'\n'
        "  exit 0\n"
        "fi\n"
        "exit 98\n"
    )
    fake_docker.chmod(0o755)
    pid_file = tmp_path / "worker.pid"
    child_pid_file = Path(f"{pid_file}.child")
    build_id_file = Path(f"{pid_file}.build-id")
    wrapper_process = subprocess.Popen(
        [
            "bash",
            "-c",
            (
                "set -Eeuo pipefail; "
                f"child_pid_file={str(child_pid_file)!r}; "
                "child_pid=''; "
                "cleanup() { trap - EXIT TERM INT; "
                'if [ -n "$child_pid" ] && kill -0 "$child_pid" 2>/dev/null; '
                'then kill "$child_pid"; wait "$child_pid" 2>/dev/null || true; fi; '
                "exit 0; }; "
                "trap cleanup EXIT TERM INT; "
                "bash -c 'trap \"exit 0\" TERM INT; while :; do sleep 0.1; done' "
                "manage.py run_growth_agent_worker & "
                'child_pid=$!; printf \'%s\\n\' "$child_pid" > "$child_pid_file"; '
                'wait "$child_pid"'
            ),
            "scripts/growth/agent-worker.sh",
            "run",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            if child_pid_file.exists():
                break
            time.sleep(0.02)
        assert child_pid_file.exists()
        pid_file.write_text(f"{wrapper_process.pid}\n")
        build_id_file.write_text("started-build\n")
        environment = _stop_environment(pid_file)
        environment.update(
            {
                "PATH": f"{fake_bin}:{environment['PATH']}",
                "GROWTH_AGENT_DATABASE_URL": "postgresql://dry-run-role:fixture@db/growth",
            }
        )

        result = subprocess.run(
            ["bash", str(worker_wrapper), "health"],
            capture_output=True,
            check=False,
            env=environment,
            text=True,
            timeout=5,
        )

        assert result.returncode == 0, result.stderr
        assert "Growth Agent Worker" in result.stdout
        assert not unexpected_hash_call.exists()
        assert management_calls.read_text().splitlines() == [
            "manage.py check_growth_mode_isolation --expected-mode DRY_RUN "
            "--expected-role showra_growth_dry_run",
            "manage.py check_growth_runtime",
        ]
    finally:
        if wrapper_process.poll() is None:
            wrapper_process.terminate()
            wrapper_process.wait(timeout=5)


def test_local_startup_preserves_replay_workers_and_adds_formal_live_lane() -> None:
    makefile = (REPO_ROOT / "Makefile").read_text()
    dev_script = (REPO_ROOT / "scripts" / "growth" / "dev.sh").read_text()
    smoke_script = (REPO_ROOT / "scripts" / "growth" / "smoke.sh").read_text()
    runtime_env = (REPO_ROOT / "scripts" / "growth" / "runtime-env.sh").read_text()
    live_worker = (REPO_ROOT / "scripts" / "growth" / "live-research-worker.sh").read_text()
    live_command = (
        REPO_ROOT
        / "services"
        / "growth_api"
        / "growth_runtime"
        / "management"
        / "commands"
        / "run_growth_live_research_worker.py"
    ).read_text()

    assert "growth-company-worker:" in makefile
    assert "growth-company-worker-health:" in makefile
    assert "growth-company-worker-stop:" in makefile
    assert "growth-live-research-worker:" in makefile
    assert "growth-live-research-worker-health:" in makefile
    assert "growth-runtime-check: growth-mode-isolation-check " in makefile
    assert "growth-agent-worker-health" in makefile
    assert "growth-company-worker-health" in makefile
    assert "growth-live-research-worker-health" in makefile
    assert "growth-runtime-smoke" in makefile
    assert "start_process run_agent_worker" in dev_script
    assert "start_process run_company_worker" in dev_script
    assert "start_process run_live_research_worker" in dev_script
    assert 'GROWTH_LIVE_RESEARCH_WORKER_MODE" = "required"' in dev_script
    assert "真实买家 E2E 未就绪" in dev_script
    assert ': "${GROWTH_LIVE_RESEARCH_WORKER_MODE:=required}"' in runtime_env
    assert 'live-research-worker.sh" health' in smoke_script
    assert 'agent-worker.sh" health' in smoke_script
    assert 'company-worker.sh" health' in smoke_script
    assert "run_growth_runtime_probe_smoke" in smoke_script
    assert "replay_growth_runtime_history --latest" in smoke_script
    assert "SourceVerifier V3 production Worker 未注册" in smoke_script
    assert "该结论不表示真实买家 E2E 已验收" in smoke_script
    assert "source_verifier_build_id_v3" in live_worker
    assert 'source_verifier_task_queue="showra-growth-source-verifier-live-v3"' in live_worker
    assert 'source_verifier_deployment="showra-growth-source-verifier-live"' in live_worker
    assert '"$source_verifier_task_queue" workflow' in live_worker
    assert '"$source_verifier_task_queue" activity' in live_worker
    assert '"$source_verifier_deployment" "$source_verifier_build_id"' in live_worker
    assert "DASHSCOPE_API_KEY" in runtime_env
    assert "dashscope)" in live_worker
    assert 'provider_key_environment+=("DASHSCOPE_API_KEY=$DASHSCOPE_API_KEY")' in live_worker
    assert 'provider_key_environment+=("GROWTH_LLM_API_KEY=$GROWTH_LLM_API_KEY")' in live_worker
    assert '"${provider_key_environment[@]}"' in live_worker
    assert "build_django_source_verifier_port_v3" in live_command
    assert "build_source_verifier_worker_v3" not in live_command
    activation_block = live_worker.split(
        "# All Workflows are PINNED.",
        maxsplit=1,
    )[1].split(
        'if worker_registrations_are_healthy "$container_id" \\',
        maxsplit=1,
    )[0]
    assert activation_block.index('"$source_verifier_deployment"') < activation_block.index(
        '"$team_deployment"'
    )
    assert activation_block.index('"$team_deployment"') < activation_block.index(
        '"$product_truth_deployment"'
    )
    assert activation_block.index('"$product_truth_deployment"') < activation_block.index(
        '"$root_deployment"'
    )


@pytest.mark.parametrize(
    ("failed_deployment", "expected_attempts", "expected_returncode"),
    [
        pytest.param(
            "",
            [
                "showra-growth-source-verifier-live",
                "showra-growth-live-research-team-v2",
                "showra-growth-live-research-product-truth",
                "showra-growth-live-research-supervisor",
            ],
            0,
            id="leaf-to-root-success",
        ),
        pytest.param(
            "showra-growth-live-research-team-v2",
            [
                "showra-growth-source-verifier-live",
                "showra-growth-live-research-team-v2",
            ],
            1,
            id="team-failure-never-reaches-product-or-root",
        ),
        pytest.param(
            "showra-growth-live-research-product-truth",
            [
                "showra-growth-source-verifier-live",
                "showra-growth-live-research-team-v2",
                "showra-growth-live-research-product-truth",
            ],
            1,
            id="product-failure-never-reaches-root",
        ),
    ],
)
def test_live_research_worker_activates_leaf_to_root_and_stops_before_root_on_failure(
    tmp_path: Path,
    failed_deployment: str,
    expected_attempts: list[str],
    expected_returncode: int,
) -> None:
    worker_wrapper = _copy_live_research_worker_wrapper(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    event_log = tmp_path / "deployment-events.log"
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"real_python={sys.executable!r}\n"
        f"event_log={str(event_log)!r}\n"
        f"failed_deployment={failed_deployment!r}\n"
        'if [ "${1:-}" = "-c" ] '
        '&& [[ "${2:-}" == *"live_research_supervisor_build_id_v1"* ]]; then\n'
        '  echo "root-build|product-build|team-build|source-build"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  exec "$real_python" "$@"\n'
        "fi\n"
        'if [ "${1:-}" = "manage.py" ] '
        '&& [ "${2:-}" = "run_growth_live_research_worker" ]; then\n'
        "  trap 'exit 0' TERM INT HUP\n"
        "  for _ in $(seq 1 250); do\n"
        '    if [ -n "$failed_deployment" ] && [ -f "$event_log" ] '
        '&& grep -Fq "attempt:${failed_deployment}" "$event_log"; then\n'
        "      sleep 0.1\n"
        "      exit 0\n"
        "    fi\n"
        '    if [ -f "$event_log" ] '
        '&& grep -Fq "attempt:showra-growth-live-research-supervisor" "$event_log"; then\n'
        "      sleep 0.5\n"
        "      exit 0\n"
        "    fi\n"
        "    sleep 0.02\n"
        "  done\n"
        "  exit 0\n"
        "fi\n"
        "exit 97\n"
    )
    growth_python.chmod(0o755)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"event_log={str(event_log)!r}\n"
        f"failed_deployment={failed_deployment!r}\n"
        'if [ "${1:-}" = "compose" ]; then\n'
        '  echo "temporal-fixture"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"task-queue describe"* ]]; then\n'
        '  case "$*" in\n'
        "    *showra-growth-live-research-supervisor-v1*) "
        'deployment="showra-growth-live-research-supervisor"; build="root-build" ;;\n'
        "    *showra-growth-live-research-product-truth-v1*) "
        'deployment="showra-growth-live-research-product-truth"; build="product-build" ;;\n'
        "    *showra-growth-live-research-team-v2*) "
        'deployment="showra-growth-live-research-team-v2"; build="team-build" ;;\n'
        "    *showra-growth-source-verifier-live-v3*) "
        'deployment="showra-growth-source-verifier-live"; build="source-build" ;;\n'
        "    *) exit 91 ;;\n"
        "  esac\n"
        '  printf \'{"pollers":[{"deployment_options":{"deployment_name":"%s",'
        '"build_id":"%s"}}]}\\n\' "$deployment" "$build"\n'
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"deployment set-current-version"* ]]; then\n'
        '  args=("$@")\n'
        '  deployment=""\n'
        "  for ((index=0; index<${#args[@]}; index+=1)); do\n"
        '    if [ "${args[$index]}" = "--deployment-name" ]; then\n'
        '      deployment="${args[$((index + 1))]}"\n'
        "    fi\n"
        "  done\n"
        '  printf "attempt:%s\\n" "$deployment" >> "$event_log"\n'
        '  if [ -n "$failed_deployment" ] && [ "$deployment" = "$failed_deployment" ]; then\n'
        "    exit 45\n"
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        'if [[ "$*" == *"deployment describe"* ]]; then\n'
        '  case "$*" in\n'
        '    *showra-growth-live-research-supervisor*) build="root-build" ;;\n'
        '    *showra-growth-live-research-product-truth*) build="product-build" ;;\n'
        '    *showra-growth-live-research-team-v2*) build="team-build" ;;\n'
        '    *showra-growth-source-verifier-live*) build="source-build" ;;\n'
        "    *) exit 92 ;;\n"
        "  esac\n"
        '  printf \'{"currentVersionBuildID": "%s"}\\n\' "$build"\n'
        "  exit 0\n"
        "fi\n"
        "exit 98\n"
    )
    fake_docker.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "GROWTH_ENV_FILE": str(tmp_path / "no-dotenv"),
            "GROWTH_LLM_PROVIDER": "dashscope",
            "DASHSCOPE_API_KEY": "fixture-model-key",
            "GROWTH_LLM_BASE_URL": "https://model.invalid/v1",
            "GROWTH_LLM_MODEL": "fixture-model",
            "GROWTH_CATALOG_API_BASE_URL": "http://catalog.invalid/api/v1",
            "GROWTH_CATALOG_SERVICE_SIGNING_KEY": "c" * 32,
            "GROWTH_PILOT_OFFICIAL_DOCUMENT_RECEIPT_HMAC_KEY": "r" * 32,
        }
    )

    result = subprocess.run(
        ["bash", str(worker_wrapper), "run"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=5,
    )

    assert result.returncode == expected_returncode, result.stderr
    attempts = [line.removeprefix("attempt:") for line in event_log.read_text().splitlines()]
    assert attempts == expected_attempts
    if failed_deployment:
        assert "showra-growth-live-research-supervisor" not in attempts


@pytest.mark.asyncio
async def test_worker_process_signal_requests_temporal_graceful_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal_callbacks: dict[signal.Signals, object] = {}
    removed_signals: list[signal.Signals] = []

    class FakeLoop:
        def add_signal_handler(self, process_signal, callback):
            signal_callbacks[process_signal] = callback

        def remove_signal_handler(self, process_signal):
            removed_signals.append(process_signal)

    class FakeWorker:
        def __init__(self):
            self.released = asyncio.Event()
            self.shutdown_calls = 0

        async def run(self):
            await asyncio.sleep(0)
            signal_callbacks[signal.SIGTERM]()
            await self.released.wait()

        async def shutdown(self):
            self.shutdown_calls += 1
            self.released.set()

    fake_worker = FakeWorker()

    async def fake_connect(_settings):
        return object()

    monkeypatch.setattr(worker_command, "connect_runtime_client", fake_connect)
    monkeypatch.setattr(
        worker_command,
        "build_runtime_probe_worker",
        lambda _client, *, task_queue: fake_worker,
    )
    monkeypatch.setattr(worker_command.asyncio, "get_running_loop", lambda: FakeLoop())

    await worker_command.Command._run(SimpleNamespace(task_queue="probe-queue"))

    assert fake_worker.shutdown_calls == 1
    assert set(removed_signals) == {signal.SIGTERM, signal.SIGINT}


def test_force_stop_uses_validated_pid_without_importing_broken_runtime(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    pid_file = tmp_path / "worker.pid"
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            'trap "exit 0" TERM INT; while :; do sleep 0.1; done',
            "scripts/growth/agent-worker.sh",
            "run",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        pid_file.write_text(f"{process.pid}\n")
        # The copied repository deliberately has no Growth virtualenv or importable code.
        result = subprocess.run(
            ["bash", str(worker_wrapper), "stop"],
            capture_output=True,
            check=False,
            env=_stop_environment(pid_file),
            text=True,
            timeout=15,
        )

        assert result.returncode == 0, result.stderr
        process.wait(timeout=5)
        assert not pid_file.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_force_stop_refuses_pid_for_unrelated_process(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    pid_file = tmp_path / "worker.pid"
    unrelated_process = subprocess.Popen(["sleep", "30"])
    try:
        pid_file.write_text(f"{unrelated_process.pid}\n")
        result = subprocess.run(
            ["bash", str(worker_wrapper), "stop"],
            capture_output=True,
            check=False,
            env=_stop_environment(pid_file),
            text=True,
            timeout=5,
        )

        assert result.returncode != 0
        assert "进程与 Growth Agent Worker 不匹配" in result.stderr
        assert unrelated_process.poll() is None
    finally:
        unrelated_process.kill()
        unrelated_process.wait(timeout=5)


@pytest.mark.parametrize("status_file_suffix", ["", ".child", ".build-id"])
@pytest.mark.parametrize("link_kind", ["symbolic", "hard"])
def test_worker_wrapper_refuses_linked_pid_file(
    tmp_path: Path,
    status_file_suffix: str,
    link_kind: str,
) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-touch\n")
    pid_file = tmp_path / "worker.pid"
    linked_status_file = Path(f"{pid_file}{status_file_suffix}")
    if link_kind == "symbolic":
        linked_status_file.symlink_to(victim)
    else:
        os.link(victim, linked_status_file)

    result = subprocess.run(
        ["bash", str(worker_wrapper), "stop"],
        capture_output=True,
        check=False,
        env=_stop_environment(pid_file),
        text=True,
        timeout=5,
    )

    assert result.returncode != 0
    assert victim.read_text() == "do-not-touch\n"
    assert linked_status_file.exists()
    if link_kind == "symbolic":
        assert "符号链接" in result.stderr
    else:
        assert "owner/link count 不安全" in result.stderr


def test_worker_wrapper_creates_private_default_runtime_directory(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    runtime_state_dir = tmp_path / "private-worker-state"
    environment = _stop_environment(runtime_state_dir / "worker.pid")
    environment.pop("GROWTH_AGENT_WORKER_PID_FILE")
    environment["GROWTH_AGENT_WORKER_RUN_DIR"] = str(runtime_state_dir)

    result = subprocess.run(
        ["bash", str(worker_wrapper), "invalid-action"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=5,
    )

    assert result.returncode == 2
    assert stat.S_IMODE(runtime_state_dir.stat().st_mode) == 0o700


def test_worker_wrapper_rejects_non_private_runtime_directory(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    runtime_state_dir = tmp_path / "shared-worker-state"
    runtime_state_dir.mkdir(mode=0o755)
    environment = _stop_environment(runtime_state_dir / "worker.pid")
    environment.pop("GROWTH_AGENT_WORKER_PID_FILE")
    environment["GROWTH_AGENT_WORKER_RUN_DIR"] = str(runtime_state_dir)

    result = subprocess.run(
        ["bash", str(worker_wrapper), "stop"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=5,
    )

    assert result.returncode != 0
    assert "权限为 0700" in result.stderr


def test_worker_wrapper_rejects_symlink_runtime_directory(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    runtime_target = tmp_path / "private-worker-target"
    runtime_target.mkdir(mode=0o700)
    runtime_state_dir = tmp_path / "worker-state-link"
    runtime_state_dir.symlink_to(runtime_target, target_is_directory=True)
    environment = _stop_environment(runtime_state_dir / "worker.pid")
    environment.pop("GROWTH_AGENT_WORKER_PID_FILE")
    environment["GROWTH_AGENT_WORKER_RUN_DIR"] = str(runtime_state_dir)

    result = subprocess.run(
        ["bash", str(worker_wrapper), "stop"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=5,
    )

    assert result.returncode != 0
    assert "符号链接 Worker 运行目录" in result.stderr


def test_worker_wrapper_prefers_gnu_stat_before_bsd_fallback() -> None:
    source = AGENT_WORKER_SOURCE.read_text()

    assert source.index("stat -c '%u %h'") < source.index("stat -f '%u %l'")
    assert source.index("stat -c '%u %a'") < source.index("stat -f '%u %Lp'")
    assert 'child_parent="$(ps -p "$recorded_child_pid" -o ppid=' in source
    assert 'if [ "$child_parent" != "$worker_pid" ]' in source


def test_worker_health_rejects_valid_looking_child_with_wrong_parent(
    tmp_path: Path,
) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  echo "fixture-build-id"\n'
        "  exit 0\n"
        "fi\n"
        "exit 99\n"
    )
    growth_python.chmod(0o755)
    pid_file = tmp_path / "worker.pid"
    wrapper_process = subprocess.Popen(
        [
            "bash",
            "-c",
            'trap "exit 0" TERM INT; while :; do sleep 0.1; done',
            "scripts/growth/agent-worker.sh",
            "run",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    unrelated_child = subprocess.Popen(
        [
            "bash",
            "-c",
            'trap "exit 0" TERM INT; while :; do sleep 0.1; done',
            "manage.py",
            "run_growth_agent_worker",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        pid_file.write_text(f"{wrapper_process.pid}\n")
        Path(f"{pid_file}.child").write_text(f"{unrelated_child.pid}\n")

        result = subprocess.run(
            ["bash", str(worker_wrapper), "health"],
            capture_output=True,
            check=False,
            env=_stop_environment(pid_file),
            text=True,
            timeout=5,
        )

        assert result.returncode != 0
        assert "父子 PID 关系不匹配" in result.stderr
        assert wrapper_process.poll() is None
        assert unrelated_child.poll() is None
    finally:
        for process in (wrapper_process, unrelated_child):
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_worker_run_canonicalizes_relative_pid_path_before_changing_directory(
    tmp_path: Path,
) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  echo "fixture-build-id"\n'
        "  exit 0\n"
        "fi\n"
        'trap "exit 0" TERM INT\n'
        "while :; do sleep 0.1; done\n"
    )
    growth_python.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/usr/bin/env bash\nexit 1\n")
    fake_docker.chmod(0o755)
    runtime_state_dir = tmp_path / "worker-state"
    runtime_state_dir.mkdir(mode=0o700)
    relative_pid_file = Path("worker-state") / "worker.pid"
    environment = _stop_environment(relative_pid_file)
    environment["PATH"] = f"{fake_bin}:{environment['PATH']}"

    result = subprocess.run(
        ["bash", str(worker_wrapper), "run"],
        capture_output=True,
        check=False,
        cwd=tmp_path,
        env=environment,
        text=True,
        timeout=10,
    )

    assert result.returncode != 0
    assert not (runtime_state_dir / "worker.pid").exists()
    assert not (runtime_state_dir / "worker.pid.child").exists()


def test_build_hash_and_worker_receive_only_explicit_environment(tmp_path: Path) -> None:
    worker_wrapper = _copy_worker_wrapper(tmp_path)
    growth_python = tmp_path / "services" / "growth_api" / ".venv" / "bin" / "python"
    growth_python.parent.mkdir(parents=True)
    hash_environment = tmp_path / "hash-environment.txt"
    worker_environment = tmp_path / "worker-environment.txt"
    growth_python.write_text(
        "#!/usr/bin/env bash\n"
        "set -Eeuo pipefail\n"
        f"hash_environment={str(hash_environment)!r}\n"
        f"worker_environment={str(worker_environment)!r}\n"
        'if [ "${1:-}" = "-c" ]; then\n'
        '  env | sort > "$hash_environment"\n'
        '  echo "fixture-build-id"\n'
        "  exit 0\n"
        "fi\n"
        'env | sort > "$worker_environment"\n'
        'trap "exit 0" TERM INT\n'
        "while :; do sleep 0.1; done\n"
    )
    growth_python.chmod(0o755)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text("#!/usr/bin/env bash\nexit 1\n")
    fake_docker.chmod(0o755)

    environment = os.environ.copy()
    environment.update(
        {
            "PATH": f"{fake_bin}:{environment['PATH']}",
            "GROWTH_AGENT_WORKER_PID_FILE": str(tmp_path / "worker.pid"),
            "GROWTH_AGENT_DATABASE_URL": "postgresql://dry-run-role:fixture@db/growth",
            "OPENAI_API_KEY": "must-not-propagate",
            "AWS_ACCESS_KEY_ID": "must-not-propagate",
            "LIVE_PROVIDER_TOKEN": "must-not-propagate",
            "UNRELATED_RUNTIME_MARKER": "must-not-reach-worker",
        }
    )
    environment.pop("GROWTH_RUNTIME_BUILD_ID", None)

    result = subprocess.run(
        ["bash", str(worker_wrapper), "run"],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=10,
    )

    assert result.returncode != 0
    captured_hash_environment = hash_environment.read_text()
    captured_worker_environment = worker_environment.read_text()
    for forbidden_name in (
        "OPENAI_API_KEY",
        "AWS_ACCESS_KEY_ID",
        "LIVE_PROVIDER_TOKEN",
        "GROWTH_AGENT_DATABASE_URL",
        "GROWTH_DATABASE_URL",
        "UNRELATED_RUNTIME_MARKER",
    ):
        assert f"{forbidden_name}=" not in captured_hash_environment
    assert "GROWTH_DISABLE_DOTENV=1" in captured_hash_environment

    assert "OPENAI_API_KEY=" not in captured_worker_environment
    assert "AWS_ACCESS_KEY_ID=" not in captured_worker_environment
    assert "LIVE_PROVIDER_TOKEN=" not in captured_worker_environment
    assert "UNRELATED_RUNTIME_MARKER=" not in captured_worker_environment
    assert "GROWTH_DATABASE_URL=postgresql://dry-run-role:fixture@db/growth" in (
        captured_worker_environment
    )
    assert "GROWTH_RUNTIME_BUILD_ID=fixture-build-id" in captured_worker_environment
