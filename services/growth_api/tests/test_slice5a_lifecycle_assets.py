from __future__ import annotations

from pathlib import Path

from django.conf import settings


def _repository_root() -> Path:
    return Path(settings.BASE_DIR).parent.parent


def test_slice5a_make_target_owns_a_sealed_one_command_lifecycle() -> None:
    root = _repository_root()
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    script_path = root / "scripts" / "growth" / "verify-slice5a-fresh-acceptance.sh"
    script = script_path.read_text(encoding="utf-8")

    assert "growth-slice5a-fresh-acceptance:" in makefile
    assert "./scripts/growth/verify-slice5a-fresh-acceptance.sh" in makefile
    assert script_path.stat().st_mode & 0o111
    for required in (
        "GROWTH_DISABLE_DOTENV=1",
        "showra_growth_slice5a_",
        "showra-growth-slice5a-",
        "GROWTH_COMPANY_WORKER_RUN_DIR",
        "GROWTH_SLICE5A_WORKER_BUILD_ID",
        "GROWTH_SLICE5A_MODE_ISOLATION_VERIFIED=1",
        "GROWTH_SLICE5A_DENY_EGRESS_VERIFIED=1",
        "run_sintera_slice5a_fresh_acceptance",
        "verify-slice4-deny-egress.sh",
    ):
        assert required in script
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


def test_mode_role_and_isolation_scripts_accept_only_validated_database_names() -> None:
    root = _repository_root()
    role_init = (root / "scripts" / "growth" / "growth-mode-role-init.sh").read_text()
    isolation = (root / "scripts" / "growth" / "check-mode-isolation.sh").read_text()
    role_sql = (root / "infra" / "docker" / "init" / "03-create-growth-mode-roles.sql").read_text()

    for script in (role_init, isolation):
        assert "GROWTH_MODE_DATABASE_NAME" in script
        assert "^[a-z][a-z0-9_]{0,62}$" in script
    assert "GRANT EXECUTE ON PROCEDURE pg_temp.assert_growth_mode_isolation" in isolation
    assert "\\if :{?growth_database_name}" in role_sql
    assert 'DATABASE :"growth_database_name"' in role_sql


def test_existing_growth_database_replays_the_complete_mode_role_contract() -> None:
    root = _repository_root()
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    smoke = (root / "scripts" / "growth" / "smoke.sh").read_text(encoding="utf-8")
    role_sql = (root / "infra" / "docker" / "init" / "03-create-growth-mode-roles.sql").read_text(
        encoding="utf-8"
    )

    assert "growth-migrate: growth-mode-role-init" in makefile
    assert smoke.index('"$repo_dir/scripts/growth/growth-mode-role-init.sh"') < smoke.index(
        '"$repo_dir/scripts/growth/check-mode-isolation.sh"'
    )
    assert "missing after initialization" in role_sql
    assert "unsafe after initialization" in role_sql
    for runtime_role in (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_network",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_broker",
    ):
        assert f"CREATE ROLE {runtime_role}" in role_sql
        assert f"ALTER ROLE {runtime_role}" in role_sql


def test_growth_ci_runs_and_uploads_the_slice5a_fresh_gate() -> None:
    workflow = (_repository_root() / ".github" / "workflows" / "growth-ci.yml").read_text(
        encoding="utf-8"
    )

    assert "slice5a-fresh:" in workflow
    assert "make growth-slice5a-fresh-acceptance" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "docker.m.daocloud.io/temporalio/temporal:1.31.2" in workflow
