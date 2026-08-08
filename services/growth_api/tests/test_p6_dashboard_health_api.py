"""P6 dashboard endpoints: real Provider health and mandate budget status.

``provider-health`` aggregates only persisted DeliveryAttempt/EngagementEvent
rows in the requested mode scope, so fixtures and the simulation ledger can
never inflate the dashboard.  ``budget-status`` reports the active mandate's
reserved total and the same EXHAUSTED signal the outcome decision maps to a
PAUSE recommendation.  Both endpoints are read-only, tenant- and mode-scoped,
and require an OPERATOR/ORG_ADMIN membership.
"""

from __future__ import annotations

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from journeys.models import JourneyStatus
from organizations.models import Membership, OrganizationRole
from providers.contracts import ChannelCapabilities
from providers.simulation import SimulationChannelProvider
from teams.models import MandateStatus
from tests.test_journey_delivery_services import _prepare, _single_ready, _submit

pytestmark = pytest.mark.django_db


class _BudgetChannelProvider(SimulationChannelProvider):
    """Simulation channel with a non-zero per-send fee so budget-state
    assertions exercise a real reservation amount."""

    def capabilities(self) -> ChannelCapabilities:
        return super().capabilities().model_copy(update={"fee_micros_per_send": 100_000})


def _subject(slug: str, *, provider_class=SimulationChannelProvider):
    """One DELIVERED journey with a real BudgetReservation row."""
    graph, provider, registry, journey, endpoint, message = _single_ready(
        slug, provider_class=provider_class
    )
    mandate = journey.mandate
    mandate.status = MandateStatus.ACTIVE
    mandate.save(update_fields=["status", "updated_at"])
    prepared = _prepare(registry, journey, endpoint, message, key=f"{slug}-delivery")
    _submit(registry, journey, prepared.attempt_id)
    journey.refresh_from_db()
    return {
        "graph": graph,
        "journey": journey,
        "attempt": prepared.attempt_id,
    }


def _client(graph) -> APIClient:
    user = get_user_model().objects.create_user(
        username="dashboard-api@example.com",
        email="dashboard-api@example.com",
        password="test-password",
    )
    Membership.objects.create(
        organization=graph["organization"],
        user=user,
        role=OrganizationRole.OPERATOR,
    )
    client = APIClient()
    client.force_authenticate(user)
    return client


def _scope_query(graph) -> str:
    journey = graph["journey"]
    return f"execution_mode={journey.execution_mode}&scenario_id={journey.scenario_id}"


def _org_headers(graph) -> dict[str, str]:
    return {"HTTP_X_ORGANIZATION_ID": str(graph["organization"].id)}


def test_provider_health_aggregates_delivery_and_events_in_scope() -> None:
    subject = _subject("p6-health")
    journey = subject["journey"]
    assert journey.status == JourneyStatus.SENT
    client = _client(subject["graph"])

    response = client.get(
        f"{reverse('growth-provider-health')}?{_scope_query(subject)}",
        **_org_headers(subject["graph"]),
    )
    assert response.status_code == 200, response.json()
    body = response.json()

    assert isinstance(body["providers"], list)
    assert body["providers"], "the delivered attempt must register its provider"
    provider = body["providers"][0]
    # The provider key comes from the attempt's binding version, and the
    # DELIVERED counter reflects the submitted attempt - not any fixture.
    assert provider["provider_id"] == "simulation-channel-v1"
    assert provider["delivered"] == 1
    assert provider["last_activity_at"] is not None

    # Runtime reflects the active binding heartbeat, never a simulation.
    assert body["runtime"]["binding_id"] is not None
    assert body["runtime"]["desired_state"] == "RUNNING"
    assert "healthy" in body["runtime"]
    assert isinstance(body["recent_receipts"], list)


def test_provider_health_requires_auth_and_hides_foreign_organizations() -> None:
    subject = _subject("p6-health-foreign")
    scope = _scope_query(subject)

    anonymous = APIClient()
    assert anonymous.get(f"{reverse('growth-provider-health')}?{scope}").status_code in (
        401,
        403,
    )

    user = get_user_model().objects.create_user(
        username="foreign-dashboard@example.com",
        email="foreign-dashboard@example.com",
        password="test-password",
    )
    foreign_client = APIClient()
    foreign_client.force_authenticate(user)
    # The caller is authenticated but holds no membership for this
    # organization, so the organization context fails closed (403) and no
    # provider activity from the foreign organization can leak.
    response = foreign_client.get(
        f"{reverse('growth-provider-health')}?{scope}",
        **_org_headers(subject["graph"]),
    )
    assert response.status_code == 403, response.json()
    assert "providers" not in response.json()


def test_budget_status_reports_reserved_total_and_exhausted_state() -> None:
    subject = _subject("p6-budget", provider_class=_BudgetChannelProvider)
    journey = subject["journey"]
    client = _client(subject["graph"])
    scope = _scope_query(subject)

    response = client.get(
        f"{reverse('growth-budget-status')}?{scope}", **_org_headers(subject["graph"])
    )
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["mandate_id"] == str(journey.mandate_id)
    assert body["reservation_count"] >= 1
    assert float(body["reserved_total"]) > 0
    assert body["budget_state"] in {"OK", "EXHAUSTED"}
    # The dashboard stays a reader: it reports the deterministic signal.
    assert body["currency"] is not None

    # A budget cap below the reserved total flips the deterministic signal.
    mandate = journey.mandate
    mandate.total_budget = 0.01
    mandate.save(update_fields=["total_budget", "updated_at"])
    exhausted = client.get(
        f"{reverse('growth-budget-status')}?{scope}", **_org_headers(subject["graph"])
    )
    assert exhausted.status_code == 200, exhausted.json()
    assert exhausted.json()["budget_state"] == "EXHAUSTED"


def test_dashboard_endpoints_reject_viewer_role() -> None:
    subject = _subject("p6-viewer")
    scope = _scope_query(subject)
    user = get_user_model().objects.create_user(
        username="viewer@example.com",
        email="viewer@example.com",
        password="test-password",
    )
    Membership.objects.create(
        organization=subject["graph"]["organization"],
        user=user,
        role=OrganizationRole.VIEWER,
    )
    client = APIClient()
    client.force_authenticate(user)
    assert (
        client.get(
            f"{reverse('growth-provider-health')}?{scope}",
            **_org_headers(subject["graph"]),
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"{reverse('growth-budget-status')}?{scope}",
            **_org_headers(subject["graph"]),
        ).status_code
        == 403
    )
