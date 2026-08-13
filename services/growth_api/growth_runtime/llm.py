"""获准真实 LLM 接入（OpenAI-compatible DeepSeek / DashScope Qwen）。

默认 ``offline`` 模式保持 FunctionModel/TestModel 确定性回归；设置
``GROWTH_LLM_PROVIDER=deepseek`` 后使用 ``GROWTH_LLM_API_KEY``；设置为
``dashscope`` 后复用部署环境已有的 ``DASHSCOPE_API_KEY``。任一真实 provider
缺少对应 API key 时都**显式失败**，绝不静默回退到 mock 或 fixture 数据。

配置只从 ``os.environ`` 读取（与 ``django.conf.settings`` 的 env 注入同源，
``.env`` 由 django-environ 在启动时加载进 ``os.environ``）。本模块被
Temporal workflow 沙箱内的建议层 Agent 模块在导入期引用，沙箱禁止代理对象
（``LazySettings``）访问，因此**不得导入 Django settings**。
"""

from __future__ import annotations

import os
from typing import Any

LLM_PROVIDER_OFFLINE = "offline"
LLM_PROVIDER_DEEPSEEK = "deepseek"
LLM_PROVIDER_DASHSCOPE = "dashscope"
SUPPORTED_LLM_PROVIDERS = (
    LLM_PROVIDER_OFFLINE,
    LLM_PROVIDER_DEEPSEEK,
    LLM_PROVIDER_DASHSCOPE,
)
APPROVED_LIVE_LLM_PROVIDERS = (
    LLM_PROVIDER_DEEPSEEK,
    LLM_PROVIDER_DASHSCOPE,
)

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4-flash"
DEFAULT_DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_DASHSCOPE_MODEL = "qwen-plus"

# Backwards-compatible names for callers/tests which treated the historical
# DeepSeek-only values as the generic defaults.
DEFAULT_LLM_BASE_URL = DEFAULT_DEEPSEEK_BASE_URL
DEFAULT_LLM_MODEL = DEFAULT_DEEPSEEK_MODEL


def llm_provider() -> str:
    return os.environ.get("GROWTH_LLM_PROVIDER", LLM_PROVIDER_OFFLINE).strip().lower()


def llm_model() -> str:
    configured = os.environ.get("GROWTH_LLM_MODEL", "").strip()
    if configured:
        return configured
    if llm_provider() == LLM_PROVIDER_DASHSCOPE:
        return DEFAULT_DASHSCOPE_MODEL
    return DEFAULT_DEEPSEEK_MODEL


def llm_base_url() -> str:
    configured = os.environ.get("GROWTH_LLM_BASE_URL", "").strip()
    if configured:
        return configured
    if llm_provider() == LLM_PROVIDER_DASHSCOPE:
        return DEFAULT_DASHSCOPE_BASE_URL
    return DEFAULT_DEEPSEEK_BASE_URL


def llm_api_key() -> str:
    if llm_provider() == LLM_PROVIDER_DASHSCOPE:
        return os.environ.get("DASHSCOPE_API_KEY", "").strip()
    return os.environ.get("GROWTH_LLM_API_KEY", "").strip()


def is_approved_live_llm_provider(provider: str | None = None) -> bool:
    """Return whether ``provider`` is an explicitly approved real-model lane."""

    selected = llm_provider() if provider is None else provider.strip().lower()
    return selected in APPROVED_LIVE_LLM_PROVIDERS


def _deepseek_model() -> Any:
    """构造 DeepSeek OpenAIChatModel；缺失凭据或模型名未配置时显式失败。

    deepseek-v4-flash 默认开启 thinking，而 thinking 模式不接受
    ``tool_choice=required``（PydanticAI 结构化输出的必需机制），因此通过
    ``extra_body`` 显式关闭 thinking。
    """
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    api_key = llm_api_key()
    if not api_key:
        raise RuntimeError(
            "GROWTH_LLM_PROVIDER=deepseek 需要 GROWTH_LLM_API_KEY；拒绝静默回退到 mock/fixture 数据"
        )
    model_name = llm_model()
    if not model_name:
        raise RuntimeError("GROWTH_LLM_PROVIDER=deepseek 需要 GROWTH_LLM_MODEL")
    return OpenAIChatModel(
        model_name,
        provider=OpenAIProvider(base_url=llm_base_url(), api_key=api_key),
        settings={"extra_body": {"thinking": {"type": "disabled"}}},
    )


def _dashscope_model() -> Any:
    """构造 DashScope Qwen OpenAIChatModel；缺失凭据时显式失败。

    Qwen 混合思考模型的结构化输出在本路径固定关闭 thinking，避免将推理内容
    混入 Agent 的严格输出契约，并保持一次有界 model Activity。
    """

    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    api_key = llm_api_key()
    if not api_key:
        raise RuntimeError(
            "GROWTH_LLM_PROVIDER=dashscope 需要 DASHSCOPE_API_KEY；拒绝静默回退到 mock/fixture 数据"
        )
    model_name = llm_model()
    if not model_name:
        raise RuntimeError("GROWTH_LLM_PROVIDER=dashscope 需要 GROWTH_LLM_MODEL")
    return OpenAIChatModel(
        model_name,
        provider=OpenAIProvider(base_url=llm_base_url(), api_key=api_key),
        settings={"extra_body": {"enable_thinking": False}},
    )


def real_model_or(fallback: Any) -> Any:
    """真实 provider 返回获准模型；offline 返回 fallback；其余显式失败。"""
    provider = llm_provider()
    if provider == LLM_PROVIDER_OFFLINE:
        return fallback
    if provider == LLM_PROVIDER_DEEPSEEK:
        return _deepseek_model()
    if provider == LLM_PROVIDER_DASHSCOPE:
        return _dashscope_model()
    raise RuntimeError(
        f"未知 GROWTH_LLM_PROVIDER={provider}；允许 {', '.join(SUPPORTED_LLM_PROVIDERS)}"
    )
