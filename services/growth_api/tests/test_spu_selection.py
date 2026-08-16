from __future__ import annotations

from growth_runtime.spu_selection import (
    generate_spu_selection,
    spu_selection_agent_v1,
    spu_selection_regression_model_v1,
)


def _payload():
    return {
        "research_scope": {
            "product_terms": ["粉末冶金内外转子"],
            "application_terms": ["油泵"],
            "application_scenario": "润滑油泵及小型容积泵用内外转子组件候选应用",
            "target_account_type": "液压设备 OEM",
        },
        "products": [
            {
                "snapshot_id": "11111111-1111-1111-1111-111111111111",
                "name": "粉末冶金内外转子组件",
                "category": "sintered-pump-rotors",
                "model_number": "PM-GEROTOR-001",
            },
            {
                "snapshot_id": "22222222-2222-2222-2222-222222222222",
                "name": "齿轮泵与转子样件 P-01",
                "category": "sintered-transmission-parts",
                "model_number": "PM-BATCH-P-01",
            },
            {
                "snapshot_id": "33333333-3333-3333-3333-333333333333",
                "name": "滑动轴承与轴套样件 B-06",
                "category": "sintered-bearings-bushings",
                "model_number": "PM-BATCH-B-06",
            },
        ],
    }


def test_generate_spu_selection_returns_selected_ids_from_regression_model():
    with spu_selection_agent_v1.override(model=spu_selection_regression_model_v1):
        result = generate_spu_selection(_payload())

    assert result["model_request_count"] == 1
    # Regression model selects every candidate ordinal, preserving order.
    assert result["selected_snapshot_ids"] == (
        "11111111-1111-1111-1111-111111111111",
        "22222222-2222-2222-2222-222222222222",
        "33333333-3333-3333-3333-333333333333",
    )
    assert result["rationale"]
