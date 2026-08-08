from __future__ import annotations

from pathlib import Path

from django.conf import settings


def _repository_root() -> Path:
    return Path(settings.BASE_DIR).parent.parent


def test_slice5b_make_target_owns_a_sealed_multitenant_lifecycle() -> None:
    root = _repository_root()
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    script_path = root / "scripts" / "growth" / "verify-slice5b-multitenant-acceptance.sh"
    script = script_path.read_text(encoding="utf-8")

    assert "growth-slice5b-multitenant-acceptance:" in makefile
    assert "./scripts/growth/verify-slice5b-multitenant-acceptance.sh" in makefile
    assert script_path.stat().st_mode & 0o111
    for required in (
        "GROWTH_DISABLE_DOTENV=1",
        "showra_growth_slice5b_",
        "showra-growth-slice5b-",
        "GROWTH_COMPANY_WORKER_RUN_DIR",
        "GROWTH_SLICE5B_WORKER_BUILD_ID",
        "GROWTH_SLICE5B_ATTEMPT_NUMBER=$attempt_number",
        "GROWTH_SLICE5B_DATABASE_CREATED=$database_created",
        "GROWTH_SLICE5B_SHARED_WORKER_VERIFIED=1",
        "GROWTH_SLICE5B_MODE_ISOLATION_VERIFIED=1",
        "GROWTH_SLICE5B_DENY_EGRESS_VERIFIED=1",
        "run_sintera_slice5b_multitenant_acceptance",
        "verify-slice4-deny-egress.sh",
        "--tenant-count 3",
        "--cycles 2",
        '--fixture-root "$fixture_root"',
        'payload["external_side_effect_count"] == 0',
        'attempt_manifest="$artifact_dir/attempt.json"',
        'write_attempt_manifest "RUNNING" 0',
        'write_attempt_manifest "FAILED" "$exit_code"',
        'write_attempt_manifest "PASSED" 0',
        'migration_log="$artifact_dir/migrations.log"',
        'mode_isolation_log="$artifact_dir/mode-isolation.log"',
        'temporal_log="$artifact_dir/temporal.log"',
        'database_log="$artifact_dir/database.log"',
    ):
        assert required in script
    assert script.count('"$company_worker" run') == 1
    assert 'artifact_root="$repo_dir/artifacts/growth/slice5b/$run_id"' in script
    assert 'mkdir "$artifact_root/attempt-$attempt_number"' in script
    assert 'artifact_dir="$artifact_root/attempt-$attempt_number"' in script
    assert "REVOKE CONNECT ON DATABASE" in script
    for runtime_role in (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_network",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_broker",
    ):
        assert runtime_role in script
    assert "GROWTH_DATABASE_URL=$admin_database_url" in script
    assert 'GROWTH_AGENT_DATABASE_URL="$dry_run_database_url"' in script
    assert "GROWTH_COMPANY_WORKER_FORCE_STOP=1" in script
    assert "DROP DATABASE" not in script
    assert "rm -rf" not in script


def test_slice5b_failure_path_preserves_and_can_resume_audit_state() -> None:
    script = (
        _repository_root() / "scripts" / "growth" / "verify-slice5b-multitenant-acceptance.sh"
    ).read_text(encoding="utf-8")

    assert "数据库、namespace、fixture 与日志均已保留用于审计" in script
    assert 'fixture_root="$(mktemp -d "$artifact_dir/fixtures.XXXXXX")"' in script
    assert 'artifact_root="$repo_dir/artifacts/growth/slice5b/$run_id"' in script
    assert 'artifact_dir="$artifact_root/attempt-$attempt_number"' in script
    assert 'fixture_root="$(mktemp -d "$artifact_dir/fixtures.XXXXXX")"' in script
    assert ': >"$management_log"' in script
    assert ': >"$migration_log"' in script
    assert ': >"$mode_isolation_log"' in script
    assert 'current_stage_log="$migration_log"' in script
    assert 'current_stage_log="$mode_isolation_log"' in script
    assert 'current_stage_log="$temporal_log"' in script
    assert 'write_attempt_manifest "FAILED" "$exit_code"' in script
    assert 'rm -f "$evidence_file"' not in script
    assert "docker compose" in script
    assert "database_created=0" in script
    assert "database_created=1" in script
    assert "拒绝复用已有 Slice 5B 数据库" not in script
    assert " down " not in script
    assert "--volumes" not in script


def test_growth_ci_runs_and_uploads_the_slice5b_multitenant_gate() -> None:
    workflow = (_repository_root() / ".github" / "workflows" / "growth-ci.yml").read_text(
        encoding="utf-8"
    )

    assert "slice5b-multitenant:" in workflow
    assert "make growth-slice5b-multitenant-acceptance" in workflow
    assert "artifacts/growth/slice5b/${{ env.GROWTH_SLICE5B_RUN_ID }}/" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "docker.m.daocloud.io/temporalio/temporal:1.31.2" in workflow
    assert "Stop local runtime without deleting audit state" in workflow
