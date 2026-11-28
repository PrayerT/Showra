import hashlib
import hmac
import json
import time
import uuid
from dataclasses import dataclass

import httpx
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.core.cache import cache
from django.db import transaction
from django.utils.text import slugify
from rest_framework.exceptions import APIException

from .models import (
    ExternalIdentity,
    Organization,
    OrganizationMember,
    OrganizationRole,
    PersonalAgentCredential,
)

User = get_user_model()

PROVIDER = "personal_agent"
SIGNATURE_MAX_AGE_SECONDS = 60
ROLE_MAP = {
    "owner": OrganizationRole.OWNER,
    "admin": OrganizationRole.ADMIN,
    "member": OrganizationRole.VIEWER,
}
ROLE_NAMES = {value: key for key, value in ROLE_MAP.items()}


class IdentityProviderUnavailable(APIException):
    status_code = 503
    default_detail = "统一身份服务暂时不可用，请稍后重试。"
    default_code = "identity_provider_unavailable"


class IdentityConflict(Exception):
    pass


class IdentityRegistrationConflict(Exception):
    pass


@dataclass(frozen=True)
class IdentityOrganization:
    id: uuid.UUID
    name: str
    slug: str
    role: str


@dataclass(frozen=True)
class VerifiedIdentity:
    provider: str
    subject: str
    email: str
    first_name: str
    last_name: str
    organizations: tuple[IdentityOrganization, ...]


def identity_provider_enabled() -> bool:
    return bool(
        str(settings.SHOWRA_IDENTITY_PROVIDER_VERIFY_URL).strip()
        and str(settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY).strip()
    )


def _signed_headers(body: str) -> dict[str, str]:
    timestamp = str(int(time.time()))
    nonce = str(uuid.uuid4())
    body_hash = hashlib.sha256(body.encode()).hexdigest()
    message = f"{timestamp}.{nonce}.{body_hash}".encode()
    signature = hmac.new(
        str(settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY).encode(),
        message,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-Showra-Identity-Timestamp": timestamp,
        "X-Showra-Identity-Nonce": nonce,
        "X-Showra-Identity-Signature": f"sha256={signature}",
    }


def valid_service_signature(headers, body: str) -> bool:
    """Validate a short-lived Personal Agent service request.

    The nonce is stored briefly so a captured request cannot be replayed within
    the timestamp window. The cache is deliberately best effort. Signature and
    timestamp validation remain the authoritative checks when no cache backend
    is available.
    """

    key = str(settings.SHOWRA_IDENTITY_SERVICE_SIGNING_KEY).strip()
    if not key:
        return False
    timestamp = str(headers.get("X-Showra-Identity-Timestamp", "")).strip()
    nonce = str(headers.get("X-Showra-Identity-Nonce", "")).strip()
    supplied = str(headers.get("X-Showra-Identity-Signature", "")).strip()
    if supplied.startswith("sha256="):
        supplied = supplied.removeprefix("sha256=")
    try:
        parsed_timestamp = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - parsed_timestamp) > SIGNATURE_MAX_AGE_SECONDS:
        return False
    if (
        not nonce
        or len(nonce) > 80
        or not all(character.isalnum() or character in "-_" for character in nonce)
    ):
        return False
    if len(supplied) != 64:
        return False
    message = f"{timestamp}.{nonce}.{hashlib.sha256(body.encode()).hexdigest()}".encode()
    expected = hmac.new(key.encode(), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(supplied, expected):
        return False
    try:
        return bool(cache.add(f"showra:identity:nonce:{nonce}", True, SIGNATURE_MAX_AGE_SECONDS))
    except Exception:
        return False


def _parse_identity(payload) -> VerifiedIdentity:
    if not isinstance(payload, dict):
        raise ValueError("identity payload must be an object")
    provider = payload.get("provider")
    subject = payload.get("subject")
    email = payload.get("email")
    if provider != PROVIDER or not all(
        isinstance(value, str) and value.strip() for value in (subject, email)
    ):
        raise ValueError("identity payload is missing stable identifiers")
    organizations = payload.get("organizations")
    if not isinstance(organizations, list) or not organizations:
        raise ValueError("identity payload has no organization")
    parsed_organizations = []
    for item in organizations:
        if not isinstance(item, dict):
            raise ValueError("identity organization must be an object")
        organization_id = uuid.UUID(str(item.get("id")))
        name = item.get("name")
        raw_slug = item.get("slug")
        role = item.get("role")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(raw_slug, str)
            or not raw_slug.strip()
            or role not in ROLE_MAP
        ):
            raise ValueError("identity organization is invalid")
        parsed_organizations.append(
            IdentityOrganization(
                id=organization_id,
                name=name.strip(),
                slug=raw_slug.strip(),
                role=role,
            )
        )
    return VerifiedIdentity(
        provider=provider,
        subject=subject.strip(),
        email=email.strip().lower(),
        first_name=str(payload.get("firstName") or "").strip(),
        last_name=str(payload.get("lastName") or "").strip(),
        organizations=tuple(parsed_organizations),
    )


