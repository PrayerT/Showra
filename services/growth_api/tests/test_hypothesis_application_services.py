from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from growth_runtime.portfolio_contracts import (
    GrowthLeadOutputV1,
    MarketProposalReviewV1,
    MarketResearchOutputV1,
    PortfolioProposalRefV1,
    PortfolioStrategistOutputV1,
    ProposalRiskReviewV1,
    RiskReviewOutputV1,
    canonical_payload_hash,
)
from portfolio.hypothesis_services import (
    apply_product_market_hypothesis_artifacts,
    direct_account_type_allowlist_for_product,
)
from portfolio.models import (
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionStatus,
    SimulationScenarioStatus,
)
from portfolio.scan_services import (
    assess_frozen_portfolio,
    create_portfolio_snapshot_from_frozen_bundle,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    ArtifactApplication,
    EpistemicClassification,
    TeamRunStatus,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from tests.test_portfolio_scan_services import _create_runtime_graph

pytestmark = pytest.mark.django_db


def test_direct_buyer_resolver_uses_structured_catalog_fact() -> None:
    allowlist = direct_account_type_allowlist_for_product(
        SimpleNamespace(
            product_name="齿轮泵与转子样件 P-01",
            model_number="PM-BATCH-P-01",
            category="sintered-pump-rotors",
            applications=[{"key": "target_account_type", "value": "液压设备 OEM"}],
            facts=[],
        )
    )

    assert "液压设备 OEM" in allowlist
    assert "电动工具 OEM" not in allowlist


@pytest.mark.parametrize(
    ("key", "value", "expected_account_type"),
    [
        (
            "buyer_type",
            ["电动工具 OEM"],
            "电动工具 OEM",
        ),
        (
            "direct_account_type",
            "粉末冶金零部件厂",
            "粉末冶金零部件厂",
        ),
    ],
)
def test_direct_buyer_resolver_accepts_supported_structured_keys(
    key: str,
    value,
    expected_account_type: str,
) -> None:
    allowlist = direct_account_type_allowlist_for_product(
        SimpleNamespace(
            product_name="任意跨行业产品",
            model_number="GENERIC-001",
            category="generic",
            applications=[{"key": key, "value": value}],
            facts=[],
        )
    )

    assert expected_account_type in allowlist


def _create_artifact(
    graph: dict[str, object],
    *,
    role: str,
    artifact_type: str,
    output,
    ordinal: int,
    source_artifacts: tuple[AgentArtifact, ...] = (),
) -> AgentArtifact:
    team_run = graph["team_run"]
    portfolio_snapshot = graph["portfolio_snapshot"]
    now = timezone.now()
    work_item = TeamWorkItem.objects.create(
        organization=graph["organization"],
        execution_mode=team_run.execution_mode,
        correlation_id=team_run.correlation_id,
        simulation=True,
        scenario_id=graph["scenario"].id,
        team_run=team_run,
        assigned_role=role,
        work_type=f"PORTFOLIO_{artifact_type}",
        subject_type="PORTFOLIO_SNAPSHOT",
        subject_id=portfolio_snapshot.id,
        idempotency_key=f"hypothesis-application:{team_run.id}:{ordinal}",
        status=TeamWorkItemStatus.SUCCEEDED,
        attempt_count=1,
        max_attempts=1,
        not_before=now,
        deadline_at=now + timedelta(minutes=2),
        agent_definition_version="portfolio-roster-v1",
        prompt_version="portfolio-prompts-v1",
        model_snapshot="offline-function-model-v1",
        toolset_version="no-tools-v1",
    )
    payload = output.model_dump(mode="json")
    artifact = AgentArtifact.objects.create(
        organization=graph["organization"],
        execution_mode=team_run.execution_mode,
        correlation_id=team_run.correlation_id,
        simulation=True,
        scenario_id=graph["scenario"].id,
        team_run=team_run,
        work_item=work_item,
        producer_role=role,
        artifact_type=artifact_type,
        schema_version=payload["schema_version"],
        structured_payload=payload,
        source_refs=[
            {"type": "AGENT_ARTIFACT", "id": str(source.id)} for source in source_artifacts
        ],
        evidence_refs=[],
        epistemic_classification=(
            EpistemicClassification.HYPOTHESIS
            if role in {AgentRole.PORTFOLIO_STRATEGIST, AgentRole.GROWTH_LEAD}
            else EpistemicClassification.SUPPORTED_INFERENCE
        ),
        model_snapshot="offline-function-model-v1",
        prompt_version="portfolio-prompts-v1",
        toolset_version="no-tools-v1",
        policy_version="product-market-gates-v1",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=list(output.reason_codes),
        content_hash=canonical_payload_hash(output),
    )
    return artifact


def _application_graph(slug: str) -> dict[str, object]:
    graph = _create_runtime_graph(slug)
    snapshot = create_portfolio_snapshot_from_frozen_bundle(
        team_run=graph["team_run"],
        catalog_link=graph["catalog_link"],
        manifest_payload=graph["manifest"],
        catalog_bundle_payload=graph["catalog"],
    )
    assess_frozen_portfolio(
        team_run=graph["team_run"],
        portfolio_snapshot=snapshot,
        manifest_payload=graph["manifest"],
        override_bundle_payload=graph["overrides"],
        catalog_bundle_payload=graph["catalog"],
    )
    scenario = graph["scenario"]
    scenario.status = SimulationScenarioStatus.ACTIVE
    scenario.save(update_fields=["status", "updated_at"])
    team_run = graph["team_run"]
    team_run.refresh_from_db()
    team_run.status = TeamRunStatus.RUNNING
    team_run.started_at = timezone.now()
    team_run.save(update_fields=["status", "started_at", "updated_at"])
    team = team_run.team
    team.active_runtime_binding = team_run.runtime_binding
    team.save(update_fields=["active_runtime_binding", "updated_at"])
    graph.update(
        {
            "scenario": scenario,
            "team_run": team_run,
            "team": team,
            "portfolio_snapshot": snapshot,
        }
    )
    ready = list(
        ProductPromotionAssessment.objects.select_related("product_snapshot")
        .filter(team_run=team_run, status=ProductPromotionStatus.READY)
        .order_by("product_snapshot__model_number")
    )
    assert len(ready) == 6
    proposals = tuple(
        PortfolioProposalRefV1(
            proposal_key=f"proposal:{item.product_snapshot.model_number}",
            catalog_product_ref=f"catalog-product:{item.catalog_product_id}",
            product_snapshot_ref=f"growth-product-snapshot:{item.product_snapshot_id}",
            promotion_assessment_ref=f"product-promotion-assessment:{item.id}",
            market_definition_ref=f"market-definition:{item.product_snapshot.model_number}:v1",
            market_definition_hash="6" * 64,
            supporting_evidence_refs=(f"product-promotion-assessment:{item.id}",),
            reason_codes=("READY_PRODUCT_CANDIDATE",),
        )
        for item in ready
    )
    proposal_set_ref = "proposal-set:sintera-ready:v1"
    recommended_key = "proposal:PM-BATCH-G-02"
    strategist = _create_artifact(
        graph,
        role=AgentRole.PORTFOLIO_STRATEGIST,
        artifact_type="HYPOTHESIS_PROPOSAL",
        ordinal=1,
        output=PortfolioStrategistOutputV1(
            proposal_set_ref=proposal_set_ref,
            artifact_payload_ref="hypothesis-proposal-set:sintera-ready:v1",
            artifact_payload_hash="5" * 64,
            proposals=proposals,
            reason_codes=("READY_PRODUCT_SET_RECEIVED",),
        ),
    )
    market = _create_artifact(
        graph,
        role=AgentRole.MARKET_RESEARCHER,
        artifact_type="MARKET_RESEARCH",
        ordinal=2,
        source_artifacts=(strategist,),
        output=MarketResearchOutputV1(
            proposal_set_ref=proposal_set_ref,
            artifact_payload_ref="market-research-payload:proposal-set:v1",
            artifact_payload_hash="b" * 64,
            direct_customer_gate="PASS",
            proposal_reviews=tuple(
                MarketProposalReviewV1(
                    proposal_key=item.proposal_key,
                    direct_customer_gate="PASS",
                    evidence_refs=(item.market_definition_ref,),
                    reason_codes=("DIRECT_COMPONENT_PROCUREMENT_CHAIN",),
                )
                for item in proposals
            ),
            reason_codes=("DIRECT_COMPONENT_PROCUREMENT_CHAIN",),
        ),
    )
    risk = _create_artifact(
        graph,
        role=AgentRole.RISK_REVIEWER,
        artifact_type="RISK_REVIEW",
        ordinal=3,
        source_artifacts=(strategist, market),
        output=RiskReviewOutputV1(
            proposal_set_ref=proposal_set_ref,
            artifact_payload_ref="risk-review-payload:allow:v1",
            artifact_payload_hash="7" * 64,
            decision="ALLOW",
            proposal_reviews=tuple(
                ProposalRiskReviewV1(
                    proposal_key=item.proposal_key,
                    decision="ALLOW",
                    reason_codes=("OFFLINE_REPLAY_ONLY",),
                )
                for item in proposals
            ),
            reason_codes=("OFFLINE_REPLAY_ONLY",),
        ),
    )
    lead = _create_artifact(
        graph,
        role=AgentRole.GROWTH_LEAD,
        artifact_type="NEXT_ACTION_PROPOSAL",
        ordinal=4,
        source_artifacts=(strategist, market, risk),
        output=GrowthLeadOutputV1(
            artifact_payload_ref="next-action-payload:select:v1",
            artifact_payload_hash="a" * 64,
            decision="SELECT",
            selected_proposal_key=recommended_key,
            reason_codes=("APPLICATION_SERVICE_REQUIRED",),
        ),
    )
    graph["artifacts"] = (strategist, market, risk, lead)
    return graph


def _apply(graph: dict[str, object]):
    strategist, market, risk, lead = graph["artifacts"]
    return apply_product_market_hypothesis_artifacts(
        organization_id=graph["organization"].id,
        team_run_id=graph["team_run"].id,
        portfolio_strategist_artifact_id=strategist.id,
        market_research_artifact_id=market.id,
        risk_review_artifact_id=risk.id,
        growth_lead_artifact_id=lead.id,
    )


def test_four_role_artifacts_create_six_hypotheses_and_one_backlog_idempotently() -> None:
    graph = _application_graph("hypothesis-application")
    first = _apply(graph)

    hypotheses = list(
        ProductMarketHypothesis.objects.select_related("product_snapshot").order_by(
            "product_snapshot__model_number"
        )
    )
    selected = next(
        item for item in hypotheses if item.status == ProductMarketHypothesisStatus.SELECTED
    )
    artifact_ids = [str(item.id) for item in graph["artifacts"]]
    assert len(hypotheses) == 6
    assert selected.product_snapshot.model_number == "PM-BATCH-G-01"
    assert first.agent_recommendation == "proposal:PM-BATCH-G-02"
    assert first.selected_hypothesis_id == selected.id
    assert first.created_hypothesis_count == 6
    assert first.created_artifact_application_count == 24
    assert first.created_backlog_item is True
    assert all(item.source_artifact_ids == artifact_ids for item in hypotheses)
    assert ArtifactApplication.objects.count() == 24
    assert OpportunityBacklogItem.objects.get().last_team_run_id == graph["team_run"].id

    replay = _apply(graph)

    assert replay.hypothesis_ids == first.hypothesis_ids
    assert replay.selected_hypothesis_id == first.selected_hypothesis_id
    assert replay.opportunity_backlog_item_id == first.opportunity_backlog_item_id
    assert replay.created_hypothesis_count == 0
    assert replay.created_artifact_application_count == 0
    assert replay.created_backlog_item is False
    assert ProductMarketHypothesis.objects.count() == 6
    assert OpportunityBacklogItem.objects.count() == 1


def test_hypothesis_content_and_four_role_lineage_are_immutable() -> None:
    graph = _application_graph("hypothesis-immutable")
    result = _apply(graph)
    hypothesis = ProductMarketHypothesis.objects.get(id=result.selected_hypothesis_id)

    hypothesis.value_proposition = "被篡改的价值主张"
    with pytest.raises(ValidationError, match="immutable"):
        hypothesis.save()


def test_nonaccepted_artifact_rolls_back_without_domain_application() -> None:
    graph = _application_graph("hypothesis-rejected-artifact")
    strategist = graph["artifacts"][0]
    strategist.status = AgentArtifactStatus.REJECTED
    strategist.save(update_fields=["status", "updated_at"])

    with pytest.raises(ValueError, match="ARTIFACT_NOT_ACCEPTED"):
        _apply(graph)

    assert ProductMarketHypothesis.objects.count() == 0
    assert OpportunityBacklogItem.objects.count() == 0
    assert ArtifactApplication.objects.count() == 0


def test_aggregate_market_pass_does_not_override_one_proposal_failure() -> None:
    graph = _application_graph("hypothesis-per-proposal-gate")
    market = graph["artifacts"][1]
    payload = market.structured_payload
    for review in payload["proposal_reviews"]:
        if review["proposal_key"] == "proposal:PM-BATCH-G-01":
            review["direct_customer_gate"] = "FAIL"
            review["reason_codes"] = ["DIRECT_CUSTOMER_CHAIN_REJECTED"]
    output = MarketResearchOutputV1.model_validate(payload)
    assert output.direct_customer_gate.value == "PASS"
    market.structured_payload = output.model_dump(mode="json")
    market.content_hash = canonical_payload_hash(output)
    market.save(update_fields=["structured_payload", "content_hash", "updated_at"])

    result = _apply(graph)
    selected = ProductMarketHypothesis.objects.select_related("product_snapshot").get(
        id=result.selected_hypothesis_id
    )
    rejected = ProductMarketHypothesis.objects.select_related("product_snapshot").get(
        product_snapshot__model_number="PM-BATCH-G-01"
    )

    assert selected.product_snapshot.model_number == "PM-BATCH-G-02"
    assert rejected.status == ProductMarketHypothesisStatus.REJECTED
    assert any(
        gate["gate_code"] == "DIRECT_PROCUREMENT_CHAIN" and gate["outcome"] == "FAIL"
        for gate in rejected.product_market_gates
    )
