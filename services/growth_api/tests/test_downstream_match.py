from __future__ import annotations

from growth_runtime.downstream_match import (
    downstream_match_agent_v1,
    downstream_match_regression_model_v1,
    generate_downstream_match,
)


def _payload():
    return {
        "candidate_name": "济南元懿液压设备有限公司",
        "industry_tags": ["齿轮泵", "液压泵", "液压元件"],
        "product_lines": ["CBG 系列齿轮泵", "液压泵站", "液压阀组"],
    }


def test_generate_downstream_match_returns_downstream_from_regression_model():
    with downstream_match_agent_v1.override(model=downstream_match_regression_model_v1):
        result = generate_downstream_match(_payload())

    assert result["verdict"] == "DOWNSTREAM"
    assert result["rationale"]
    assert result["model_request_count"] == 1


def test_regression_model_echoes_candidate_name():
    with downstream_match_agent_v1.override(model=downstream_match_regression_model_v1):
        result = generate_downstream_match(_payload())

    assert "济南元懿液压设备有限公司" in result["rationale"]