def verify_credentials(email: str, password: str) -> VerifiedIdentity | None:
    if not identity_provider_enabled():
        return None
    body = json.dumps(
        {"email": email.strip().lower(), "password": password},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    try:
        with httpx.Client(
            timeout=float(settings.SHOWRA_IDENTITY_PROVIDER_TIMEOUT_SECONDS)
        ) as client:
            response = client.post(
                str(settings.SHOWRA_IDENTITY_PROVIDER_VERIFY_URL),
                content=body,
                headers=_signed_headers(body),
            )
    except httpx.HTTPError as error:
        raise IdentityProviderUnavailable() from error
    if response.status_code == 401:
        return None
    if response.status_code != 200:
        raise IdentityProviderUnavailable()
    try:
        return _parse_identity(response.json())
    except (TypeError, ValueError) as error:
        raise IdentityProviderUnavailable() from error


def local_personal_agent_identity(email: str, password: str) -> VerifiedIdentity | None:
    """Verify a credential against the Personal Agent identity projection.

    This is used by the replacement internal endpoint. Catalog callers still
    consume the versioned HTTP contract through ``verify_credentials``.
    """

    credential = (
        PersonalAgentCredential.objects.select_related("user")
        .filter(user__email__iexact=email.strip())
        .first()
    )
    user = credential.user if credential is not None else None
    if user is None or not user.is_active or not check_password(password, credential.password_hash):
        return None
    external = ExternalIdentity.objects.filter(user=user, provider=PROVIDER).first()
    if external is None:
        return None
    organizations = tuple(
        IdentityOrganization(
            id=membership.organization_id,
            name=membership.organization.name,
            slug=membership.organization.slug,
            role=ROLE_NAMES.get(membership.role, "member"),
        )
        for membership in OrganizationMember.objects.select_related("organization")
        .filter(user=user, is_active=True)
        .order_by("created_at")
    )
    if not organizations:
        return None
    return VerifiedIdentity(
        provider=PROVIDER,
        subject=external.subject,
        email=user.email.strip().lower(),
        first_name=user.first_name,
        last_name=user.last_name,
        organizations=organizations,
    )


def _unique_slug(raw_slug: str, organization_id: uuid.UUID) -> str:
    base = slugify(raw_slug)[:100] or f"organization-{str(organization_id)[:8]}"
    slug = base
    suffix = 1
    while Organization.objects.filter(slug=slug).exclude(id=organization_id).exists():
        suffix += 1
        slug = f"{base[:110]}-{suffix}"
    return slug


@transaction.atomic
def register_personal_agent_identity(
    *,
    email: str,
    password: str,
    company_name: str,
    first_name: str = "",
    last_name: str = "",
):
    """Create the Personal Agent credential and its first organization.

    The Personal Agent identity boundary owns the credential projection. Catalog
    callers only consume the signed verification contract and store their own
    ``ExternalIdentity`` link when a user logs in.
    """

    normalized_email = email.strip().lower()
    if User.objects.select_for_update().filter(email__iexact=normalized_email).exists():
        raise IdentityRegistrationConflict("email already exists")
    organization_id = uuid.uuid4()
    organization = Organization.objects.create(
        id=organization_id,
        name=company_name.strip(),
        slug=_unique_slug(company_name, organization_id),
        brand_name=company_name.strip(),
        contact_settings={"registration_source": PROVIDER, "email": normalized_email},
    )
    user = User(
        username=f"{PROVIDER}:{uuid.uuid4()}",
        email=normalized_email,
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        is_active=True,
    )
    user.set_unusable_password()
    user.save()
    PersonalAgentCredential.objects.create(user=user, password_hash=make_password(password))
    ExternalIdentity.objects.create(user=user, provider=PROVIDER, subject=str(user.id))
    OrganizationMember.objects.create(
        organization=organization,
        user=user,
        role=OrganizationRole.OWNER,
        is_active=True,
    )
    return user, organization


@transaction.atomic
def project_identity(identity: VerifiedIdentity, password: str):
    linked = (
        ExternalIdentity.objects.select_for_update()
        .select_related("user")
        .filter(provider=identity.provider, subject=identity.subject)
        .first()
    )
    if linked is not None:
        user = linked.user
        email_collision = (
            User.objects.filter(email__iexact=identity.email).exclude(id=user.id).exists()
        )
        if email_collision:
            raise IdentityConflict("identity email belongs to another Catalog user")
    else:
        email_matches = list(User.objects.select_for_update().filter(email__iexact=identity.email))
        if len(email_matches) > 1:
            raise IdentityConflict("identity email is ambiguous in Catalog")
        if email_matches:
            user = email_matches[0]
            if not user.check_password(password):
                raise IdentityConflict("existing Catalog account cannot be linked")
        else:
            user = User(
                username=f"{PROVIDER}:{identity.subject}",
                email=identity.email,
            )

    user.email = identity.email
    user.first_name = identity.first_name
    user.last_name = identity.last_name
    user.is_active = True
    user.set_unusable_password()
    user.save()
    if linked is None:
        ExternalIdentity.objects.create(
            user=user,
            provider=identity.provider,
            subject=identity.subject,
        )

    for snapshot in identity.organizations:
        organization, _ = Organization.objects.get_or_create(
            id=snapshot.id,
            defaults={
                "name": snapshot.name,
                "slug": _unique_slug(snapshot.slug, snapshot.id),
            },
        )
        OrganizationMember.objects.update_or_create(
            organization=organization,
            user=user,
            defaults={"role": ROLE_MAP[snapshot.role], "is_active": True},
        )
    return user
