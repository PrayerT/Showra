from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from organizations.models import Membership, OrganizationRole
from portfolio.models import (
    CatalogPortfolioSyncState,
    OpportunityBacklogItem,
    ProductMarketHypothesis,
    ProductMarketHypothesisStatus,
    ProductPromotionAssessment,
    ProductPromotionGateOutcome,
    ProductPromotionGateResult,
    ProductPromotionStatus,
    ProductSnapshot,
    ScenarioExecutionProfile,
    SimulationScenario,
    SimulationScenarioStatus,
)
from team_runtime.models import (
    AgentArtifact,
    AgentArtifactStatus,
    AgentRole,
    EpistemicClassification,
    TeamWorkItem,
    TeamWorkItemStatus,
)
from teams.models import ExecutionMode

from .test_portfolio_persistence_models import (
    HASH_A,
    _assessment,
    _create_gate,
    _create_graph,
    _hypothesis,
)

pytestmark = pytest.mark.django_db


def _headers(organization, **extra):
    return {"HTTP_X_ORGANIZATION_ID": str(organization.id), **extra}


def _query(graph, **extra):
    return {
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": str(graph["scenario"].id),
        **extra,
    }


def _complete_business_graph(graph):
    now = timezone.now()
    work_item = TeamWorkItem.objects.create(
        organization=graph["organization"],
        team_run=graph["team_run"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario_id=graph["scenario"].id,
        assigned_role=AgentRole.PORTFOLIO_STRATEGIST,
        work_type="GENERATE_PRODUCT_MARKET_HYPOTHESIS",
        subject_type="PRODUCT_SNAPSHOT",
        subject_id=graph["product_snapshot"].id,
        required_artifact_schema={"schema": "ProductMarketHypothesisProposal.v1"},
        idempotency_key=f"portfolio-api-work-{graph['organization'].id}",
        status=TeamWorkItemStatus.SUCCEEDED,
        not_before=now,
        deadline_at=now + timedelta(minutes=10),
        agent_definition_version="portfolio-strategist-v1",
        prompt_version="portfolio-strategist-v1",
        model_snapshot="test-model-v1",
        toolset_version="portfolio-read-only-v1",
    )
    artifact = AgentArtifact.objects.create(
        organization=graph["organization"],
        team_run=graph["team_run"],
        work_item=work_item,
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario_id=graph["scenario"].id,
        producer_role=AgentRole.PORTFOLIO_STRATEGIST,
        artifact_type="ProductMarketHypothesisProposal",
        schema_version="v1",
        structured_payload={"private_prompt_material": "must-not-leak"},
        source_refs=[{"type": "PRODUCT_SNAPSHOT", "id": str(graph["product_snapshot"].id)}],
        evidence_refs=[{"evidence_id": "evidence-safe-ref"}],
        epistemic_classification=EpistemicClassification.HYPOTHESIS,
        model_snapshot="test-model-v1",
        prompt_version="portfolio-strategist-v1",
        toolset_version="portfolio-read-only-v1",
        policy_version="portfolio-policy-v1",
        status=AgentArtifactStatus.ACCEPTED,
        reason_codes=["DIRECT_PURCHASE_CHAIN"],
        content_hash="portfolio-api-artifact-hash",
    )
    gate = _create_gate(
        graph,
        outcome=ProductPromotionGateOutcome.PASS,
        reason_codes=[],
    )
    assessment = _assessment(
        graph,
        gate,
        status=ProductPromotionStatus.READY,
        reason_codes=[],
    )
    assessment.source_artifact_ids = [str(artifact.id)]
    assessment.save()
    hypothesis = _hypothesis(
        graph,
        assessment,
        status=ProductMarketHypothesisStatus.SELECTED,
    )
    hypothesis.source_artifact_ids = [str(artifact.id)]
    hypothesis.save()
    backlog_item = OpportunityBacklogItem.objects.create(
        organization=graph["organization"],
        execution_mode=ExecutionMode.DRY_RUN,
        correlation_id=graph["team_run"].correlation_id,
        simulation=True,
        scenario=graph["scenario"],
        team=graph["team"],
        hypothesis=hypothesis,
        priority=900,
        priority_reason_codes=["DIRECT_PURCHASE_CHAIN", "READY_PRODUCT"],
        blocked_reason_codes=[],
        last_team_run=graph["team_run"],
    )
    CatalogPortfolioSyncState.objects.filter(organization=graph["organization"]).update(
        portfolio_cursor=HASH_A,
        indexed_product_count=1,
        last_event_cursor=7,
        last_synced_at=now,
        last_reconciled_at=now,
    )
    graph.update(
        {
            "work_item": work_item,
            "artifact": artifact,
            "gate": gate,
            "assessment": assessment,
            "hypothesis": hypothesis,
            "backlog_item": backlog_item,
        }
    )
    return graph


@pytest.fixture
def portfolio_api_context():
    user = get_user_model().objects.create_user(
        username="portfolio-api@example.com",
        email="portfolio-api@example.com",
        password="test-password",
    )
    primary = _complete_business_graph(_create_graph("portfolio-api-primary"))
    foreign = _complete_business_graph(_create_graph("portfolio-api-foreign"))
    membership = Membership.objects.create(
        organization=primary["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    Membership.objects.create(
        organization=foreign["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return {
        "client": client,
        "user": user,
        "membership": membership,
        "primary": primary,
        "foreign": foreign,
    }


def test_dashboard_and_current_snapshot_are_compact_and_classified(portfolio_api_context):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    headers = _headers(graph["organization"])

    dashboard = client.get(
        reverse("growth-portfolio-dashboard"),
        _query(graph),
        **headers,
    )
    assert dashboard.status_code == 200, dashboard.json()
    payload = dashboard.json()
    assert payload["scope"] == {
        "execution_mode": "DRY_RUN",
        "simulation": True,
        "scenario_id": str(graph["scenario"].id),
    }
    assert payload["catalog_sync"]["indexed_product_count"] == 1
    assert payload["product_classification"] == {
        "product_count": 1,
        "evaluated_product_count": 1,
        "unevaluated_product_count": 0,
        "detail_loaded_product_count": 1,
        "by_category": [{"category": "烧结传动件", "count": 1}],
        "by_readiness": [{"status": "READY", "count": 1}],
    }
    assert payload["hypothesis_count"] == 1
    assert payload["opportunity_backlog_count"] == 1
    assert payload["selected_hypothesis"]["id"] == str(graph["hypothesis"].id)
    assert payload["selected_hypothesis_lineage"]["product_promotion_assessment"]["id"] == str(
        graph["assessment"].id
    )

    current = client.get(
        reverse("growth-current-portfolio-snapshot"),
        _query(graph),
        **headers,
    )
    assert current.status_code == 200, current.json()
    assert [item["id"] for item in current.json()["items"]] == [str(graph["item"].id)]
    assert [item["id"] for item in current.json()["assessments"]] == [str(graph["assessment"].id)]
    assert "product_index" not in current.json()


def test_portfolio_resource_reads_and_selection_lineage_are_traceable(
    portfolio_api_context,
):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    headers = _headers(graph["organization"])
    query = _query(graph)

    requests = {
        "scenarios": client.get(
            reverse("growth-simulation-scenarios"),
            {"execution_mode": "DRY_RUN"},
            **headers,
        ),
        "scenario": client.get(
            reverse(
                "growth-simulation-scenario-detail",
                kwargs={"scenario_id": graph["scenario"].id},
            ),
            {"execution_mode": "DRY_RUN"},
            **headers,
        ),
        "snapshots": client.get(reverse("growth-portfolio-snapshots"), query, **headers),
        "snapshot": client.get(
            reverse(
                "growth-portfolio-snapshot-detail",
                kwargs={"portfolio_snapshot_id": graph["portfolio_snapshot"].id},
            ),
            query,
            **headers,
        ),
        "product": client.get(
            reverse(
                "growth-product-snapshot-detail",
                kwargs={"product_snapshot_id": graph["product_snapshot"].id},
            ),
            query,
            **headers,
        ),
        "assessments": client.get(
            reverse("growth-product-promotion-assessments"),
            query,
            **headers,
        ),
        "assessment": client.get(
            reverse(
                "growth-product-promotion-assessment-detail",
                kwargs={"assessment_id": graph["assessment"].id},
            ),
            query,
            **headers,
        ),
        "hypotheses": client.get(
            reverse("growth-product-market-hypotheses"),
            query,
            **headers,
        ),
        "hypothesis": client.get(
            reverse(
                "growth-product-market-hypothesis-detail",
                kwargs={"hypothesis_id": graph["hypothesis"].id},
            ),
            query,
            **headers,
        ),
        "evidence": client.get(
            reverse(
                "growth-product-market-hypothesis-evidence",
                kwargs={"hypothesis_id": graph["hypothesis"].id},
            ),
            query,
            **headers,
        ),
        "backlog": client.get(reverse("growth-opportunity-backlog"), query, **headers),
        "lineage": client.get(
            reverse("growth-selected-hypothesis-lineage"),
            query,
            **headers,
        ),
    }
    assert all(response.status_code == 200 for response in requests.values()), {
        name: (response.status_code, response.content) for name, response in requests.items()
    }
    assert requests["scenario"].json()["manifest_item_count"] == 1
    assert requests["product"].json()["approved_claim_count"] == 1
    assert requests["assessment"].json()["gate_results"][0]["outcome"] == "PASS"
    for name in ("scenarios", "snapshots", "assessments", "hypotheses", "backlog"):
        page = requests[name].json()
        assert set(page) == {
            "count",
            "limit",
            "returned_count",
            "next_cursor",
            "results",
        }
        assert page["count"] == 1
        assert page["returned_count"] == 1
        assert page["next_cursor"] is None
    assert requests["backlog"].json()["results"][0]["hypothesis_id"] == str(graph["hypothesis"].id)

    lineage = requests["lineage"].json()
    assert lineage["hypothesis"]["id"] == str(graph["hypothesis"].id)
    assert lineage["product_snapshot"]["id"] == str(graph["product_snapshot"].id)
    assert lineage["product_promotion_assessment"]["id"] == str(graph["assessment"].id)
    assert lineage["portfolio_snapshot"]["id"] == str(graph["portfolio_snapshot"].id)
    assert lineage["team_run"]["id"] == str(graph["team_run"].id)
    assert [item["id"] for item in lineage["source_work_items"]] == [str(graph["work_item"].id)]
    assert [item["id"] for item in lineage["source_artifacts"]] == [str(graph["artifact"].id)]


def test_read_responses_never_expose_raw_catalog_or_agent_payloads(portfolio_api_context):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    headers = _headers(graph["organization"])
    query = _query(graph)

    ProductSnapshot.objects.filter(pk=graph["product_snapshot"].id).update(
        catalog_source_document={
            "raw_catalog_secret": "catalog-raw-must-not-leak",
            "image_url": "https://private.invalid/source.jpg",
            "provider_api_key": "must-not-leak",
        }
    )
    SimulationScenario.objects.filter(pk=graph["scenario"].id).update(
        provider_fixture_versions={
            "catalog": "v1",
            "channel_api_key": "fixture-secret-must-not-leak",
        }
    )
    AgentArtifact.objects.filter(pk=graph["artifact"].id).update(
        source_refs=[
            {
                "type": "PRODUCT_SNAPSHOT",
                "id": str(graph["product_snapshot"].id),
                "api_key": "artifact-ref-secret-must-not-leak",
                "raw_document": {"image": "image-payload-must-not-leak"},
            }
        ]
    )
    ProductMarketHypothesis.objects.filter(pk=graph["hypothesis"].id).update(
        supporting_evidence=[
            {
                "source_ref": "evidence://safe-ref",
                "content_hash": HASH_A,
                "raw_document": "hypothesis-raw-must-not-leak",
            }
        ]
    )
    product = client.get(
        reverse(
            "growth-product-snapshot-detail",
            kwargs={"product_snapshot_id": graph["product_snapshot"].id},
        ),
        query,
        **headers,
    )
    lineage = client.get(
        reverse("growth-selected-hypothesis-lineage"),
        query,
        **headers,
    )
    scenario = client.get(
        reverse(
            "growth-simulation-scenario-detail",
            kwargs={"scenario_id": graph["scenario"].id},
        ),
        {"execution_mode": "DRY_RUN"},
        **headers,
    )
    serialized = product.content + lineage.content + scenario.content
    assert product.status_code == 200
    assert lineage.status_code == 200
    assert scenario.status_code == 200
    assert b"catalog_source_document" not in serialized
    assert b"catalog-raw-must-not-leak" not in serialized
    assert b"private.invalid" not in serialized
    assert b"provider_api_key" not in serialized
    assert b"private_prompt_material" not in serialized
    assert b"fixture-secret-must-not-leak" not in serialized
    assert b"channel_api_key" not in serialized
    assert b"artifact-ref-secret-must-not-leak" not in serialized
    assert b"image-payload-must-not-leak" not in serialized
    assert b"hypothesis-raw-must-not-leak" not in serialized


def test_all_detail_reads_are_cross_tenant_404(portfolio_api_context):
    client = portfolio_api_context["client"]
    primary = portfolio_api_context["primary"]
    foreign = portfolio_api_context["foreign"]
    headers = _headers(primary["organization"])
    query = _query(primary)
    requests = [
        (
            "growth-simulation-scenario-detail",
            {"scenario_id": foreign["scenario"].id},
            {"execution_mode": "DRY_RUN"},
        ),
        (
            "growth-portfolio-snapshot-detail",
            {"portfolio_snapshot_id": foreign["portfolio_snapshot"].id},
            query,
        ),
        (
            "growth-product-snapshot-detail",
            {"product_snapshot_id": foreign["product_snapshot"].id},
            query,
        ),
        (
            "growth-product-promotion-assessment-detail",
            {"assessment_id": foreign["assessment"].id},
            query,
        ),
        (
            "growth-product-market-hypothesis-detail",
            {"hypothesis_id": foreign["hypothesis"].id},
            query,
        ),
        (
            "growth-product-market-hypothesis-evidence",
            {"hypothesis_id": foreign["hypothesis"].id},
            query,
        ),
    ]
    for route_name, kwargs, params in requests:
        response = client.get(reverse(route_name, kwargs=kwargs), params, **headers)
        assert response.status_code == 404, (route_name, response.content)
        assert response.json()["code"] == "not_found"


def test_mode_scenario_and_role_filters_fail_closed_with_unified_errors(
    portfolio_api_context,
):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    headers = _headers(graph["organization"])

    invalid_requests = [
        client.get(reverse("growth-portfolio-dashboard"), {}, **headers),
        client.get(
            reverse("growth-portfolio-dashboard"),
            {"execution_mode": "DRY_RUN"},
            **headers,
        ),
        client.get(
            reverse("growth-portfolio-dashboard"),
            {
                "execution_mode": "LIVE",
                "scenario_id": str(graph["scenario"].id),
            },
            **headers,
        ),
        client.get(
            reverse("growth-portfolio-dashboard"),
            {
                **_query(graph),
                "organization_id": str(portfolio_api_context["foreign"]["organization"].id),
            },
            **headers,
        ),
    ]
    assert all(response.status_code == 400 for response in invalid_requests)
    for response in invalid_requests:
        assert set(response.json()) == {"code", "message", "details", "request_id"}
        assert response.json()["code"] == "validation_error"

    wrong_scenario = client.get(
        reverse("growth-portfolio-snapshots"),
        {
            "execution_mode": "DRY_RUN",
            "scenario_id": str(portfolio_api_context["foreign"]["scenario"].id),
        },
        **headers,
    )
    assert wrong_scenario.status_code == 200
    assert wrong_scenario.json() == {
        "count": 0,
        "limit": 100,
        "returned_count": 0,
        "next_cursor": None,
        "results": [],
    }

    portfolio_api_context["membership"].role = OrganizationRole.VIEWER
    portfolio_api_context["membership"].save(update_fields=["role", "updated_at"])
    forbidden = client.get(
        reverse("growth-portfolio-dashboard"),
        _query(graph),
        **headers,
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "permission_denied"


def test_portfolio_endpoints_are_read_only(portfolio_api_context):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    response = client.post(
        reverse("growth-portfolio-dashboard"),
        _query(graph),
        format="json",
        **_headers(graph["organization"]),
    )
    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"


def test_org_admin_can_read_but_unauthenticated_call_is_rejected(portfolio_api_context):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    portfolio_api_context["membership"].role = OrganizationRole.ORG_ADMIN
    portfolio_api_context["membership"].save(update_fields=["role", "updated_at"])

    allowed = client.get(
        reverse("growth-portfolio-dashboard"),
        _query(graph),
        **_headers(graph["organization"]),
    )
    assert allowed.status_code == 200

    anonymous = APIClient().get(
        reverse("growth-portfolio-dashboard"),
        _query(graph),
        **_headers(graph["organization"]),
    )
    assert anonymous.status_code == 401
    assert anonymous.json()["code"] == "not_authenticated"


def test_list_cursor_exposes_all_rows_and_is_bound_to_org_and_filters(portfolio_api_context):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    now = timezone.now()
    for index in range(4):
        SimulationScenario.objects.create(
            organization=graph["organization"],
            name=f"pagination-scenario-{index}",
            version=1,
            execution_mode=ExecutionMode.DRY_RUN,
            execution_profile=ScenarioExecutionProfile.OFFLINE_REPLAY,
            seed=index,
            portfolio_manifest_ref=f"scenario://pagination/{index}",
            portfolio_manifest_hash=HASH_A,
            expected_product_count=1,
            provider_fixture_versions={"catalog": "v1"},
            clock_origin=now,
            expected_branch_codes=["PORTFOLIO_SCAN_COMPLETED"],
            expected_decisions=["SELECT_ONE_ELIGIBLE_HYPOTHESIS"],
            content_hash=HASH_A,
            status=SimulationScenarioStatus.DRAFT,
        )

    route = reverse("growth-simulation-scenarios")
    headers = _headers(graph["organization"])
    params = {"execution_mode": ExecutionMode.DRY_RUN, "limit": 2}
    first = client.get(route, params, **headers)
    assert first.status_code == 200, first.json()
    first_page = first.json()
    assert first_page["count"] == 5
    assert first_page["limit"] == 2
    assert first_page["returned_count"] == 2
    assert first_page["next_cursor"]

    collected_ids = [item["id"] for item in first_page["results"]]
    cursor = first_page["next_cursor"]
    while cursor:
        response = client.get(
            route,
            {"execution_mode": ExecutionMode.DRY_RUN, "cursor": cursor},
            **headers,
        )
        assert response.status_code == 200, response.json()
        page = response.json()
        assert page["count"] == 5
        assert page["limit"] == 2
        collected_ids.extend(item["id"] for item in page["results"])
        cursor = page["next_cursor"]
    assert len(collected_ids) == 5
    assert len(set(collected_ids)) == 5

    changed_filter = client.get(
        route,
        {
            "execution_mode": ExecutionMode.DRY_RUN,
            "status": SimulationScenarioStatus.DRAFT,
            "cursor": first_page["next_cursor"],
        },
        **headers,
    )
    assert changed_filter.status_code == 400
    assert changed_filter.json()["code"] == "validation_error"

    foreign = portfolio_api_context["foreign"]
    cross_tenant = client.get(
        route,
        {
            "execution_mode": ExecutionMode.DRY_RUN,
            "cursor": first_page["next_cursor"],
        },
        **_headers(foreign["organization"]),
    )
    assert cross_tenant.status_code == 400
    assert cross_tenant.json()["code"] == "validation_error"


@pytest.mark.parametrize(
    ("artifact_refs", "reason_code"),
    [
        (["not-a-uuid"], "INVALID_SOURCE_ARTIFACT_REFERENCE"),
        ([str(uuid4())], "SOURCE_ARTIFACT_REFERENCE_UNRESOLVED"),
        (None, "SOURCE_ARTIFACT_REFERENCE_UNRESOLVED"),
    ],
)
def test_selected_lineage_fails_closed_for_invalid_missing_or_cross_scope_artifacts(
    portfolio_api_context,
    artifact_refs,
    reason_code,
):
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    if artifact_refs is None:
        artifact_refs = [str(portfolio_api_context["foreign"]["artifact"].id)]
    ProductMarketHypothesis.objects.filter(pk=graph["hypothesis"].id).update(
        source_artifact_ids=artifact_refs
    )

    for route_name in ("growth-selected-hypothesis-lineage", "growth-portfolio-dashboard"):
        response = client.get(
            reverse(route_name),
            _query(graph),
            **_headers(graph["organization"]),
        )
        assert response.status_code == 409, response.json()
        assert response.json()["code"] == "portfolio_lineage_integrity_error"
        assert reason_code in response.json()["message"]


def test_selected_lineage_accepts_live_catalog_source_without_agent_artifacts(
    portfolio_api_context,
):
    """LIVE 链全空 artifact 引用是真实 Catalog 来源形态，不应视为 lineage 缺失。

    见 live_operational_services/live_hypothesis_services：LIVE 物化的
    hypothesis/assessment/gates 不产生 AgentArtifact（来源是
    assessment.evidence_refs 引用的真实 Catalog 快照）。看板必须能
    展示此类链；引用非空但非法/未解析的 fail-closed 由
    ``test_selected_lineage_fails_closed_for_invalid_missing_or_cross_scope_artifacts``
    保持。
    """
    client = portfolio_api_context["client"]
    graph = portfolio_api_context["primary"]
    ProductMarketHypothesis.objects.filter(pk=graph["hypothesis"].id).update(source_artifact_ids=[])
    assessment = ProductPromotionAssessment.objects.get(pk=graph["assessment"].id)
    ProductPromotionAssessment.objects.filter(pk=assessment.id).update(source_artifact_ids=[])
    ProductPromotionGateResult.objects.filter(
        portfolio_snapshot_id=assessment.portfolio_snapshot_id
    ).update(source_artifact_ids=[])

    for route_name in ("growth-selected-hypothesis-lineage", "growth-portfolio-dashboard"):
        response = client.get(
            reverse(route_name),
            _query(graph),
            **_headers(graph["organization"]),
        )
        assert response.status_code == 200, response.json()
        payload = response.json()
        lineage_payload = (
            payload
            if route_name == "growth-selected-hypothesis-lineage"
            else payload["selected_hypothesis_lineage"]
        )
        assert lineage_payload["source_work_items"] == []
        assert lineage_payload["source_artifacts"] == []
        assert "evidence_refs" in lineage_payload["product_promotion_assessment"]
