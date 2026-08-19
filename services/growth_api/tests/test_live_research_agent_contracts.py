from __future__ import annotations

import pytest
from pydantic import ValidationError

from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    AccountResearchSemanticDecisionV2,
    GrowthLeadSelectionV2,
    LiveResearchAgentLineageV2,
    MarketResearchSemanticDecisionV2,
    QueryPlanRiskReviewV2,
    RoundMetricsProjectionV2,
    RoundStrategyProposalV2,
    RoundStrategySemanticDecisionV2,
    SafeProductCandidateProjectionV2,
)
from market_research.research_source_directory import ResearchSourceProposalV1
from providers.live_account_discovery_contracts import LiveAccountDiscoverySourceTypeV2
from providers.live_search_contracts import LiveSourceAccessMethod


def _lineage() -> LiveResearchAgentLineageV2:
    return LiveResearchAgentLineageV2(
        organization_id="organization:live-agent-tests",
        team_run_id="team-run:live-agent-tests",
        work_item_ref="team-work-item:account-researcher",
        mandate_ref="growth-mandate:live-agent-tests",
        mandate_content_hash="a" * 64,
        subject_ref="product-market-hypothesis:live-agent-tests",
        subject_content_hash="b" * 64,
        prompt_bundle_version="live-research-prompts-v2",
        model_bundle_version="approved-model-bundle-v1",
        toolset_version="query-plan-proposal-only-v2",
        policy_bundle_version="live-research-policy-v2",
    )


def _variant(**updates: object) -> AccountDiscoveryQueryVariantV2:
    values: dict[str, object] = {
        "variant_id": "query-variant:oil-pump-oem",
        "intent_code": "DISCOVER_DIRECT_OEM",
        "product_terms": ("粉末冶金内外转子",),
        "application_terms": ("变速箱油泵",),
        "direct_account_role_terms": ("油泵制造商",),
        "negative_terms": ("粉末冶金供应商", "贸易商"),
        "regions": ("CN-JS",),
        "language": "zh-CN",
        "source_types": ("REGULATORY_DISCLOSURE", "OFFICIAL_WEBSITE"),
        "max_pages": 2,
        "max_calls": 2,
        "max_cost_micros": 1_000_000,
        "cursor_strategy": "FOLLOW_PROVIDER_CURSOR",
        "evidence_goal_codes": ("DIRECT_ACCOUNT_RELATIONSHIP", "MAKE_OR_BUY"),
        "stop_condition_codes": ("VARIANT_RESULTS_EXHAUSTED",),
    }
    values.update(updates)
    return AccountDiscoveryQueryVariantV2.model_validate(values)


def _plan(**updates: object) -> AccountDiscoveryQueryPlanV2:
    variant = _variant()
    values: dict[str, object] = {
        "lineage": _lineage(),
        "plan_ref": "account-discovery-query-plan:live-agent-tests:v2",
        "selected_hypothesis_ref": "product-market-hypothesis:live-agent-tests",
        "selected_hypothesis_hash": "c" * 64,
        "product_snapshot_ref": "growth-product-snapshot:live-agent-tests",
        "product_snapshot_hash": "d" * 64,
        "allowed_regions": ("CN-JS",),
        "allowed_account_types": ("油泵OEM",),
        "variants": (variant,),
        "total_max_pages": variant.max_pages,
        "total_max_calls": variant.max_calls,
        "total_max_cost_micros": variant.max_cost_micros,
        "deduplication_key_version": "account-dedup-v2",
        "expected_unknown_codes": ("CURRENT_RFQ_UNKNOWN",),
    }
    values.update(updates)
    return AccountDiscoveryQueryPlanV2.model_validate(values)


def _candidate(**updates: object) -> SafeProductCandidateProjectionV2:
    values: dict[str, object] = {
        "catalog_product_ref": "catalog-product:application-typing",
        "product_snapshot_ref": "product-snapshot:application-typing",
        "product_snapshot_hash": "5" * 64,
        "promotion_assessment_ref": "promotion-assessment:application-typing",
        "promotion_assessment_hash": "6" * 64,
        "product_name": "precision industrial component",
        "product_category": "fluid-system component",
        "verified_application_facts": ("industrial hydraulic pump",),
        "supported_application_inferences": ("industrial lubrication pump",),
        "approved_claim_refs": ("approved-claim:application-typing",),
        "evidence_refs": ("catalog-evidence:application-typing",),
    }
    values.update(updates)
    return SafeProductCandidateProjectionV2.model_validate(values)


