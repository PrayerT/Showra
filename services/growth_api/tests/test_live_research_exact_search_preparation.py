from __future__ import annotations

from datetime import UTC, datetime

import pytest

from growth_runtime.journey_contracts import canonical_payload_hash
from growth_runtime.live_research_agent_contracts import (
    AccountDiscoveryQueryPlanV2,
    AccountDiscoveryQueryVariantV2,
    AccountDiscoverySourceTypeV2,
    GrowthLeadDecisionV2,
    GrowthLeadSelectionV2,
    LiveHypothesisProposalV2,
    LiveResearchAgentLineageV2,
    QueryPlanRiskDecisionV2,
    QueryPlanRiskReviewV2,
    canonical_live_research_agent_hash,
)
from growth_runtime.live_research_exact_search_contracts import (
    ExactSearchExecutionDispositionV1,
    ExactSearchPreparationStatusV1,
    LiveResearchAcceptedAgentStageV1,
    LiveResearchExactSearchAuthorityV1,
    LiveResearchExactSearchPreparationRequestV1,
    LiveResearchExactSearchProductBindingV1,
    LiveResearchExactSearchProviderSnapshotV1,
)
from growth_runtime.live_research_exact_search_preparation import (
    LiveResearchExactSearchPreparationConflict,
    prepare_live_research_exact_search_v1,
    reconcile_live_research_exact_search_preparation_v1,
)
from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_team_contracts import LiveResearchTeamRoleV1


def _lineage(work_item_ref: str) -> LiveResearchAgentLineageV2:
    return LiveResearchAgentLineageV2(
        organization_id="organization:exact-search-test",
        team_run_id="team-run:exact-search-test",
        work_item_ref=work_item_ref,
        mandate_ref="mandate:exact-search-test",
        mandate_content_hash="1" * 64,
        subject_ref="portfolio:exact-search-test",
        subject_content_hash="2" * 64,
        prompt_bundle_version="prompt-bundle:v2",
        model_bundle_version="model-bundle:v2",
        toolset_version="toolset:v2",
        policy_bundle_version="policy-bundle:v2",
    )


def _stage(
    role: LiveResearchTeamRoleV1,
    *,
    work_item_ref: str,
    artifact_ref: str,
    artifact_hash: str,
    decision: str = "PROCEED",
) -> LiveResearchAcceptedAgentStageV1:
    return LiveResearchAcceptedAgentStageV1(
        organization_id="organization:exact-search-test",
        team_run_id="team-run:exact-search-test",
        work_item_ref=work_item_ref,
        role=role,
        artifact_ref=artifact_ref,
        artifact_hash=artifact_hash,
        application_ref=f"agent-application:{role.value.lower()}:exact-search-test",
        application_hash=canonical_payload_hash(
            {
                "role": role.value,
                "artifact_ref": artifact_ref,
                "artifact_hash": artifact_hash,
                "decision": decision,
            }
        ),
        application_service_version="live-agent-application-service:v2",
        application_policy_version="live-agent-application-policy:v2",
        application_target_ref="portfolio:exact-search-test",
        application_target_content_hash="2" * 64,
        business_decision=decision,
    )


