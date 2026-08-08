from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from experiments.models import AutopilotCampaign, MarketExperiment
from journeys.models import Handoff, JourneyStatus, ProspectJourney
from journeys.services import create_prospect_journey_from_decision
from organizations.models import Membership, OrganizationRole
from portfolio.contracts import canonical_sha256
from providers.simulation import (
    DEFAULT_SIMULATION_SCENARIO_ID,
    SIMULATION_CHANNEL_PROVIDER_ID,
    SIMULATION_EVENT_PROVIDER_ID,
    SIMULATION_PAGE_PROVIDER_ID,
    SIMULATION_PROVIDER_VERSION,
)
from team_runtime.models import RuntimeObservedState
from teams.models import ExecutionMode, TeamStatus

from .test_experiment_services import _create
from .test_journey_services import _account_and_decision
from .test_portfolio_persistence_models import _create_graph
from .test_portfolio_read_api import _complete_business_graph

pytestmark = pytest.mark.django_db


def _headers(organization, **extra):
    return {"HTTP_X_ORGANIZATION_ID": str(organization.id), **extra}


def _query(context, **extra):
    return {
        "execution_mode": ExecutionMode.DRY_RUN,
        "scenario_id": str(context["graph"]["scenario"].id),
        **extra,
    }


def _command_url(route_name: str, context, **kwargs) -> str:
    return f"{reverse(route_name, kwargs=kwargs)}?{urlencode(_query(context))}"


def _read_graph(slug: str):
    graph = _create_graph(slug)
    scenario = graph["scenario"]
    fixture_versions = {
        "catalog": "v1",
        "clock": "simulation-clock-contract.v1",
        "channel": f"{SIMULATION_CHANNEL_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
        "event": f"{SIMULATION_EVENT_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
        "page": f"{SIMULATION_PAGE_PROVIDER_ID}@{SIMULATION_PROVIDER_VERSION}",
        "provider_scenario_ref": DEFAULT_SIMULATION_SCENARIO_ID,
    }
    timeline_ref = f"fixture://tests/{slug}/event-timeline-v1"
    scenario_hash = canonical_sha256(
        {
            "prior_content_hash": scenario.content_hash,
            "provider_fixture_versions": fixture_versions,
            "event_timeline_ref": timeline_ref,
        }
    )
    type(scenario).objects.filter(id=scenario.id).update(
        provider_fixture_versions=fixture_versions,
        event_timeline_ref=timeline_ref,
        content_hash=scenario_hash,
    )
    scenario.refresh_from_db()
    graph = _complete_business_graph(graph)
    binding = graph["team_run"].runtime_binding
    binding.observed_state = RuntimeObservedState.RUNNING
    binding.save(update_fields=["observed_state", "updated_at"])
    team = graph["team"]
    team.status = TeamStatus.ACTIVE
    team.active_runtime_binding = binding
    team.save(update_fields=["status", "active_runtime_binding", "updated_at"])
    mandate = graph["team_run"].mandate
    mandate.allow_auto_create_experiment = True
    mandate.daily_delivery_limit = 10
    mandate.total_budget = Decimal("500.00")
    mandate.experiment_budget_cap = Decimal("100.00")
    mandate.program_budget_cap = Decimal("300.00")
    mandate.effective_from = graph["scenario"].clock_origin
    mandate.save(
        update_fields=[
            "allow_auto_create_experiment",
            "daily_delivery_limit",
            "total_budget",
            "experiment_budget_cap",
            "program_budget_cap",
            "effective_from",
            "updated_at",
        ]
    )
    graph["evaluation_due_at"] = graph["scenario"].clock_origin + timedelta(days=7)
    hypothesis = graph["hypothesis"]
    creation = _create(graph, binding, mandate, hypothesis)
    campaign_id = creation.campaign_id
    eligible_account, eligible_decision, eligible_evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key=f"{slug}-eligible",
    )
    eligible_result = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=eligible_account,
        decision=eligible_decision,
        evidence=eligible_evidence,
        request_id=f"{slug}-eligible",
    )
    review_account, review_decision, review_evidence = _account_and_decision(
        hypothesis=hypothesis,
        account_key=f"{slug}-review",
        review=True,
    )
    review_result = create_prospect_journey_from_decision(
        organization_id=graph["organization"].id,
        campaign_id=campaign_id,
        account=review_account,
        decision=review_decision,
        evidence=review_evidence,
        request_id=f"{slug}-review",
    )
    campaign = AutopilotCampaign.objects.select_related("experiment").get(id=campaign_id)
    return {
        "graph": graph,
        "hypothesis": hypothesis,
        "experiment": campaign.experiment,
        "campaign": campaign,
        "eligible_journey": ProspectJourney.objects.get(id=eligible_result.journey_id),
        "review_journey": ProspectJourney.objects.get(id=review_result.journey_id),
        "handoff": Handoff.objects.get(id=review_result.handoff_id),
    }


