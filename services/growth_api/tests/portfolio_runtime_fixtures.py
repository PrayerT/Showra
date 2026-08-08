from growth_runtime.portfolio_contracts import (
    PortfolioCandidateRefV1,
    PortfolioRunInputV1,
    PortfolioWorkItemRefsV1,
)


def portfolio_run_input(
    *,
    team_run_id: str = "portfolio-team-run-alpha-1",
    policy_bundle_ref: str = "policy-bundle-offline-v1",
) -> PortfolioRunInputV1:
    return PortfolioRunInputV1(
        organization_id="org-alpha",
        team_id="team-alpha",
        runtime_binding_id="binding-alpha-offline-1",
        team_run_id=team_run_id,
        activation_epoch=1,
        binding_generation=1,
        scenario_id="scenario-sintera-50-v1",
        scenario_version=1,
        scenario_content_hash="a" * 64,
        mandate_ref="mandate-alpha-dry-run-v1",
        mandate_version=1,
        mandate_content_hash="b" * 64,
        portfolio_snapshot_ref="portfolio-snapshot-sintera-v1",
        portfolio_snapshot_hash="c" * 64,
        assessment_set_ref="assessment-set-sintera-50-v1",
        assessment_set_hash="d" * 64,
        eligible_candidate_set_ref="candidate-set-sintera-ready-v1",
        eligible_candidate_set_hash="e" * 64,
        eligible_candidates=(
            PortfolioCandidateRefV1(
                catalog_product_ref="catalog-product:pm-gear-001",
                product_snapshot_ref="product-snapshot:pm-gear-001:v7",
                product_snapshot_hash="f" * 64,
                promotion_assessment_ref="promotion-assessment:pm-gear-001:v1",
                promotion_assessment_hash="1" * 64,
            ),
        ),
        market_brief_ref="market-brief-jiangsu-pm-v1",
        market_brief_hash="2" * 64,
        evidence_bundle_ref="evidence-bundle-pm-direct-chain-v1",
        evidence_bundle_hash="3" * 64,
        policy_bundle_ref=policy_bundle_ref,
        policy_bundle_hash="4" * 64,
        work_items=PortfolioWorkItemRefsV1(
            portfolio_strategist="work-item-portfolio-strategist-v1",
            market_researcher="work-item-market-researcher-v1",
            risk_reviewer="work-item-risk-reviewer-v1",
            growth_lead="work-item-growth-lead-v1",
        ),
    )
