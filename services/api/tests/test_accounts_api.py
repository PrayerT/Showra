import json
import uuid

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from domains.accounts.identity import (
    PROVIDER,
    IdentityOrganization,
    IdentityProviderUnavailable,
    VerifiedIdentity,
    _signed_headers,
)
from domains.accounts.models import (
    ExternalIdentity,
    Organization,
    OrganizationMember,
    OrganizationRole,
    PersonalAgentCredential,
)

User = get_user_model()


def test_unified_identity_signature_contract(settings, monkeypatch):
    settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = "identity-contract-key-32-characters!"
    monkeypatch.setattr("domains.accounts.identity.time.time", lambda: 1787616000)
    monkeypatch.setattr(
        "domains.accounts.identity.uuid.uuid4",
        lambda: uuid.UUID("123e4567-e89b-12d3-a456-426614174000"),
    )
    body = '{"email":"owner@example.com","password":"Password12345"}'

    headers = _signed_headers(body)

    assert headers["X-Showra-Identity-Signature"] == (
        "sha256=fec45c1d68ef80c71cff558c2874a0a9e46fb2787e7fb1364890f36039a6c0a4"
    )


def unified_identity(email: str, *, subject: str | None = None):
    organization_id = uuid.uuid4()
    return VerifiedIdentity(
        provider=PROVIDER,
        subject=subject or str(uuid.uuid4()),
        email=email,
        first_name="统一",
        last_name="用户",
        organizations=(
            IdentityOrganization(
                id=organization_id,
                name="统一企业",
                slug="unified-company",
                role="owner",
            ),
        ),
    )


@pytest.mark.django_db
def test_catalog_login_projects_unified_identity_and_issues_existing_jwt(settings, monkeypatch):
    settings.SHOWRA_IDENTITY_PROVIDER_VERIFY_URL = "http://identity.test/verify"
    settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = "x" * 32
    identity = unified_identity("new-owner@example.com")
    monkeypatch.setattr(
        "domains.accounts.serializers.verify_credentials",
        lambda email, password: identity,
    )

    response = APIClient().post(
        reverse("auth-login"),
        {"email": identity.email, "password": "UnifiedPassword123"},
        format="json",
    )

    assert response.status_code == 200
    assert set(response.data) == {"access", "refresh"}
    external = ExternalIdentity.objects.get(provider=PROVIDER, subject=identity.subject)
    assert external.user.email == identity.email
    assert not external.user.has_usable_password()
    membership = OrganizationMember.objects.get(
        organization_id=identity.organizations[0].id,
        user=external.user,
    )
    assert membership.role == OrganizationRole.OWNER


@pytest.mark.django_db
def test_catalog_login_fails_closed_when_linked_identity_provider_is_unavailable(
    settings, monkeypatch
):
    settings.SHOWRA_IDENTITY_PROVIDER_VERIFY_URL = "http://identity.test/verify"
    settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = "x" * 32
    user = User.objects.create_user(
        username="linked@example.com",
        email="linked@example.com",
        password="LegacyPassword123",
    )
    ExternalIdentity.objects.create(user=user, provider=PROVIDER, subject=str(uuid.uuid4()))

    def unavailable(email, password):
        raise IdentityProviderUnavailable()

    monkeypatch.setattr("domains.accounts.serializers.verify_credentials", unavailable)
    response = APIClient().post(
        reverse("auth-login"),
        {"email": user.email, "password": "LegacyPassword123"},
        format="json",
    )

    assert response.status_code == 503


@pytest.mark.django_db
def test_catalog_legacy_login_remains_available_during_identity_migration(settings, monkeypatch):
    settings.SHOWRA_IDENTITY_PROVIDER_VERIFY_URL = "http://identity.test/verify"
    settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = "x" * 32
    user = User.objects.create_user(
        username="legacy@example.com",
        email="legacy@example.com",
        password="LegacyPassword123",
    )
    monkeypatch.setattr(
        "domains.accounts.serializers.verify_credentials",
        lambda email, password: None,
    )

    response = APIClient().post(
        reverse("auth-login"),
        {"email": user.email, "password": "LegacyPassword123"},
        format="json",
    )

    assert response.status_code == 200


@pytest.mark.django_db
def test_personal_agent_registration_creates_owner_identity_and_reserved_sender():
    response = APIClient().post(
        reverse("auth-register"),
        {
            "email": "owner@example.com",
            "password": "StrongPassword123",
            "company_name": "统一企业",
            "first_name": "统一",
            "last_name": "用户",
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.data["provider"] == PROVIDER
    assert response.data["sender_status"] == "RESERVED"
    assert response.data["authorization_status"] == "PENDING"
    user = User.objects.get(email="owner@example.com")
    credential = PersonalAgentCredential.objects.get(user=user)
    assert not user.has_usable_password()
    assert credential.password_hash != "StrongPassword123"
    external = ExternalIdentity.objects.get(user=user, provider=PROVIDER)
    assert external.subject == str(user.id)
    membership = OrganizationMember.objects.get(user=user)
    assert membership.role == OrganizationRole.OWNER


@pytest.mark.django_db
def test_personal_agent_registration_rejects_duplicate_email():
    User.objects.create_user(
        username="existing@example.com",
        email="existing@example.com",
        password="ExistingPassword123",
    )

    response = APIClient().post(
        reverse("auth-register"),
        {
            "email": "EXISTING@example.com",
            "password": "StrongPassword123",
            "company_name": "重复企业",
        },
        format="json",
    )

    assert response.status_code == 409
    assert response.data["code"] == "identity_email_taken"


@pytest.mark.django_db
def test_personal_agent_identity_verify_requires_signature_and_returns_orgs(settings):
    settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY = "x" * 32
    registration = APIClient().post(
        reverse("auth-register"),
        {
            "email": "verify@example.com",
            "password": "StrongPassword123",
            "company_name": "验证企业",
        },
        format="json",
    )
    assert registration.status_code == 201
    body = json.dumps(
        {"email": "verify@example.com", "password": "StrongPassword123"},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    headers = _signed_headers(body)
    response = APIClient().post(
        reverse("identity-verify"),
        body,
        content_type="application/json",
        **{
            "HTTP_X_SHOWRA_IDENTITY_TIMESTAMP": headers["X-Showra-Identity-Timestamp"],
            "HTTP_X_SHOWRA_IDENTITY_NONCE": headers["X-Showra-Identity-Nonce"],
            "HTTP_X_SHOWRA_IDENTITY_SIGNATURE": headers["X-Showra-Identity-Signature"],
        },
    )

    assert response.status_code == 200
    assert response.data["provider"] == PROVIDER
    assert response.data["organizations"][0]["role"] == "owner"

    replay = APIClient().post(
        reverse("identity-verify"),
        body,
        content_type="application/json",
        **{
            "HTTP_X_SHOWRA_IDENTITY_TIMESTAMP": headers["X-Showra-Identity-Timestamp"],
            "HTTP_X_SHOWRA_IDENTITY_NONCE": headers["X-Showra-Identity-Nonce"],
            "HTTP_X_SHOWRA_IDENTITY_SIGNATURE": headers["X-Showra-Identity-Signature"],
        },
    )
    assert replay.status_code == 401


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
