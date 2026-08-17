from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from growth_runtime.downstream_target_activities import (
    DownstreamTargetRuntimeActivitiesV1,
    InMemoryDownstreamTargetRuntimePortV1,
)
from growth_runtime.downstream_target_contracts import (
    DownstreamTargetEvaluateInputV1,
    DownstreamTargetFetchResultV1,
    DownstreamTargetMatchResultV1,
    DownstreamTargetRunInputV1,
    DownstreamTargetRunResultV1,
)


def _run_input() -> DownstreamTargetRunInputV1:
    return DownstreamTargetRunInputV1(
        organization_id="org-1",
        candidate_observation_id="candidate-1",
        platform="GONGCHANG",
        company_name="济南元懿液压设备有限公司",
        profile_url="https://qiye.gongchang.com/jinanyy/",
        produced_at=datetime(2026, 8, 17, tzinfo=UTC),
    )


def _evaluate_input() -> DownstreamTargetEvaluateInputV1:
    run_input = _run_input()
    return DownstreamTargetEvaluateInputV1(
        run_input=run_input,
        fetch_result=DownstreamTargetFetchResultV1(
            source_hash="sha256:" + "0" * 64,
            industry_tags=("液压泵",),
            public_contact=(),
            removed_contact_count=0,
            fetched_at=run_input.produced_at,
        ),
        match_result=DownstreamTargetMatchResultV1(
            verdict="DOWNSTREAM",
            rationale="齿轮泵是粉末冶金件的典型下游应用。",
        ),
    )


def test_activity_fetches_and_evaluates_with_zero_side_effects():
    port = InMemoryDownstreamTargetRuntimePortV1()
    activities = DownstreamTargetRuntimeActivitiesV1(port)
    run_input = _run_input()

    fetch_result = asyncio.run(activities.fetch_downstream_target(run_input))
    result = asyncio.run(activities.evaluate_downstream_target(_evaluate_input()))

    assert fetch_result.industry_tags == ("液压泵",)
    assert result.decision == "QUALIFIED"
    assert result.customer_side_effect_count == 0
    assert result.provider_send_count == 0


def test_result_dto_rejects_side_effects_at_type_level():
    with pytest.raises(ValidationError):
        DownstreamTargetRunResultV1(
            decision="QUALIFIED",
            reason_codes=(),
            evidence_ref="b2b-evidence:x",
            receipt_ref="downstream-receipt:x",
            removed_contact_count=0,
            customer_side_effect_count=1,
            provider_send_count=0,
        )
