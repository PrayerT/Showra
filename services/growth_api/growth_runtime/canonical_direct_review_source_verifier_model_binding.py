"""Exact model manifest for the canonical direct-review SourceVerifier."""

from __future__ import annotations

from growth_runtime.canonical_direct_review_source_verifier_agents import (
    CANONICAL_DIRECT_REVIEW_AGENT_INSTRUCTIONS_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_names import (
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1,
    CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1,
)
from growth_runtime.canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewModelManifestV1,
    canonical_direct_review_runtime_hash_v1,
)
from growth_runtime.llm import (
    LLM_PROVIDER_OFFLINE,
    is_approved_live_llm_provider,
    llm_base_url,
    llm_model,
    llm_provider,
)

_OFFLINE_MODEL_NAME = "showra-growth-canonical-direct-review-regression-v1"


def _normalized_base_url(value: str) -> str:
    return value.strip().rstrip("/")


def _expected_model_settings(provider: str) -> dict[str, object]:
    if provider == LLM_PROVIDER_OFFLINE:
        return {
            "network": False,
            "regression_model": _OFFLINE_MODEL_NAME,
        }
    if provider == "dashscope":
        return {"extra_body": {"enable_thinking": False}}
    if provider == "deepseek":
        return {"extra_body": {"thinking": {"type": "disabled"}}}
    raise RuntimeError("CANONICAL_DIRECT_REVIEW_MODEL_PROVIDER_INVALID: unsupported model provider")


def canonical_direct_review_model_manifest_v1(
    *,
    require_approved_live_model: bool,
) -> CanonicalDirectReviewModelManifestV1:
    provider = llm_provider()
    if require_approved_live_model and not is_approved_live_llm_provider(provider):
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_APPROVED_MODEL_REQUIRED: exact model manifest "
            "requires an approved LIVE provider"
        )
    if provider == LLM_PROVIDER_OFFLINE:
        model_name = _OFFLINE_MODEL_NAME
        base_url_value = "offline-regression-no-network"
    elif is_approved_live_llm_provider(provider):
        model_name = llm_model()
        base_url_value = llm_base_url()
    else:
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_MODEL_PROVIDER_INVALID: unsupported model provider"
        )
    body = {
        "schema_version": "showra.growth.canonical-direct-review-model-manifest.v1",
        "provider": provider,
        "model_name": model_name,
        "provider_base_url_hash": canonical_direct_review_runtime_hash_v1(
            {"provider": provider, "base_url": _normalized_base_url(base_url_value)}
        ),
        "model_settings_hash": canonical_direct_review_runtime_hash_v1(
            _expected_model_settings(provider)
        ),
        "agent_name": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_AGENT_V1,
        "model_activity_name": CANONICAL_DIRECT_REVIEW_SOURCE_VERIFIER_MODEL_ACTIVITY_V1,
        "prompt_bundle_version": "canonical-direct-review-source-verifier-prompts-v1",
        "prompt_content_hash": canonical_direct_review_runtime_hash_v1(
            {"instructions": CANONICAL_DIRECT_REVIEW_AGENT_INSTRUCTIONS_V1}
        ),
        "policy_bundle_version": "canonical-direct-review-policy-v1",
        "toolset_version": "no-tools-v1",
        "structured_output_mode": "pydantic-output-tool",
        "thinking_mode": "disabled",
        "model_request_limit": 1,
        "tool_call_limit": 0,
    }
    manifest_hash = canonical_direct_review_runtime_hash_v1(body)
    bundle_ref = (
        "canonical-direct-review-model-bundle-v1:"
        f"{provider}:{model_name}:{manifest_hash.removeprefix('sha256:')}"
    )
    return CanonicalDirectReviewModelManifestV1(
        **body,
        manifest_hash=manifest_hash,
        bundle_ref=bundle_ref,
    )


def assert_canonical_direct_review_model_manifest_v1(
    manifest: CanonicalDirectReviewModelManifestV1,
    *,
    require_approved_live_model: bool,
) -> None:
    expected = canonical_direct_review_model_manifest_v1(
        require_approved_live_model=require_approved_live_model
    )
    if manifest != expected:
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_MODEL_MANIFEST_DRIFT: prepared provider/model/"
            "prompt/policy manifest differs from this Worker"
        )


def assert_canonical_direct_review_agent_model_v1(
    manifest: CanonicalDirectReviewModelManifestV1,
    *,
    model: object,
    require_approved_live_model: bool,
) -> None:
    """Bind the imported Agent instance to the exact environment manifest."""

    assert_canonical_direct_review_model_manifest_v1(
        manifest,
        require_approved_live_model=require_approved_live_model,
    )
    actual_name = str(getattr(model, "model_name", ""))
    if actual_name != manifest.model_name:
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_MODEL_INSTANCE_DRIFT: imported Agent model name "
            "differs from the frozen manifest"
        )
    if manifest.provider == LLM_PROVIDER_OFFLINE:
        if model.__class__.__module__ != "pydantic_ai.models.function":
            raise RuntimeError(
                "CANONICAL_DIRECT_REVIEW_MODEL_INSTANCE_DRIFT: offline manifest "
                "requires FunctionModel"
            )
        return

    provider = getattr(model, "_provider", None)
    actual_base_url = _normalized_base_url(str(getattr(provider, "base_url", "")))
    actual_url_hash = canonical_direct_review_runtime_hash_v1(
        {"provider": manifest.provider, "base_url": actual_base_url}
    )
    actual_settings_hash = canonical_direct_review_runtime_hash_v1(
        dict(getattr(model, "settings", {}) or {})
    )
    if (
        actual_url_hash != manifest.provider_base_url_hash
        or actual_settings_hash != manifest.model_settings_hash
    ):
        raise RuntimeError(
            "CANONICAL_DIRECT_REVIEW_MODEL_INSTANCE_DRIFT: imported Agent endpoint or "
            "model settings differ from the frozen manifest"
        )


__all__ = [
    "assert_canonical_direct_review_agent_model_v1",
    "assert_canonical_direct_review_model_manifest_v1",
    "canonical_direct_review_model_manifest_v1",
]
