import ast
from pathlib import Path

GROWTH_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORT_PREFIXES = (
    "domains",
    "experiments.growth_agent_sandbox",
    "services.api",
)
RUNTIME_SDK_PREFIXES = ("pydantic_ai", "temporalio")


def test_growth_api_does_not_import_catalog_internals():
    violations = []
    for source_path in GROWTH_ROOT.rglob("*.py"):
        if any(part.startswith(".") for part in source_path.relative_to(GROWTH_ROOT).parts):
            continue
        tree = ast.parse(source_path.read_text(), filename=str(source_path))
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for module in modules:
                if module.startswith(FORBIDDEN_IMPORT_PREFIXES):
                    violations.append(f"{source_path.relative_to(GROWTH_ROOT)}: {module}")

    assert violations == []


def test_runtime_sdk_types_stay_inside_growth_runtime_adapter():
    violations = []
    for source_path in GROWTH_ROOT.rglob("*.py"):
        relative_path = source_path.relative_to(GROWTH_ROOT)
        if any(part.startswith(".") for part in relative_path.parts):
            continue
        if relative_path.parts[0] in {"growth_runtime", "tests"}:
            continue
        tree = ast.parse(source_path.read_text(), filename=str(source_path))
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for module in modules:
                if module.startswith(RUNTIME_SDK_PREFIXES):
                    violations.append(f"{relative_path}: {module}")

    assert violations == []


def test_dry_run_agent_worker_disables_repository_dotenv_loading():
    settings_source = (GROWTH_ROOT / "config" / "settings.py").read_text()
    worker_source = (GROWTH_ROOT.parents[1] / "scripts" / "growth" / "agent-worker.sh").read_text()

    assert 'os.environ.get("GROWTH_DISABLE_DOTENV"' in settings_source
    assert '"run_growth_agent_worker" in sys.argv' in settings_source
    assert 'export GROWTH_DISABLE_DOTENV="1"' in worker_source
    assert "env -i" in worker_source


def test_live_research_worker_disables_dotenv_and_sanitizes_process_environment():
    settings_source = (GROWTH_ROOT / "config" / "settings.py").read_text()
    worker_source = (
        GROWTH_ROOT.parents[1] / "scripts" / "growth" / "live-research-worker.sh"
    ).read_text()

    assert '"run_growth_live_research_worker" in sys.argv' in settings_source
    assert '"GROWTH_EXECUTION_MODE=LIVE"' in worker_source
    assert '"GROWTH_DISABLE_DOTENV=1"' in worker_source
    assert '"DJANGO_SETTINGS_MODULE=config.settings"' in worker_source
    assert "django.setup()" in worker_source
    assert "env -i" in worker_source
    assert "GROWTH_LIVE_SEARCH_PROVIDER" not in worker_source
    assert "GROWTH_SMTP_ENABLED" not in worker_source


def test_live_dispatch_reservation_has_one_public_atomic_issuer_boundary():
    services_source = (GROWTH_ROOT / "market_research" / "services.py").read_text()
    assert "def reserve_production_search_dispatch(" in services_source
    assert '"reserve_production_search_dispatch"' in services_source
    assert '"reserve_production_search_attempt"' not in services_source

    private_importers = []
    for source_path in GROWTH_ROOT.rglob("*.py"):
        relative_path = source_path.relative_to(GROWTH_ROOT)
        if relative_path.parts[0] == "tests" or any(
            part.startswith(".") for part in relative_path.parts
        ):
            continue
        tree = ast.parse(source_path.read_text(), filename=str(source_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.module != "market_research.services":
                continue
            if any(alias.name == "_reserve_production_search_attempt" for alias in node.names):
                private_importers.append(str(relative_path))

    assert private_importers == ["growth_runtime/live_shadow_postgres_port.py"]
    no_socket_port = (GROWTH_ROOT / private_importers[0]).read_text()
    assert "no-socket conformance adapter, not the LIVE issuer" in no_socket_port

    for relative_path in (
        Path("growth_runtime/live_shadow_contracts.py"),
        Path("growth_runtime/live_shadow_workflows.py"),
    ):
        assert "raw_token" not in (GROWTH_ROOT / relative_path).read_text()