def test_candidate_projection_separates_verified_and_supported_applications() -> None:
    candidate = _candidate()

    assert candidate.verified_application_facts == ("industrial hydraulic pump",)
    assert candidate.supported_application_inferences == ("industrial lubrication pump",)
    with pytest.raises(ValidationError, match="Extra inputs"):
        _candidate(application_facts=("unknown application",))
    with pytest.raises(ValidationError, match="requires verified or supported"):
        _candidate(
            verified_application_facts=(),
            supported_application_inferences=(),
        )
    with pytest.raises(ValidationError, match="must not overlap"):
        _candidate(
            verified_application_facts=("industrial hydraulic pump",),
            supported_application_inferences=("industrial hydraulic pump",),
        )
    with pytest.raises(ValidationError, match="cannot exceed eight"):
        _candidate(
            verified_application_facts=tuple(f"verified application {index}" for index in range(5)),
            supported_application_inferences=tuple(
                f"supported application {index}" for index in range(4)
            ),
        )


def test_query_plan_is_bounded_ref_lineage_and_zero_customer_side_effects() -> None:
    plan = _plan()

    assert len(plan.variants) == 1
    assert plan.total_max_calls == 2
    assert plan.customer_side_effects is False
    assert plan.provider_send_count == 0
    assert plan.domain_write_count == 0


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("product_terms", ("https://example.com/target",), "source URLs"),
        ("direct_account_role_terms", ("+86 138 0013 8000",), "contact data"),
        ("evidence_goal_codes", ("VERIFIED_DIRECT_ACCOUNT",), "forbidden grant"),
    ],
)
def test_query_variant_rejects_urls_contacts_and_verified_grants(
    field: str,
    value: tuple[str, ...],
    message: str,
) -> None:
    with pytest.raises(ValidationError, match=message):
        _variant(**{field: value})


def test_query_plan_rejects_duplicate_variants_and_budget_drift() -> None:
    variant = _variant()
    duplicate = variant.model_copy()

    with pytest.raises(ValidationError, match="variant ids must be unique"):
        _plan(
            variants=(variant, duplicate),
            total_max_pages=4,
            total_max_calls=4,
            total_max_cost_micros=2_000_000,
        )

    with pytest.raises(ValidationError, match="cost budget does not reconcile"):
        _plan(total_max_cost_micros=999_999)


def test_query_plan_rejects_region_outside_mandate_projection() -> None:
    outside = _variant(regions=("CN-HN",))

    with pytest.raises(ValidationError, match="regions must stay within"):
        _plan(variants=(outside,))


def test_growth_lead_select_requires_one_ref_hash_pair() -> None:
    common = {
        "lineage": _lineage(),
        "source_artifact_refs": (
            "agent-artifact:portfolio",
            "agent-artifact:market-review",
        ),
        "reason_codes": ("HYPOTHESIS_SELECTED",),
    }
    selected = GrowthLeadSelectionV2(
        **common,
        decision="SELECT",
        selected_hypothesis_proposal_ref="hypothesis-proposal:one",
        selected_hypothesis_proposal_hash="e" * 64,
    )
    assert selected.decision == "SELECT"

    with pytest.raises(ValidationError, match="only SELECT"):
        GrowthLeadSelectionV2(
            **common,
            decision="BLOCK",
            selected_hypothesis_proposal_ref="hypothesis-proposal:one",
            selected_hypothesis_proposal_hash="e" * 64,
        )


def test_market_research_semantic_decision_contains_only_model_owned_fit() -> None:
    decision = MarketResearchSemanticDecisionV2(research_fit="PROCEED")

    assert decision.model_dump(mode="json") == {"research_fit": "PROCEED"}
    with pytest.raises(ValidationError, match="Extra inputs"):
        MarketResearchSemanticDecisionV2.model_validate(
            {
                "research_fit": "PROCEED",
                "lineage": _lineage().model_dump(mode="json"),
            }
        )