def _request() -> LiveResearchExactSearchPreparationRequestV1:
    proposal = LiveHypothesisProposalV2(
        lineage=_lineage("work-item:portfolio-strategist"),
        proposal_ref="hypothesis-proposal:exact-search-test",
        catalog_product_ref="catalog-product:precision-component",
        product_snapshot_ref="product-snapshot:precision-component:v7",
        product_snapshot_hash="3" * 64,
        promotion_assessment_ref="promotion-assessment:precision-component:v7",
        promotion_assessment_hash="4" * 64,
        application_scenario="Precision drive assembly",
        downstream_industry="Industrial machinery manufacturers",
        target_account_type="Industrial equipment OEM",
        geographic_regions=("CN-JS", "CN-ZJ"),
        value_chain_position="Direct component procurement",
        value_proposition="Stable precision component supply",
        conversion_action="Validate public buyer evidence",
        supporting_evidence_refs=(
            "catalog-evidence:precision-component:v7",
            "approved-claim:precision-component:v3",
        ),
        assumption_codes=("DIRECT_BUYER_RELATION_REQUIRES_VERIFICATION",),
        unknown_codes=("CURRENT_PROCUREMENT_STATUS_UNKNOWN",),
        risk_codes=("NO_CUSTOMER_CONTACT_ALLOWED",),
        exclusion_terms=("recruitment", "consumer retail"),
    )
    proposal_hash = canonical_live_research_agent_hash(proposal)
    hypothesis_stage = _stage(
        LiveResearchTeamRoleV1.PORTFOLIO_STRATEGIST,
        work_item_ref=proposal.lineage.work_item_ref,
        artifact_ref="agent-artifact:hypothesis-proposal",
        artifact_hash=proposal_hash,
    )
    growth = GrowthLeadSelectionV2(
        lineage=_lineage("work-item:growth-lead"),
        decision=GrowthLeadDecisionV2.SELECT,
        selected_hypothesis_proposal_ref=proposal.proposal_ref,
        selected_hypothesis_proposal_hash=proposal_hash,
        source_artifact_refs=(
            hypothesis_stage.artifact_ref,
            "agent-artifact:market-research-review",
        ),
        reason_codes=("HYPOTHESIS_SELECTED_BY_DETERMINISTIC_GATE",),
    )
    growth_stage = _stage(
        LiveResearchTeamRoleV1.GROWTH_LEAD,
        work_item_ref=growth.lineage.work_item_ref,
        artifact_ref="agent-artifact:growth-lead-selection",
        artifact_hash=canonical_live_research_agent_hash(growth),
    )
    variants = (
        AccountDiscoveryQueryVariantV2(
            variant_id="query-variant:official-sites:jiangsu",
            intent_code="DIRECT_ACCOUNT_ROLE_DISCOVERY",
            product_terms=("precision component", "drive assembly"),
            application_terms=("industrial equipment",),
            direct_account_role_terms=("manufacturer", "procurement"),
            negative_terms=("recruitment", "consumer retail"),
            regions=("CN-JS",),
            language="zh-CN",
            source_types=(AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,),
            max_pages=2,
            max_calls=2,
            max_cost_micros=400_000,
            cursor_strategy="FOLLOW_PROVIDER_CURSOR",
            evidence_goal_codes=("PUBLIC_DIRECT_BUYER_RELATION_EVIDENCE",),
            stop_condition_codes=("VARIANT_CALL_BUDGET_EXHAUSTED",),
        ),
        AccountDiscoveryQueryVariantV2(
            variant_id="query-variant:disclosures:zhejiang",
            intent_code="PROCUREMENT_SIGNAL_DISCOVERY",
            product_terms=("precision component",),
            application_terms=("drive system",),
            direct_account_role_terms=("manufacturer", "tender"),
            negative_terms=("distributor",),
            regions=("CN-ZJ",),
            language="zh-CN",
            source_types=(AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,),
            max_pages=1,
            max_calls=2,
            max_cost_micros=300_000,
            cursor_strategy="FIRST_PAGE_ONLY",
            evidence_goal_codes=("PUBLIC_PROCUREMENT_SIGNAL_EVIDENCE",),
            stop_condition_codes=("VARIANT_EVIDENCE_GOAL_REACHED",),
        ),
    )
    query_plan = AccountDiscoveryQueryPlanV2(
        lineage=_lineage("work-item:account-researcher"),
        plan_ref="account-discovery-query-plan:exact-search-test",
        selected_hypothesis_ref=proposal.proposal_ref,
        selected_hypothesis_hash=proposal_hash,
        product_snapshot_ref=proposal.product_snapshot_ref,
        product_snapshot_hash=proposal.product_snapshot_hash,
        allowed_regions=proposal.geographic_regions,
        allowed_account_types=(proposal.target_account_type,),
        variants=variants,
        total_max_pages=sum(item.max_pages for item in variants),
        total_max_calls=sum(item.max_calls for item in variants),
        total_max_cost_micros=sum(item.max_cost_micros for item in variants),
        deduplication_key_version="account-domain-dedup:v2",
        expected_unknown_codes=("CURRENT_PROCUREMENT_STATUS_UNKNOWN",),
    )
    query_plan_hash = canonical_live_research_agent_hash(query_plan)
    query_stage = _stage(
        LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
        work_item_ref=query_plan.lineage.work_item_ref,
        artifact_ref="agent-artifact:account-discovery-query-plan",
        artifact_hash=query_plan_hash,
    )
    risk_review = QueryPlanRiskReviewV2(
        lineage=_lineage("work-item:risk-reviewer"),
        query_plan_ref=query_plan.plan_ref,
        query_plan_hash=query_plan_hash,
        decision=QueryPlanRiskDecisionV2.ALLOW,
        reviewed_variant_ids=tuple(item.variant_id for item in variants),
        reason_codes=("DETERMINISTIC_QUERY_PLAN_GATE_ALLOWED",),
    )
    risk_stage = _stage(
        LiveResearchTeamRoleV1.RISK_REVIEWER,
        work_item_ref=risk_review.lineage.work_item_ref,
        artifact_ref="agent-artifact:query-plan-risk-review",
        artifact_hash=canonical_live_research_agent_hash(risk_review),
        decision="ALLOW",
    )
    product_truth = LiveResearchProductTruthReceiptV1(
        organization_id="organization:exact-search-test",
        team_id="company-team:exact-search-test",
        runtime_binding_id="runtime-binding:exact-search-test",
        requesting_team_run_ref="team-run:exact-search-test",
        activation_epoch=3,
        binding_generation=5,
        mandate_ref="mandate:exact-search-test",
        mandate_version=7,
        mandate_content_hash="1" * 64,
        effective_operator_ref="operator:mandate-activator",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref="portfolio-materialization:exact-search-test",
        portfolio_snapshot_ref="portfolio-snapshot:exact-search-test:v7",
        portfolio_snapshot_hash="sha256:" + "5" * 64,
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=proposal.promotion_assessment_ref,
                content_hash="sha256:" + proposal.promotion_assessment_hash,
                status="READY",
            ),
        ),
        status_counts=LiveResearchProductTruthStatusCountsV1(
            ready=1,
            not_ready=0,
            review_required=0,
        ),
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=0,
            review_required=0,
        ),
        ready_product_count=1,
        catalog_product_count=1,
        catalog_calls=LiveResearchCatalogCallCountsV1(
            fetch_portfolio_page=1,
            fetch_product_snapshot=1,
            fetch_product_evidence=1,
            fetch_product_event_page=1,
            total=4,
        ),
        portfolio_admitted=True,
        reason_codes=("LIVE_PRODUCT_TRUTH_READY",),
    )
    product_binding = LiveResearchExactSearchProductBindingV1(
        organization_id=product_truth.organization_id,
        materialization_team_run_ref=product_truth.materialization_team_run_ref,
        portfolio_snapshot_ref=product_truth.portfolio_snapshot_ref,
        portfolio_snapshot_hash=product_truth.portfolio_snapshot_hash,
        catalog_product_ref=proposal.catalog_product_ref,
        product_snapshot_ref=proposal.product_snapshot_ref,
        product_snapshot_hash=proposal.product_snapshot_hash,
        promotion_assessment_ref=proposal.promotion_assessment_ref,
        promotion_assessment_hash=proposal.promotion_assessment_hash,
        assessment_gate_content_hashes=("sha256:" + "6" * 64,),
    )
    authority = LiveResearchExactSearchAuthorityV1(
        organization_id=product_truth.organization_id,
        team_id=product_truth.team_id,
        runtime_binding_id=product_truth.runtime_binding_id,
        team_run_id=product_truth.requesting_team_run_ref,
        activation_epoch=product_truth.activation_epoch,
        binding_generation=product_truth.binding_generation,
        mandate_ref=product_truth.mandate_ref,
        mandate_version=product_truth.mandate_version,
        mandate_content_hash=product_truth.mandate_content_hash,
        subject_ref=proposal.lineage.subject_ref,
        subject_content_hash=proposal.lineage.subject_content_hash,
        allowed_catalog_product_refs=(proposal.catalog_product_ref,),
        allowed_regions=proposal.geographic_regions,
        allowed_account_types=(proposal.target_account_type,),
        blocked_regions=(),
        blocked_industries=("Consumer gambling",),
        total_research_budget_micros=1_000_000,
        scheduled_for=datetime(2026, 8, 10, 9, 0, tzinfo=UTC),
        query_published_after=datetime(2026, 8, 1, tzinfo=UTC),
        query_published_before=datetime(2026, 8, 9, tzinfo=UTC),
        mandate_expires_at=datetime(2026, 8, 20, tzinfo=UTC),
    )
    provider = LiveResearchExactSearchProviderSnapshotV1(
        organization_id=product_truth.organization_id,
        provider_binding_ref="provider-binding:dashscope-web-search:v4",
        provider_binding_fingerprint="sha256:" + "7" * 64,
        provider_admission_ref="provider-admission:dashscope-web-search:v4",
        provider_admission_hash="sha256:" + "8" * 64,
        provider_id="dashscope-web-search",
        provider_version="dashscope-web-search:v4",
        binding_version="provider-binding:v4",
        provider_registry_hash="sha256:" + "9" * 64,
        provider_capabilities_hash="sha256:" + "a" * 64,
        source_id="source:dashscope-public-web",
        source_policy_set_hash="sha256:" + "b" * 64,
        source_policy_hash="sha256:" + "c" * 64,
        network_policy_hash="sha256:" + "d" * 64,
        authorization_basis="PUBLIC_CORPORATE",
        access_method="OFFICIAL_PUBLIC_API",
        allowed_purposes=("buyer-evidence-research",),
        prohibited_purposes=("customer-contact",),
        regions=("CN",),
        languages=("zh-CN",),
        source_types=(
            AccountDiscoverySourceTypeV2.OFFICIAL_WEBSITE,
            AccountDiscoverySourceTypeV2.REGULATORY_DISCLOSURE,
        ),
        max_page_size=20,
        request_page_size=20,
        stage_call_limit=8,
        stage_cost_limit_micros=1_000_000,
        max_cost_micros_per_request=500_000,
        admitted_at=datetime(2026, 8, 1, tzinfo=UTC),
        expires_at=datetime(2026, 8, 31, tzinfo=UTC),
        source_policy_expires_at=datetime(2026, 8, 30, tzinfo=UTC),
        response_receipt_key_id="receipt-key:dashscope-search",
        response_receipt_key_version="receipt-key-version:v2",
        response_receipt_key_sha256="sha256:" + "e" * 64,
    )
    return LiveResearchExactSearchPreparationRequestV1(
        idempotency_key="exact-search-preparation:team-run-test:round-1",
        authority=authority,
        authority_hash=canonical_payload_hash(authority),
        product_truth_receipt=product_truth,
        product_truth_receipt_hash=canonical_payload_hash(product_truth),
        product_binding=product_binding,
        product_binding_hash=canonical_payload_hash(product_binding),
        hypothesis_proposal=proposal,
        hypothesis_stage=hypothesis_stage,
        growth_lead_selection=growth,
        growth_lead_stage=growth_stage,
        query_plan=query_plan,
        query_plan_stage=query_stage,
        risk_review=risk_review,
        risk_review_stage=risk_stage,
        provider_snapshot=provider,
        provider_snapshot_hash=canonical_payload_hash(provider),
    )