@pytest.fixture
def journey_api_context():
    user = get_user_model().objects.create_user(
        username="journey-api@example.com",
        email="journey-api@example.com",
        password="test-password",
    )
    primary = _read_graph("journey-api-primary")
    foreign = _read_graph("journey-api-foreign")
    membership = Membership.objects.create(
        organization=primary["graph"]["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    Membership.objects.create(
        organization=foreign["graph"]["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return {
        "client": client,
        "membership": membership,
        "primary": primary,
        "foreign": foreign,
    }


def test_experiment_campaign_journey_and_handoff_reads_are_traceable(journey_api_context):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    headers = _headers(context["graph"]["organization"])
    query = _query(context)

    experiments = client.get(reverse("growth-market-experiments"), query, **headers)
    assert experiments.status_code == 200, experiments.json()
    assert experiments.json()["count"] == 1
    assert experiments.json()["results"][0]["id"] == str(context["experiment"].id)

    experiment = client.get(
        reverse(
            "growth-market-experiment-detail",
            kwargs={"experiment_id": context["experiment"].id},
        ),
        query,
        **headers,
    )
    assert experiment.status_code == 200, experiment.json()
    assert experiment.json()["hypothesis_id"] == str(context["hypothesis"].id)

    experiment_campaigns = client.get(
        reverse(
            "growth-market-experiment-campaigns",
            kwargs={"experiment_id": context["experiment"].id},
        ),
        query,
        **headers,
    )
    assert experiment_campaigns.status_code == 200, experiment_campaigns.json()
    assert [item["id"] for item in experiment_campaigns.json()["results"]] == [
        str(context["campaign"].id)
    ]

    campaigns = client.get(reverse("growth-autopilot-campaigns"), query, **headers)
    assert campaigns.status_code == 200, campaigns.json()
    assert campaigns.json()["count"] == 1
    assert campaigns.json()["results"][0]["experiment_id"] == str(context["experiment"].id)

    campaign = client.get(
        reverse(
            "growth-autopilot-campaign-detail",
            kwargs={"campaign_id": context["campaign"].id},
        ),
        query,
        **headers,
    )
    assert campaign.status_code == 200, campaign.json()
    assert campaign.json()["product_snapshot_id"] == str(context["campaign"].product_snapshot_id)

    campaign_journeys = client.get(
        reverse(
            "growth-autopilot-campaign-journeys",
            kwargs={"campaign_id": context["campaign"].id},
        ),
        query,
        **headers,
    )
    assert campaign_journeys.status_code == 200, campaign_journeys.json()
    assert campaign_journeys.json()["count"] == 2
    assert {item["status"] for item in campaign_journeys.json()["results"]} == {
        JourneyStatus.ELIGIBLE,
        JourneyStatus.REVIEW,
    }

    journeys = client.get(
        reverse("growth-prospect-journeys"),
        _query(context, status=JourneyStatus.ELIGIBLE),
        **headers,
    )
    assert journeys.status_code == 200, journeys.json()
    assert [item["id"] for item in journeys.json()["results"]] == [
        str(context["eligible_journey"].id)
    ]

    journey = client.get(
        reverse(
            "growth-prospect-journey-detail",
            kwargs={"journey_id": context["eligible_journey"].id},
        ),
        query,
        **headers,
    )
    assert journey.status_code == 200, journey.json()
    payload = journey.json()
    assert payload["campaign_id"] == str(context["campaign"].id)
    assert len(payload["evidence_objects"]) == 1
    assert len(payload["gate_results"]) == 6
    assert len(payload["score_components"]) == 5
    assert "token_digest" not in str(payload)

    handoffs = client.get(
        reverse("growth-handoffs"),
        _query(context, status="OPEN", handoff_type="ACCOUNT_REVIEW"),
        **headers,
    )
    assert handoffs.status_code == 200, handoffs.json()
    assert [item["id"] for item in handoffs.json()["results"]] == [str(context["handoff"].id)]

    handoff = client.get(
        reverse(
            "growth-handoff-detail",
            kwargs={"handoff_id": context["handoff"].id},
        ),
        query,
        **headers,
    )
    assert handoff.status_code == 200, handoff.json()
    assert handoff.json()["journey_id"] == str(context["review_journey"].id)


def test_journey_list_cursor_is_bound_to_tenant_mode_scenario_and_filters(
    journey_api_context,
):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    headers = _headers(context["graph"]["organization"])

    first = client.get(
        reverse("growth-prospect-journeys"),
        _query(context, limit=1),
        **headers,
    )
    assert first.status_code == 200, first.json()
    assert first.json()["count"] == 2
    assert first.json()["returned_count"] == 1
    assert first.json()["next_cursor"]

    second = client.get(
        reverse("growth-prospect-journeys"),
        _query(context, cursor=first.json()["next_cursor"]),
        **headers,
    )
    assert second.status_code == 200, second.json()
    assert second.json()["returned_count"] == 1
    assert {
        first.json()["results"][0]["id"],
        second.json()["results"][0]["id"],
    } == {
        str(context["eligible_journey"].id),
        str(context["review_journey"].id),
    }

    changed_filter = client.get(
        reverse("growth-prospect-journeys"),
        _query(
            context,
            cursor=first.json()["next_cursor"],
            status=JourneyStatus.ELIGIBLE,
        ),
        **headers,
    )
    assert changed_filter.status_code == 400
    assert changed_filter.json()["code"] == "validation_error"


def test_cross_organization_resources_are_hidden(journey_api_context):
    client = journey_api_context["client"]
    primary = journey_api_context["primary"]
    foreign = journey_api_context["foreign"]
    headers = _headers(primary["graph"]["organization"])
    query = _query(primary)

    requests = [
        (
            "growth-market-experiment-detail",
            {"experiment_id": foreign["experiment"].id},
        ),
        (
            "growth-market-experiment-campaigns",
            {"experiment_id": foreign["experiment"].id},
        ),
        (
            "growth-autopilot-campaign-detail",
            {"campaign_id": foreign["campaign"].id},
        ),
        (
            "growth-autopilot-campaign-journeys",
            {"campaign_id": foreign["campaign"].id},
        ),
        (
            "growth-prospect-journey-detail",
            {"journey_id": foreign["eligible_journey"].id},
        ),
        (
            "growth-prospect-journey-timeline",
            {"journey_id": foreign["eligible_journey"].id},
        ),
        ("growth-handoff-detail", {"handoff_id": foreign["handoff"].id}),
    ]
    for route_name, kwargs in requests:
        response = client.get(reverse(route_name, kwargs=kwargs), query, **headers)
        assert response.status_code == 404, (route_name, response.content)
        assert response.json()["code"] == "not_found"


def test_mode_scenario_and_role_filters_fail_closed_with_unified_errors(
    journey_api_context,
):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    foreign = journey_api_context["foreign"]
    headers = _headers(context["graph"]["organization"])

    invalid_requests = [
        client.get(reverse("growth-market-experiments"), {}, **headers),
        client.get(
            reverse("growth-market-experiments"),
            {"execution_mode": ExecutionMode.DRY_RUN},
            **headers,
        ),
        client.get(
            reverse("growth-market-experiments"),
            {
                "execution_mode": ExecutionMode.LIVE,
                "scenario_id": str(context["graph"]["scenario"].id),
            },
            **headers,
        ),
        client.get(
            reverse("growth-market-experiments"),
            {
                **_query(context),
                "organization_id": str(foreign["graph"]["organization"].id),
            },
            **headers,
        ),
    ]
    assert all(response.status_code == 400 for response in invalid_requests)
    for response in invalid_requests:
        assert set(response.json()) == {"code", "message", "details", "request_id"}
        assert response.json()["code"] == "validation_error"

    wrong_scenario = client.get(
        reverse("growth-prospect-journeys"),
        {
            "execution_mode": ExecutionMode.DRY_RUN,
            "scenario_id": str(foreign["graph"]["scenario"].id),
        },
        **headers,
    )
    assert wrong_scenario.status_code == 200
    assert wrong_scenario.json()["count"] == 0

    wrong_scenario_detail = client.get(
        reverse(
            "growth-prospect-journey-detail",
            kwargs={"journey_id": context["eligible_journey"].id},
        ),
        {
            "execution_mode": ExecutionMode.DRY_RUN,
            "scenario_id": str(foreign["graph"]["scenario"].id),
        },
        **headers,
    )
    assert wrong_scenario_detail.status_code == 404

    journey_api_context["membership"].role = OrganizationRole.VIEWER
    journey_api_context["membership"].save(update_fields=["role", "updated_at"])
    forbidden = client.get(reverse("growth-handoffs"), _query(context), **headers)
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "permission_denied"


def test_journey_timeline_is_stably_sorted_and_tenant_scoped(journey_api_context):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    headers = _headers(context["graph"]["organization"])
    route = reverse(
        "growth-prospect-journey-timeline",
        kwargs={"journey_id": context["eligible_journey"].id},
    )

    first = client.get(route, _query(context), **headers)
    second = client.get(route, _query(context), **headers)
    assert first.status_code == 200, first.json()
    assert second.status_code == 200, second.json()
    assert first.json() == second.json()

    timeline = first.json()
    ordering = [
        (item["occurred_at"], item["resource_type"], item["resource_id"]) for item in timeline
    ]
    assert ordering == sorted(ordering)
    assert {item["resource_type"] for item in timeline} >= {
        "JOURNEY",
        "EVIDENCE",
        "GATE_RESULT",
        "SCORE_COMPONENT",
        "AUDIT_EVENT",
    }
    tied_gate_groups: dict[str, list[str]] = {}
    for item in timeline:
        if item["resource_type"] == "GATE_RESULT":
            tied_gate_groups.setdefault(item["occurred_at"], []).append(item["resource_id"])
    assert all(ids == sorted(ids) for ids in tied_gate_groups.values())


def test_slice3_read_endpoints_do_not_implement_unsafe_state_writes(journey_api_context):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    response = client.post(
        reverse("growth-market-experiments"),
        _query(context),
        format="json",
        **_headers(context["graph"]["organization"]),
    )
    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"

    assert MarketExperiment.objects.get(id=context["experiment"].id).status == "RUNNING"


def test_handoff_accept_and_resolve_api_are_idempotent_and_return_current_journey(
    journey_api_context,
):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    headers = _headers(context["graph"]["organization"])
    handoff = context["handoff"]
    accept_url = _command_url(
        "growth-handoff-accept",
        context,
        handoff_id=handoff.id,
    )
    resolve_url = _command_url(
        "growth-handoff-resolve",
        context,
        handoff_id=handoff.id,
    )

    accepted = client.post(
        accept_url,
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-handoff-accept",
        **headers,
    )
    replayed_accept = client.post(
        accept_url,
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-handoff-accept",
        **headers,
    )
    assert accepted.status_code == 200, accepted.json()
    assert replayed_accept.status_code == 200, replayed_accept.json()
    assert accepted.json()["handoff"]["status"] == "ACCEPTED"
    assert accepted.json()["handoff"]["assigned_to_id"] == journey_api_context["membership"].user_id
    assert accepted.json()["journey"]["status"] == JourneyStatus.REVIEW
    assert accepted.json()["replayed"] is False
    assert replayed_accept.json()["replayed"] is True

    resolved = client.post(
        resolve_url,
        {"action": "RESUME_SCREENING"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-handoff-resolve",
        **headers,
    )
    replayed_resolve = client.post(
        resolve_url,
        {"action": "RESUME_SCREENING"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-handoff-resolve",
        **headers,
    )
    assert resolved.status_code == 200, resolved.json()
    assert replayed_resolve.status_code == 200, replayed_resolve.json()
    assert resolved.json()["handoff"]["status"] == "RESOLVED"
    assert resolved.json()["handoff"]["resolution_code"] == "RESUME_SCREENING"
    assert resolved.json()["journey"]["status"] == JourneyStatus.SCREENING
    assert resolved.json()["replayed"] is False
    assert replayed_resolve.json()["replayed"] is True

    detail = client.get(
        reverse(
            "growth-prospect-journey-detail",
            kwargs={"journey_id": context["review_journey"].id},
        ),
        _query(context),
        **headers,
    )
    assert detail.status_code == 200, detail.json()
    assert detail.json()["status"] == JourneyStatus.SCREENING
    assert detail.json()["handoffs"][0]["status"] == "RESOLVED"


def test_handoff_command_api_rejects_missing_key_invalid_state_body_and_foreign_scope(
    journey_api_context,
):
    client = journey_api_context["client"]
    context = journey_api_context["primary"]
    foreign = journey_api_context["foreign"]
    headers = _headers(context["graph"]["organization"])
    accept_url = _command_url(
        "growth-handoff-accept",
        context,
        handoff_id=context["handoff"].id,
    )
    resolve_url = _command_url(
        "growth-handoff-resolve",
        context,
        handoff_id=context["handoff"].id,
    )

    missing_key = client.post(accept_url, {}, format="json", **headers)
    assert missing_key.status_code == 400
    assert missing_key.json()["code"] == "idempotency_key_required"

    unknown_field = client.post(
        accept_url,
        {"approve": True},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-unknown-field",
        **headers,
    )
    assert unknown_field.status_code == 400
    assert unknown_field.json()["code"] == "validation_error"

    invalid_action = client.post(
        resolve_url,
        {"action": "CONVERTED"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-invalid-action",
        **headers,
    )
    assert invalid_action.status_code == 400
    assert invalid_action.json()["code"] == "validation_error"

    unresolved_open = client.post(
        resolve_url,
        {"action": "EXCLUDE"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-resolve-open",
        **headers,
    )
    assert unresolved_open.status_code == 409
    assert unresolved_open.json()["code"] == "handoff_resolve_state_invalid"

    foreign_url = _command_url(
        "growth-handoff-accept",
        context,
        handoff_id=foreign["handoff"].id,
    )
    foreign_response = client.post(
        foreign_url,
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="api-cross-org-handoff",
        **headers,
    )
    assert foreign_response.status_code == 404
    assert foreign_response.json()["code"] == "not_found"

    context["handoff"].refresh_from_db()
    foreign["handoff"].refresh_from_db()
    assert context["handoff"].status == "OPEN"
    assert foreign["handoff"].status == "OPEN"
