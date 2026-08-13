"""LLM provider selection for offline, DeepSeek, and DashScope Qwen lanes.

Test models stay deterministic (the project gate requires explicit mocks in
tests); these tests only verify the selection and fail-closed behaviour of
``real_model_or``, never real network calls.
"""

from __future__ import annotations

import pytest
from pydantic_ai.models.function import FunctionModel

from growth_runtime.llm import (
    DEFAULT_DASHSCOPE_BASE_URL,
    DEFAULT_DASHSCOPE_MODEL,
    LLM_PROVIDER_DASHSCOPE,
    LLM_PROVIDER_DEEPSEEK,
    LLM_PROVIDER_OFFLINE,
    is_approved_live_llm_provider,
    llm_api_key,
    llm_base_url,
    llm_model,
    real_model_or,
)


def _fallback() -> FunctionModel:
    return FunctionModel(lambda messages, info: None, model_name="offline-fallback-v1")


def _set_llm_settings(monkeypatch, *, provider: str, api_key: str = "") -> None:
    """llm.py 只读 os.environ（Temporal workflow 沙箱禁止 LazySettings）。"""
    monkeypatch.setenv("GROWTH_LLM_PROVIDER", provider)
    monkeypatch.setenv("GROWTH_LLM_API_KEY", api_key)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    monkeypatch.setenv("GROWTH_LLM_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setenv("GROWTH_LLM_MODEL", "deepseek-v4-flash")


def test_offline_default_keeps_deterministic_fallback(monkeypatch) -> None:
    _set_llm_settings(monkeypatch, provider=LLM_PROVIDER_OFFLINE)
    fallback = _fallback()
    assert real_model_or(fallback) is fallback


def test_deepseek_with_key_returns_real_chat_model(monkeypatch) -> None:
    _set_llm_settings(
        monkeypatch,
        provider=LLM_PROVIDER_DEEPSEEK,
        api_key="sk-test-not-a-real-key",
    )
    model = real_model_or(_fallback())
    from pydantic_ai.models.openai import OpenAIChatModel

    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "deepseek-v4-flash"
    # provider base_url is applied through OpenAIProvider
    assert "api.deepseek.com" in str(model.provider) or "deepseek" in str(model.provider)
    # thinking must be disabled: thinking mode rejects tool_choice=required,
    # which structured outputs rely on
    assert model.settings == {"extra_body": {"thinking": {"type": "disabled"}}}


def test_deepseek_without_key_fails_closed(monkeypatch) -> None:
    _set_llm_settings(monkeypatch, provider=LLM_PROVIDER_DEEPSEEK, api_key="")
    with pytest.raises(RuntimeError, match="GROWTH_LLM_API_KEY"):
        real_model_or(_fallback())


def test_dashscope_with_existing_key_returns_qwen_chat_model(monkeypatch) -> None:
    _set_llm_settings(monkeypatch, provider=LLM_PROVIDER_DASHSCOPE)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-not-a-real-dashscope-key")
    monkeypatch.delenv("GROWTH_LLM_BASE_URL")
    monkeypatch.delenv("GROWTH_LLM_MODEL")

    model = real_model_or(_fallback())
    from pydantic_ai.models.openai import OpenAIChatModel

    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == DEFAULT_DASHSCOPE_MODEL
    assert str(model.provider.base_url).rstrip("/") == DEFAULT_DASHSCOPE_BASE_URL
    assert model.settings == {"extra_body": {"enable_thinking": False}}
    assert llm_api_key() == "sk-test-not-a-real-dashscope-key"
    assert llm_model() == DEFAULT_DASHSCOPE_MODEL
    assert llm_base_url() == DEFAULT_DASHSCOPE_BASE_URL


def test_dashscope_without_its_key_fails_closed_even_if_deepseek_key_exists(
    monkeypatch,
) -> None:
    _set_llm_settings(
        monkeypatch,
        provider=LLM_PROVIDER_DASHSCOPE,
        api_key="sk-test-deepseek-key-must-not-cross-provider-boundary",
    )
    monkeypatch.delenv("GROWTH_LLM_BASE_URL")
    monkeypatch.delenv("GROWTH_LLM_MODEL")

    with pytest.raises(RuntimeError, match="DASHSCOPE_API_KEY"):
        real_model_or(_fallback())


def test_only_explicit_real_lanes_are_approved_for_live(monkeypatch) -> None:
    assert is_approved_live_llm_provider(LLM_PROVIDER_DEEPSEEK) is True
    assert is_approved_live_llm_provider(LLM_PROVIDER_DASHSCOPE) is True
    assert is_approved_live_llm_provider(LLM_PROVIDER_OFFLINE) is False
    assert is_approved_live_llm_provider("unknown") is False

    monkeypatch.setenv("GROWTH_LLM_PROVIDER", " DASHSCOPE ")
    assert is_approved_live_llm_provider() is True


def test_unknown_provider_fails_closed(monkeypatch) -> None:
    _set_llm_settings(monkeypatch, provider="mystery-vendor")
    with pytest.raises(RuntimeError, match="未知 GROWTH_LLM_PROVIDER"):
        real_model_or(_fallback())


def test_advisory_agents_switch_to_real_model_when_configured(monkeypatch) -> None:
    """One advisory agent proves the wiring; others share the same pattern."""
    from growth_runtime import portfolio_agents

    _set_llm_settings(
        monkeypatch,
        provider=LLM_PROVIDER_DEEPSEEK,
        api_key="sk-test-not-a-real-key",
    )
    import importlib

    reloaded = importlib.reload(portfolio_agents)
    from pydantic_ai.models.openai import OpenAIChatModel

    assert isinstance(reloaded.portfolio_strategist_agent.model, OpenAIChatModel)
    # risk reviewer stays deterministic: BLOCK/REVIEW/ALLOW gates are not LLM output
    from pydantic_ai.models.function import FunctionModel

    assert isinstance(reloaded.risk_reviewer_agent.model, FunctionModel)


def test_account_researcher_and_source_verifier_share_dashscope_loader(monkeypatch) -> None:
    """Both LIVE roles use real_model_or, while their Temporal Activity names stay fixed."""
    import importlib

    from pydantic_ai.models.openai import OpenAIChatModel

    from growth_runtime import live_research_team_agents, source_verifier_agents

    _set_llm_settings(monkeypatch, provider=LLM_PROVIDER_DASHSCOPE)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-not-a-real-dashscope-key")
    monkeypatch.delenv("GROWTH_LLM_BASE_URL")
    monkeypatch.delenv("GROWTH_LLM_MODEL")
    try:
        team_reloaded = importlib.reload(live_research_team_agents)
        verifier_reloaded = importlib.reload(source_verifier_agents)

        assert isinstance(team_reloaded.live_account_researcher_agent_v2.model, OpenAIChatModel)
        assert team_reloaded.live_account_researcher_agent_v2.model.model_name == "qwen-plus"
        assert isinstance(verifier_reloaded.source_verifier_agent_v3.model, OpenAIChatModel)
        assert verifier_reloaded.source_verifier_agent_v3.model.model_name == "qwen-plus"
        assert (
            team_reloaded.LIVE_ACCOUNT_RESEARCHER_MODEL_ACTIVITY_V2
            == "agent__showra_growth_live_account_researcher_v2__model_request"
        )
        assert (
            verifier_reloaded.source_verifier_agent_v3.name
            == "showra_growth_source_verifier_live_v3"
        )
    finally:
        monkeypatch.setenv("GROWTH_LLM_PROVIDER", LLM_PROVIDER_OFFLINE)
        importlib.reload(live_research_team_agents)
        importlib.reload(source_verifier_agents)


def test_contract_ref_fields_carry_copy_guidance_for_real_models() -> None:
    """契约 ref/hash/code 字段带 description，引导真实 LLM 从输入复制。

    FunctionModel 时代这些字段由确定性代码填充；真实模型只能按 tool schema
    的 description 理解「复制输入、禁止发明」的规则，删除 description 会让
    DeepSeek 生成不合法值导致输出校验失败。
    """
    from growth_runtime.portfolio_contracts import (
        ContentHash,
        ReasonCode,
        Reference,
    )

    reference_metadata = next(m for m in Reference.__metadata__ if hasattr(m, "description"))
    assert "逐字原样复制" in reference_metadata.description
    assert "禁止" in reference_metadata.description
    content_hash_metadata = next(m for m in ContentHash.__metadata__ if hasattr(m, "description"))
    assert "复制" in content_hash_metadata.description
    reason_code_metadata = next(m for m in ReasonCode.__metadata__ if hasattr(m, "description"))
    assert "禁止发明" in reason_code_metadata.description
