from __future__ import annotations

import pytest

from growth_runtime.controlled_private_page_content_contracts import (
    ControlledPrivatePageContentRunInputV1,
)
from growth_runtime.controlled_private_page_model_manifest import (
    CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1,
    CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
    assert_controlled_private_page_model_manifest_current_v1,
    controlled_private_page_model_manifest_hash_v1,
    controlled_private_page_model_manifest_ref_v1,
    current_controlled_private_page_model_manifest_v1,
)


def _run_input_values() -> dict[str, object]:
    manifest = current_controlled_private_page_model_manifest_v1()
    manifest_hash = controlled_private_page_model_manifest_hash_v1(manifest)
    return {
        "organization_id": "organization:model-manifest-tests",
        "team_id": "company-growth-team:model-manifest-tests",
        "runtime_binding_id": "runtime-binding:model-manifest-tests",
        "team_run_id": "team-run:model-manifest-tests",
        "work_item_ref": "team-work-item:model-manifest-tests",
        "workflow_id": "controlled-page-content:model-manifest-tests:v1",
        "activation_epoch": 1,
        "binding_generation": 1,
        "mandate_ref": "growth-mandate:model-manifest-tests:v8",
        "mandate_version": 8,
        "mandate_content_hash": "a" * 64,
        "page_case_ref": "controlled-private-page-case:model-manifest-tests",
        "page_case_content_hash": "b" * 64,
        "qualification_projection_ref": "canonical-evidence-review:model-manifest-tests",
        "qualification_projection_hash": "c" * 64,
        "admission_class": "EVIDENCE_REVIEW",
        "product_snapshot_ref": "product-snapshot:model-manifest-tests",
        "product_snapshot_hash": "d" * 64,
        "prompt_bundle_version": CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1,
        "model_bundle_version": controlled_private_page_model_manifest_ref_v1(manifest_hash),
        "model_manifest": manifest.model_dump(mode="json"),
        "model_manifest_hash": manifest_hash,
        "toolset_version": CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1,
        "policy_bundle_version": CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1,
    }


def test_offline_manifest_is_exact_regression_only_and_hash_closed(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "offline")
    manifest = current_controlled_private_page_model_manifest_v1()
    manifest_hash = controlled_private_page_model_manifest_hash_v1(manifest)

    assert manifest.provider == "offline"
    assert manifest.model_name == CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1
    assert manifest.approval_scope == "REGRESSION_ONLY"
    assert controlled_private_page_model_manifest_ref_v1(manifest_hash) == (
        f"llm-model-manifest:{manifest_hash}"
    )
    assert_controlled_private_page_model_manifest_current_v1(
        manifest=manifest,
        manifest_hash=manifest_hash,
    )


def test_live_manifest_is_sensitive_to_provider_model_and_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", "dashscope")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-plus")
    monkeypatch.setenv(
        "GROWTH_LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    )
    first = current_controlled_private_page_model_manifest_v1()
    first_hash = controlled_private_page_model_manifest_hash_v1(first)
    assert first.approval_scope == "APPROVED_LIVE"

    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-max")
    second = current_controlled_private_page_model_manifest_v1()
    assert controlled_private_page_model_manifest_hash_v1(second) != first_hash

    monkeypatch.setenv("GROWTH_LLM_MODEL", "qwen-plus")
    monkeypatch.setenv("GROWTH_LLM_BASE_URL", "https://llm-gateway.internal/v1")
    third = current_controlled_private_page_model_manifest_v1()
    assert controlled_private_page_model_manifest_hash_v1(third) != first_hash
    assert third.endpoint_configuration_hash != first.endpoint_configuration_hash


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("model_manifest_hash", "0" * 64),
        ("model_bundle_version", "controlled-private-page-content-model-v1"),
        ("prompt_bundle_version", "controlled-private-page-content-prompts-v2"),
        ("policy_bundle_version", "controlled-private-page-content-policy-v2"),
    ),
)
def test_run_input_rejects_manifest_or_bundle_drift(field: str, value: str) -> None:
    values = _run_input_values()
    values[field] = value

    with pytest.raises(ValueError, match="model manifest"):
        ControlledPrivatePageContentRunInputV1.model_validate(values)
