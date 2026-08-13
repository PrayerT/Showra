"""Exact, secret-free model manifest for the controlled-page ContentSpecialist."""

from __future__ import annotations

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .llm import (
    LLM_PROVIDER_DASHSCOPE,
    LLM_PROVIDER_DEEPSEEK,
    LLM_PROVIDER_OFFLINE,
    llm_base_url,
    llm_model,
    llm_provider,
)

ContentHash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Reference = Annotated[
    str,
    Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$"),
]
ModelName = Annotated[
    str,
    Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$"),
]

CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1 = (
    "showra_growth_controlled_private_page_content_specialist_v1"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_NAME_V1 = (
    f"agent__{CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1}__model_request"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1 = "controlled-private-page-content-prompts-v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1 = "controlled-private-page-content-policy-v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1 = "no-tools-v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_OUTPUT_CONTRACT_V1 = "landing-semantic-decision-v1"
CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1 = (
    "showra-controlled-private-page-content-regression-v1"
)
CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_SETTINGS_V1 = {
    "temperature": 0.0,
    "max_tokens": 256,
}
CONTROLLED_PRIVATE_PAGE_CONTENT_INSTRUCTIONS_V1 = (
    "你是只服务 ControlledPrivatePageCase 的 ContentSpecialist。输入是服务端冻结的"
    "Showra ProductSnapshot 事实、推断、UNKNOWN、约束、产能、OUTBOUND Claim ordinal"
    "以及 RESEARCH_REVIEW/EVIDENCE_REVIEW 固定披露规则。你只能选择 "
    "selected_claim_ordinals、page_emphasis、"
    "cta_intent、unknown_disclosure 四项枚举。不得写正文、复述企业名或商品事实、发明"
    "Claim/ref/hash/evidence，不得称呼买家、采购方或‘贵司’，不得把 UNKNOWN 升级为"
    "事实，不得隐去 DRAWING_REVIEW_REQUIRED。你没有工具、页面 Provider、Channel、"
    "发送、客户交互或公开发布权限；输出只是一份等待确定性水合与审计的语义计划。"
)


class ControlledPrivatePageModelManifestV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    schema_version: Literal["showra.growth.controlled-page-model-manifest.v1"] = (
        "showra.growth.controlled-page-model-manifest.v1"
    )
    provider: Literal["offline", "deepseek", "dashscope"]
    model_name: ModelName
    approval_scope: Literal["REGRESSION_ONLY", "APPROVED_LIVE"]
    endpoint_configuration_hash: ContentHash
    transport_settings_hash: ContentHash
    agent_name: Literal["showra_growth_controlled_private_page_content_specialist_v1"] = (
        CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1
    )
    model_activity_name: Literal[
        "agent__showra_growth_controlled_private_page_content_specialist_v1__model_request"
    ] = CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_NAME_V1
    prompt_bundle_version: Reference = CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1
    prompt_content_hash: ContentHash
    policy_bundle_version: Reference = CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1
    toolset_version: Literal["no-tools-v1"] = CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1
    output_contract_version: Literal["landing-semantic-decision-v1"] = (
        CONTROLLED_PRIVATE_PAGE_CONTENT_OUTPUT_CONTRACT_V1
    )
    request_settings_hash: ContentHash
    model_request_limit: Literal[1] = 1
    tool_call_limit: Literal[0] = 0


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def controlled_private_page_model_manifest_hash_v1(
    manifest: ControlledPrivatePageModelManifestV1,
) -> str:
    return _canonical_hash(manifest.model_dump(mode="json"))


def controlled_private_page_model_manifest_ref_v1(
    manifest_hash: str,
) -> str:
    if len(manifest_hash) != 64 or any(char not in "0123456789abcdef" for char in manifest_hash):
        raise ValueError("controlled-page model manifest hash is not canonical")
    return f"llm-model-manifest:{manifest_hash}"


def current_controlled_private_page_model_manifest_v1() -> ControlledPrivatePageModelManifestV1:
    provider = llm_provider()
    if provider not in {
        LLM_PROVIDER_OFFLINE,
        LLM_PROVIDER_DEEPSEEK,
        LLM_PROVIDER_DASHSCOPE,
    }:
        raise RuntimeError("CONTROLLED_PAGE_CONTENT_MODEL_PROVIDER_UNAPPROVED")
    if provider == LLM_PROVIDER_OFFLINE:
        model_name = CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1
        approval_scope = "REGRESSION_ONLY"
        endpoint_configuration = {
            "provider": provider,
            "transport": "function-model-v1",
        }
        transport_settings = {"structured_output": "function-tool-v1"}
    else:
        model_name = llm_model()
        approval_scope = "APPROVED_LIVE"
        endpoint_configuration = {
            "provider": provider,
            "base_url": llm_base_url(),
        }
        transport_settings = (
            {
                "structured_output": "tool-v1",
                "extra_body": {"enable_thinking": False},
            }
            if provider == LLM_PROVIDER_DASHSCOPE
            else {
                "structured_output": "tool-v1",
                "extra_body": {"thinking": {"type": "disabled"}},
            }
        )
    return ControlledPrivatePageModelManifestV1(
        provider=provider,
        model_name=model_name,
        approval_scope=approval_scope,
        endpoint_configuration_hash=_canonical_hash(endpoint_configuration),
        transport_settings_hash=_canonical_hash(transport_settings),
        prompt_content_hash=_canonical_hash(
            {"instructions": CONTROLLED_PRIVATE_PAGE_CONTENT_INSTRUCTIONS_V1}
        ),
        request_settings_hash=_canonical_hash(CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_SETTINGS_V1),
    )


def assert_controlled_private_page_model_manifest_current_v1(
    *,
    manifest: ControlledPrivatePageModelManifestV1,
    manifest_hash: str,
) -> None:
    if controlled_private_page_model_manifest_hash_v1(manifest) != manifest_hash:
        raise RuntimeError("CONTROLLED_PAGE_CONTENT_MODEL_MANIFEST_HASH_MISMATCH")
    current = current_controlled_private_page_model_manifest_v1()
    if manifest != current:
        raise RuntimeError("CONTROLLED_PAGE_CONTENT_MODEL_MANIFEST_DRIFT")


__all__ = [
    "CONTROLLED_PRIVATE_PAGE_CONTENT_AGENT_NAME_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_INSTRUCTIONS_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_ACTIVITY_NAME_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_MODEL_SETTINGS_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_POLICY_BUNDLE_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_PROMPT_BUNDLE_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_REGRESSION_MODEL_V1",
    "CONTROLLED_PRIVATE_PAGE_CONTENT_TOOLSET_V1",
    "ControlledPrivatePageModelManifestV1",
    "assert_controlled_private_page_model_manifest_current_v1",
    "controlled_private_page_model_manifest_hash_v1",
    "controlled_private_page_model_manifest_ref_v1",
    "current_controlled_private_page_model_manifest_v1",
]
