import json
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from domains.ai.providers.base import ProviderConfigurationError

PROMPT_ROOT = Path(__file__).resolve().parent / "prompts"
SCHEMA_ROOT = Path(settings.REPO_ROOT) / "packages/model_schemas"


def _resolve_resource(root: Path, relative_path: str) -> Path:
    resolved_root = root.resolve()
    target = (resolved_root / relative_path).resolve()
    if not target.is_relative_to(resolved_root):
        raise ProviderConfigurationError("Model resource path is outside its configured root")
    if not target.is_file():
        raise ProviderConfigurationError("Required model resource is missing")
    return target


@lru_cache(maxsize=16)
def load_prompt(prompt_version: str) -> str:
    if not prompt_version or prompt_version.startswith("/"):
        raise ProviderConfigurationError("Invalid prompt version")
    return _resolve_resource(PROMPT_ROOT, f"{prompt_version}.md").read_text(encoding="utf-8")


@lru_cache(maxsize=16)
def load_response_schema(schema_name: str = "product-extraction") -> dict:
    if not schema_name or "/" in schema_name or "\\" in schema_name:
        raise ProviderConfigurationError("Invalid response schema name")
    try:
        schema = json.loads(
            _resolve_resource(SCHEMA_ROOT, f"{schema_name}.schema.json").read_text(encoding="utf-8")
        )
        Draft202012Validator.check_schema(schema)
    except (json.JSONDecodeError, SchemaError, TypeError) as error:
        raise ProviderConfigurationError("Response schema is invalid") from error
    return schema
