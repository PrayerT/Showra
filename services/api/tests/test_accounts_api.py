import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole

User = get_user_model()


@pytest.mark.django_db
def test_organization_member_routes_accept_and_validate_path_organization():
    owner = User.objects.create_user(username="owner@example.com", email="owner@example.com")
    teammate = User.objects.create_user(
        username="teammate@example.com",
        email="teammate@example.com",
    )
    organization = Organization.objects.create(name="Workspace", slug="workspace-members")
    other = Organization.objects.create(name="Other", slug="other-members")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    member = OrganizationMember.objects.create(
        organization=organization,
        user=teammate,
        role=OrganizationRole.EDITOR,
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    response = client.get(
        reverse("organization-members", args=[organization.id]),
        **headers,
    )
    assert response.status_code == 200
    assert {item["email"] for item in response.data} == {
        "owner@example.com",
        "teammate@example.com",
    }

    update = client.patch(
        reverse("organization-member-detail", args=[organization.id, member.id]),
        {"role": OrganizationRole.ADMIN},
        format="json",
        **headers,
    )
    assert update.status_code == 200
    member.refresh_from_db()
    assert member.role == OrganizationRole.ADMIN

    mismatch = client.get(
        reverse("organization-members", args=[other.id]),
        **headers,
    )
    assert mismatch.status_code == 404