def test_exact_preparation_preserves_a_valid_256_char_agent_plan_ref() -> None:
    request = _request()
    long_plan_ref = "account-discovery-query-plan:" + "a" * 200
    assert 192 < len(long_plan_ref) <= 256

    query_plan = AccountDiscoveryQueryPlanV2.model_validate(
        {**request.query_plan.model_dump(mode="json"), "plan_ref": long_plan_ref}
    )
    query_plan_hash = canonical_live_research_agent_hash(query_plan)
    risk_review = QueryPlanRiskReviewV2.model_validate(
        {
            **request.risk_review.model_dump(mode="json"),
            "query_plan_ref": long_plan_ref,
            "query_plan_hash": query_plan_hash,
        }
    )
    receipt = prepare_live_research_exact_search_v1(
        request.model_copy(
            update={
                "query_plan": query_plan,
                "query_plan_stage": _stage(
                    LiveResearchTeamRoleV1.ACCOUNT_RESEARCHER,
                    work_item_ref=query_plan.lineage.work_item_ref,
                    artifact_ref=request.query_plan_stage.artifact_ref,
                    artifact_hash=query_plan_hash,
                ),
                "risk_review": risk_review,
                "risk_review_stage": _stage(
                    LiveResearchTeamRoleV1.RISK_REVIEWER,
                    work_item_ref=risk_review.lineage.work_item_ref,
                    artifact_ref=request.risk_review_stage.artifact_ref,
                    artifact_hash=canonical_live_research_agent_hash(risk_review),
                    decision="ALLOW",
                ),
            }
        )
    )

    assert receipt.status is ExactSearchPreparationStatusV1.PREPARED
    assert all(
        variant.search_run_plan.query_document.query_plan_ref == long_plan_ref
        and variant.study_plan.query_plan_ref == long_plan_ref
        for variant in receipt.variant_plans
    )


