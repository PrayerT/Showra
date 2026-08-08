"""获准真实 LLM 接入（DeepSeek OpenAI 兼容端点）。

默认 ``offline`` 模式保持 FunctionModel/TestModel 确定性回归；设置
``GROWTH_LLM_PROVIDER=deepseek`` 后，建议层 Agent 改用 ``GROWTH_LLM_API_KEY``
连接获准真实模型。deepseek 模式缺少 API key 时**显式失败**，绝不静默回退到
mock 或 fixture 数据（与 dashscope 缺 key 显式失败同一约束）。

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
SUPPORTED_LLM_PROVIDERS = (LLM_PROVIDER_OFFLINE, LLM_PROVIDER_DEEPSEEK)

DEFAULT_LLM_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_LLM_MODEL = "deepseek-v4-flash"


def llm_provider() -> str:
    return os.environ.get("GROWTH_LLM_PROVIDER", LLM_PROVIDER_OFFLINE)


def llm_model() -> str:
    return os.environ.get("GROWTH_LLM_MODEL", DEFAULT_LLM_MODEL)


def llm_base_url() -> str:
    return os.environ.get("GROWTH_LLM_BASE_URL", DEFAULT_LLM_BASE_URL)


def llm_api_key() -> str:
    return os.environ.get("GROWTH_LLM_API_KEY", "")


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


def real_model_or(fallback: Any) -> Any:
    """deepseek 模式返回真实模型；offline 模式返回 fallback；其余情况显式失败。"""
    provider = llm_provider()
    if provider == LLM_PROVIDER_OFFLINE:
        return fallback
    if provider == LLM_PROVIDER_DEEPSEEK:
        return _deepseek_model()
    raise RuntimeError(
        f"未知 GROWTH_LLM_PROVIDER={provider}；允许 {', '.join(SUPPORTED_LLM_PROVIDERS)}"
    )
