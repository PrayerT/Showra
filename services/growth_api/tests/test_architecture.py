import ast
from pathlib import Path

GROWTH_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORT_PREFIXES = ("domains", "services.api")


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