def test_prepares_lossless_multi_variant_exact_operation_without_side_effects() -> None:
    request = _request()

    receipt = prepare_live_research_exact_search_v1(request)

    assert receipt.status is ExactSearchPreparationStatusV1.PREPARED
    assert receipt.execution_disposition is ExactSearchExecutionDispositionV1.BLOCKED_CONTRACT_GAP
    assert receipt.execution_admitted is False
    assert receipt.preparation_frozen is True
    assert receipt.durable_preparation_recorded is False
    assert receipt.hypothesis_preparation is not None
    assert len(receipt.variant_plans) == 2
    assert tuple(item.variant_id for item in receipt.variant_plans) == tuple(
        item.variant_id for item in request.query_plan.variants
    )
    first_query = receipt.variant_plans[0].search_run_plan.query_document
    second_query = receipt.variant_plans[1].search_run_plan.query_document
    assert first_query.negative_terms == request.query_plan.variants[0].negative_terms
    assert second_query.source_types == request.query_plan.variants[1].source_types
    assert first_query.provider_binding_ref == request.provider_snapshot.provider_binding_ref
    assert second_query.source_id == request.provider_snapshot.source_id
    assert (
        first_query.response_receipt_key_sha256
        == request.provider_snapshot.response_receipt_key_sha256
    )
    assert first_query.regions == ("CN-JS",)
    assert second_query.regions == ("CN-ZJ",)
    assert first_query.max_cost_micros == 400_000
    assert second_query.max_cost_micros == 300_000
    assert receipt.variant_plans[0].search_run_plan.query_hash.startswith("sha256:")
    assert len({item.study_plan.study_plan_ref for item in receipt.variant_plans}) == 2
    assert len({item.search_run_plan.search_run_plan_ref for item in receipt.variant_plans}) == 2
    assert {item.reason_code for item in receipt.contract_gaps} >= {
        "HYPOTHESIS_V1_LACKS_AGENT_APPLICATION_LINEAGE",
        "STUDY_V1_LACKS_QUERY_PLAN_VARIANT_LINEAGE",
        "SEARCH_RUN_V1_CANNOT_PRESERVE_VARIANT_QUERY",
        "DASHSCOPE_ACCOUNT_DISCOVERY_NETWORK_RUNTIME_NOT_ADMITTED",
    }
    assert (
        receipt.hypothesis_write_count,
        receipt.study_write_count,
        receipt.search_run_write_count,
        receipt.provider_call_count,
        receipt.source_fetch_count,
        receipt.provider_send_count,
        receipt.customer_side_effect_count,
        receipt.external_write_count,
    ) == (0, 0, 0, 0, 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("authority_updates", "reason_code"),
    (
        (
            {"allowed_catalog_product_refs": ("catalog-product:different",)},
            "SELECTED_PRODUCT_OUTSIDE_MANDATE",
        ),
        (
            {"blocked_industries": ("Industrial machinery",)},
            "HYPOTHESIS_INDUSTRY_BLOCKED_BY_MANDATE",
        ),
    ),
)
def test_mandate_and_blocked_industry_drift_fail_closed(
    authority_updates: dict[str, object],
    reason_code: str,
) -> None:
    request = _request()
    authority = request.authority.model_copy(update=authority_updates)
    drifted = request.model_copy(
        update={
            "authority": authority,
            "authority_hash": canonical_payload_hash(authority),
        }
    )

    receipt = prepare_live_research_exact_search_v1(drifted)

    assert receipt.status is ExactSearchPreparationStatusV1.BLOCKED
    assert receipt.execution_disposition is ExactSearchExecutionDispositionV1.BLOCKED_INPUT
    assert reason_code in receipt.reason_codes
    assert receipt.hypothesis_preparation is None
    assert receipt.variant_plans == ()
    assert receipt.provider_call_count == 0
    assert receipt.customer_side_effect_count == 0


