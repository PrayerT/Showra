import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from audit.models import AuditEvent
from organizations.models import (
    Membership,
    Organization,
    OrganizationRole,
    OrganizationStatus,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def user():
    return get_user_model().objects.create_user(
        username="owner@example.com",
        email="owner@example.com",
        password="test-password",
    )


def test_create_organization_creates_admin_membership_and_audit_event(api_client, user):
    api_client.force_authenticate(user)

    response = api_client.post(
        reverse("growth-organizations"),
        {"name": "示例供应商", "slug": "example-supplier", "type": "SUPPLIER"},
        format="json",
        HTTP_X_REQUEST_ID="create-org-1",
    )

    assert response.status_code == 201
    organization = Organization.objects.get(slug="example-supplier")
    assert Membership.objects.get(organization=organization, user=user).role == (
        OrganizationRole.ORG_ADMIN
    )
    assert AuditEvent.objects.filter(
        organization=organization,
        action="organization.created",
        request_id="create-org-1",
    ).exists()
    assert AuditEvent.objects.filter(
        organization=organization,
        action="company_growth_team.provisioned",
        request_id="create-org-1",
    ).exists()


@pytest.mark.parametrize("organization_type", ["CUSTOMER", "PLATFORM"])
def test_self_service_cannot_create_privileged_or_customer_organizations(
    api_client,
    user,
    organization_type,
):
    api_client.force_authenticate(user)

    response = api_client.post(
        reverse("growth-organizations"),
        {
            "name": f"Forbidden {organization_type}",
            "slug": f"forbidden-{organization_type.lower()}",
            "type": organization_type,
        },
        format="json",
    )

    assert response.status_code == 400
    assert response.json()["code"] == "validation_error"


def test_user_only_lists_organizations_with_active_membership(api_client, user):
    visible = Organization.objects.create(name="Visible", slug="visible")
    Organization.objects.create(name="Hidden", slug="hidden")
    Membership.objects.create(organization=visible, user=user, role=OrganizationRole.VIEWER)
    api_client.force_authenticate(user)

    response = api_client.get(reverse("growth-organizations"))

    assert response.status_code == 200
    assert [item["slug"] for item in response.json()] == ["visible"]


def test_context_rejects_cross_organization_access_without_disclosure(api_client, user):
    allowed = Organization.objects.create(name="Allowed", slug="allowed")
    denied = Organization.objects.create(name="Denied", slug="denied")
    Membership.objects.create(organization=allowed, user=user, role=OrganizationRole.VIEWER)
    api_client.force_authenticate(user)

    response = api_client.get(
        reverse("growth-context"),
        HTTP_X_ORGANIZATION_ID=str(denied.pk),
        HTTP_X_REQUEST_ID="tenant-check-1",
    )

    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
    assert response.json()["request_id"] == "tenant-check-1"
    assert "Denied" not in str(response.json())


def test_context_returns_server_resolved_membership(api_client, user):
    organization = Organization.objects.create(name="Allowed", slug="allowed-context")
    membership = Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.TECH_REVIEWER,
    )
    api_client.force_authenticate(user)

    response = api_client.get(
        reverse("growth-context"),
        HTTP_X_ORGANIZATION_ID=str(organization.pk),
    )

    assert response.status_code == 200
    assert response.json()["organization"]["id"] == str(organization.pk)
    assert response.json()["membership"]["id"] == str(membership.pk)
    assert response.json()["membership"]["role"] == "TECH_REVIEWER"


def test_context_rejects_malformed_organization_id_as_permission_error(api_client, user):
    api_client.force_authenticate(user)

    response = api_client.get(
        reverse("growth-context"),
        HTTP_X_ORGANIZATION_ID="not-a-uuid",
    )

    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"


def test_context_rejects_suspended_organization(api_client, user):
    organization = Organization.objects.create(
        name="Suspended",
        slug="suspended-context",
        status=OrganizationStatus.SUSPENDED,
    )
    Membership.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.ORG_ADMIN,
    )
    api_client.force_authenticate(user)

    response = api_client.get(
        reverse("growth-context"),
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )

    assert response.status_code == 403
    assert response.json()["code"] == "permission_denied"
