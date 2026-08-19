"""Doubao whole-web Search-stage 执行器测试（MockTransport，无真实网络）。"""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    LiveResearchAgentLineageV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_doubao_search import (
    DOUBAO_NETWORK_POLICY_HASH,
    DoubaoWholeWebSearchExecutorV1,
    LiveResearchDoubaoSearchExecutionRequestV1,
    LiveResearchDoubaoSearchExecutionResultV1,
    _selected_whole_web_variant,
)
from providers.doubao_account_discovery import DoubaoAccountDiscoveryProvider
from providers.doubao_web_search import DOUBAO_WEB_SEARCH_SOURCE_ID

TERMS_HASH = f"sha256:{'a' * 64}"
HMAC_KEY = b"separate-doubao-wholeweb-source-32!"
RECEIPT_HMAC_KEY = b"separate-doubao-wholeweb-receipt-32!"


def _provider(handler) -> DoubaoAccountDiscoveryProvider:
    return DoubaoAccountDiscoveryProvider(
        access_key_id="AKLTtest",
        secret_access_key="test-secret",
        source_ref_hmac_key=HMAC_KEY,
        response_receipt_hmac_key=RECEIPT_HMAC_KEY,
        response_receipt_key_id="doubao-response-receipt-key",
        response_receipt_key_version="v1",
        terms_content_hash=TERMS_HASH,
        regions=("CN",),
        languages=("zh-CN",),
        transport=httpx.MockTransport(handler),
    )


def _corporate_web_results() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {
                "ResultCount": 1,
                "TimeCost": 100,
                "WebResults": [
                    {
                        "Title": "常州精研粉末冶金有限公司官方网站",
                        "Url": "https://buyer.example.com/company/profile",
                        "SiteName": "企业官网",
                        "Summary": "常州精研粉末冶金有限公司生产粉末冶金齿轮。",
                    }
                ],
            },
        },
    )


def _whole_web_plan() -> AccountDiscoveryQueryPlanV2:
    variant = AccountDiscoveryQueryVariantV2(
        variant_id="query-variant:whole-web",
        intent_code="WHOLE_WEB_BUYER_DISCOVERY",
        product_terms=("粉末冶金内外转子",),
        application_terms=("采购",),
        direct_account_role_terms=("电机OEM",),
        negative_terms=(),
        regions=("CN",),
        language="zh-CN",
        source_types=("PUBLIC_PROCUREMENT", "OFFICIAL_WEBSITE", "INDUSTRY_STANDARD"),
        max_pages=1,
        max_calls=1,
        max_cost_micros=2_000_000,
        cursor_strategy="FIRST_PAGE_ONLY",
        evidence_goal_codes=("DIRECT_ACCOUNT_ROLE", "CORPORATE_IDENTITY"),
        stop_condition_codes=("FIRST_PAGE_COMPLETED",),
    )
    return AccountDiscoveryQueryPlanV2(
        lineage=LiveResearchAgentLineageV2(
            organization_id="organization:whole-web",
            team_run_id="team-run:whole-web",
            work_item_ref="team-work-item:account-researcher",
            mandate_ref="growth-mandate:whole-web",
            mandate_content_hash="1" * 64,
            subject_ref="product-market-hypothesis:whole-web",
            subject_content_hash="2" * 64,
            prompt_bundle_version="live-research-prompts-v2",
            model_bundle_version="approved-model-bundle-v1",
            toolset_version="query-plan-proposal-only-v2",
            policy_bundle_version="live-research-policy-v2",
        ),
        plan_ref="account-discovery-query-plan:whole-web:v2",
        selected_hypothesis_ref="product-market-hypothesis:whole-web",
        selected_hypothesis_hash="3" * 64,
        product_snapshot_ref="growth-product-snapshot:pm-gerotor-001",
        product_snapshot_hash="4" * 64,
        allowed_regions=("CN",),
        allowed_account_types=("电机OEM",),
        variants=(variant,),
        total_max_pages=1,
        total_max_calls=1,
        total_max_cost_micros=2_000_000,
        deduplication_key_version="account-dedup-v2",
        expected_unknown_codes=("ACTIVE_BUYER_SIGNAL_UNKNOWN",),
    )


def _request(plan: AccountDiscoveryQueryPlanV2) -> LiveResearchDoubaoSearchExecutionRequestV1:
    return LiveResearchDoubaoSearchExecutionRequestV1(
        organization_id="organization:whole-web",
        team_run_id="team-run:whole-web",
        query_plan=plan,
        query_plan_artifact_ref="agent-artifact:whole-web-plan",
        query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
        allowed_regions=("CN",),
        variant_id="query-variant:whole-web",
        source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
        network_policy_hash=DOUBAO_NETWORK_POLICY_HASH,
        max_calls=1,
        max_cost_micros=2_000_000,
    )


def test_selected_whole_web_variant() -> None:
    variant = _selected_whole_web_variant(_whole_web_plan())
    assert variant is not None
    assert variant.variant_id == "query-variant:whole-web"


def test_request_rejects_wrong_network_policy_hash() -> None:
    plan = _whole_web_plan()
    with pytest.raises(ValidationError):
        LiveResearchDoubaoSearchExecutionRequestV1(
            organization_id="organization:whole-web",
            team_run_id="team-run:whole-web",
            query_plan=plan,
            query_plan_artifact_ref="agent-artifact:whole-web-plan",
            query_plan_artifact_hash=canonical_live_research_agent_hash(plan),
            allowed_regions=("CN",),
            variant_id="query-variant:whole-web",
            source_id=DOUBAO_WEB_SEARCH_SOURCE_ID,
            network_policy_hash="sha256:" + "0" * 64,
            max_calls=1,
            max_cost_micros=2_000_000,
        )


def test_executor_returns_unverified_candidates() -> None:
    plan = _whole_web_plan()
    executor = DoubaoWholeWebSearchExecutorV1(
        provider_factory=lambda: _provider(lambda _req: _corporate_web_results())
    )
    result = executor.execute(_request(plan))
    assert isinstance(result, LiveResearchDoubaoSearchExecutionResultV1)
    assert result.candidate_identity_status == "UNVERIFIED"
    assert result.candidate_region_scope_status == "UNKNOWN"
    assert result.discovery_provider_call_count == 1
    assert result.source_fetch_attempt_count == 0
    assert result.qualification_grant_count == 0
    assert result.journey_write_count == 0
    assert result.provider_send_count == 0
    assert result.customer_side_effect_count == 0
    assert len(result.discovery.candidates) == 1
    candidate = result.discovery.candidates[0]
    assert candidate.legal_name_hint == "常州精研粉末冶金有限公司"
    assert candidate.source_uri == "https://buyer.example.com/company/profile"
    assert candidate.variant_id == "query-variant:whole-web"