def test_provider_snapshot_hash_drift_fails_closed() -> None:
    request = _request()
    provider = request.provider_snapshot.model_copy(
        update={"provider_registry_hash": "sha256:" + "e" * 64}
    )
    drifted = request.model_copy(update={"provider_snapshot": provider})

    receipt = prepare_live_research_exact_search_v1(drifted)

    assert receipt.status is ExactSearchPreparationStatusV1.BLOCKED
    assert "SEARCH_PROVIDER_SNAPSHOT_HASH_DRIFT" in receipt.reason_codes
    assert receipt.variant_plans == ()
    assert receipt.provider_call_count == 0


def test_replay_is_stable_and_idempotency_key_reuse_with_new_scope_conflicts() -> None:
    request = _request()
    first = prepare_live_research_exact_search_v1(request)

    assert prepare_live_research_exact_search_v1(request) == first
    assert reconcile_live_research_exact_search_preparation_v1(first, request) is first

    authority = request.authority.model_copy(update={"total_research_budget_micros": 1_100_000})
    changed = request.model_copy(
        update={
            "authority": authority,
            "authority_hash": canonical_payload_hash(authority),
        }
    )
    with pytest.raises(
        LiveResearchExactSearchPreparationConflict,
        match="EXACT_SEARCH_PREPARATION_IDEMPOTENCY_CONFLICT",
    ):
        reconcile_live_research_exact_search_preparation_v1(first, changed)