def test_account_research_semantic_decision_contains_only_model_owned_fields() -> None:
    decision = AccountResearchSemanticDecisionV2(
        research_strategy="OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT"
    )

    assert decision.model_dump(mode="json") == {
        "research_strategy": "OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT",
        "source_proposals": [],
        "selected_source_ids": [],
    }
    with pytest.raises(ValidationError, match="Extra inputs"):
        AccountResearchSemanticDecisionV2.model_validate(
            {
                "research_strategy": "OFFICIAL_PUBLIC_DISCLOSURE_ONE_SHOT",
                "selected_hypothesis_ref": "hypothesis:model-must-not-copy",
            }
        )


def test_risk_allow_cannot_hide_blocked_variant() -> None:
    with pytest.raises(ValidationError, match="ALLOW cannot contain blocked"):
        QueryPlanRiskReviewV2(
            lineage=_lineage(),
            query_plan_ref="account-discovery-query-plan:one",
            query_plan_hash="f" * 64,
            decision="ALLOW",
            reviewed_variant_ids=("query-variant:one",),
            blocked_variant_ids=("query-variant:one",),
            reason_codes=("QUERY_PLAN_REVIEWED",),
        )


def test_round_metrics_and_iterate_next_plan_are_consistent() -> None:
    metrics = RoundMetricsProjectionV2(
        metrics_ref="round-metrics:one",
        metrics_hash="1" * 64,
        round_number=1,
        raw_candidate_count=10,
        accepted_candidate_count=8,
        new_candidate_count=5,
        duplicate_candidate_count=3,
        verifier_terminal_count=8,
        verified_direct_account_count=1,
        active_buyer_signal_count=0,
        charged_cost_micros=1000,
        provider_has_more=True,
        unresolved_gap_codes=("CURRENT_RFQ_UNKNOWN",),
    )
    assert metrics.new_candidate_count == 5

    with pytest.raises(ValidationError, match="ITERATE requires"):
        RoundStrategyProposalV2(
            lineage=_lineage(),
            action="ITERATE",
            metrics_ref=metrics.metrics_ref,
            metrics_hash=metrics.metrics_hash,
            source_artifact_refs=(
                "agent-artifact:account-research",
                "agent-artifact:source-verifier",
            ),
            reason_codes=("MORE_QUERY_SPACE_AVAILABLE",),
        )


def test_round_strategy_semantic_decision_is_action_only() -> None:
    decision = RoundStrategySemanticDecisionV2(action="INCONCLUSIVE")

    assert decision.model_dump(mode="json") == {"action": "INCONCLUSIVE"}
    with pytest.raises(ValidationError, match="Extra inputs"):
        RoundStrategySemanticDecisionV2.model_validate(
            {
                "action": "INCONCLUSIVE",
                "metrics_ref": "round-metrics:model-must-not-own",
            }
        )


def test_closed_schema_rejects_provider_credentials() -> None:
    document = _plan().model_dump(mode="json")
    document["api_key"] = "secret"

    with pytest.raises(ValidationError, match="Extra inputs"):
        AccountDiscoveryQueryPlanV2.model_validate(document)


def _source_proposal(**updates: object) -> ResearchSourceProposalV1:
    values: dict[str, object] = {
        "proposed_source_id": "industry-directory-auto-parts",
        "display_name": "汽车零部件行业目录",
        "source_type": LiveAccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
        "access_method": LiveSourceAccessMethod.PUBLIC_WEB,
        "industries": ("汽车零部件",),
        "regions": ("CN",),
        "terms_uri": "https://www.example.com/",
        "justification": "覆盖汽车零部件行业下游制造商发现",
    }
    values.update(updates)
    return ResearchSourceProposalV1.model_validate(values)


def test_query_plan_accepts_schema_safe_source_proposals() -> None:
    proposal = _source_proposal()
    plan = _plan(source_proposals=(proposal,))

    assert plan.source_proposals == (proposal,)
    assert plan.source_proposals[0].terms_uri == "https://www.example.com/"


def test_query_plan_rejects_duplicate_source_proposal_ids() -> None:
    proposal = _source_proposal()
    with pytest.raises(ValidationError, match="source proposal ids must be unique"):
        _plan(source_proposals=(proposal, proposal))
