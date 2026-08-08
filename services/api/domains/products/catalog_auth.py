import time
import uuid
from dataclasses import dataclass

from django.conf import settings
from django.core import signing
from django.core.exceptions import ImproperlyConfigured
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import SAFE_METHODS, BasePermission

from domains.accounts.models import Organization

CATALOG_SERVICE_TOKEN_SALT = "showra.catalog.portfolio.service.v1"
CATALOG_SERVICE_AUDIENCE = "showra-catalog"
CATALOG_SERVICE_ISSUER = "showra-growth"
CATALOG_PORTFOLIO_READ_SCOPE = "catalog.portfolio.read"
CATALOG_GROWTH_PAGE_WRITE_SCOPE = "catalog.growth-pages.write"


@dataclass(frozen=True)
class CatalogServicePrincipal:
    subject: str
    organization_id: str
    scopes: frozenset[str]

    is_catalog_service: bool = True
    is_authenticated: bool = True
    is_anonymous: bool = False

    @property
    def pk(self):
        return f"{self.subject}:{self.organization_id}"


def _signing_key() -> str:
    key = str(settings.SHOWRA_CATALOG_SERVICE_SIGNING_KEY).strip()
    if not key:
        raise ImproperlyConfigured("SHOWRA_CATALOG_SERVICE_SIGNING_KEY is required.")
    if len(key) < 32:
        raise ImproperlyConfigured(
            "SHOWRA_CATALOG_SERVICE_SIGNING_KEY must contain at least 32 characters."
        )
    return key


def issue_catalog_service_token(
    *,
    organization_id,
    subject: str = CATALOG_SERVICE_ISSUER,
    scopes: tuple[str, ...] = (CATALOG_PORTFOLIO_READ_SCOPE,),
    ttl_seconds: int = 300,
) -> str:
    max_age = int(settings.SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS)
    if ttl_seconds < 1 or ttl_seconds > max_age:
        raise ValueError(f"ttl_seconds must be between 1 and {max_age}.")
    issued_at = int(time.time())
    payload = {
        "version": "1.0",
        "token_type": "catalog_service",
        "iss": CATALOG_SERVICE_ISSUER,
        "aud": CATALOG_SERVICE_AUDIENCE,
        "sub": subject,
        "catalog_organization_id": str(organization_id),
        "scopes": sorted(set(scopes)),
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
        "jti": str(uuid.uuid4()),
    }
    return signing.dumps(
        payload,
        key=_signing_key(),
        salt=CATALOG_SERVICE_TOKEN_SALT,
        compress=True,
    )


class CatalogServiceTokenAuthentication(BaseAuthentication):
    def authenticate(self, request):
        header = get_authorization_header(request).split()
        if not header:
            return None
        if len(header) != 2 or header[0].lower() != b"bearer":
            raise AuthenticationFailed("Catalog service authentication header is invalid.")
        try:
            token = header[1].decode("ascii")
        except UnicodeDecodeError as error:
            raise AuthenticationFailed("Catalog service token is invalid.") from error
        try:
            payload = signing.loads(
                token,
                key=_signing_key(),
                salt=CATALOG_SERVICE_TOKEN_SALT,
                max_age=int(settings.SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS),
            )
        except (signing.BadSignature, signing.SignatureExpired) as error:
            raise AuthenticationFailed("Catalog service token is invalid or expired.") from error
        if not isinstance(payload, dict):
            raise AuthenticationFailed("Catalog service token payload is invalid.")
        now = int(time.time())
        if (
            payload.get("version") != "1.0"
            or payload.get("token_type") != "catalog_service"
            or payload.get("iss") != CATALOG_SERVICE_ISSUER
            or payload.get("aud") != CATALOG_SERVICE_AUDIENCE
            or not isinstance(payload.get("iat"), int)
            or not isinstance(payload.get("exp"), int)
            or payload["iat"] > now + 5
            or payload["exp"] <= now
            or payload["exp"] - payload["iat"]
            > int(settings.SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS)
        ):
            raise AuthenticationFailed("Catalog service token claims are invalid.")
        try:
            organization_id = str(uuid.UUID(str(payload.get("catalog_organization_id"))))
        except (TypeError, ValueError) as error:
            raise AuthenticationFailed("Catalog service organization claim is invalid.") from error
        organization = Organization.objects.filter(id=organization_id).first()
        if organization is None:
            raise AuthenticationFailed("Catalog service organization is unavailable.")
        raw_scopes = payload.get("scopes")
        if not isinstance(raw_scopes, list) or not all(
            isinstance(item, str) for item in raw_scopes
        ):
            raise AuthenticationFailed("Catalog service scope claim is invalid.")
        subject = payload.get("sub")
        try:
            uuid.UUID(str(payload.get("jti")))
        except (TypeError, ValueError) as error:
            raise AuthenticationFailed("Catalog service token identifier is invalid.") from error
        if not isinstance(subject, str) or not subject.strip():
            raise AuthenticationFailed("Catalog service subject claim is invalid.")
        principal = CatalogServicePrincipal(
            subject=subject,
            organization_id=organization_id,
            scopes=frozenset(raw_scopes),
        )
        request.catalog_organization = organization
        return principal, payload

    def authenticate_header(self, request):
        return 'Bearer realm="catalog-portfolio"'


class CatalogPortfolioReadPermission(BasePermission):
    def has_permission(self, request, view):
        return (
            request.method in SAFE_METHODS
            and getattr(request.user, "is_catalog_service", False)
            and CATALOG_PORTFOLIO_READ_SCOPE in request.user.scopes
        )


class CatalogGrowthPageWritePermission(BasePermission):
    """Admit only Growth service principals explicitly scoped for page writes."""

    def has_permission(self, request, view):
        return (
            request.method not in SAFE_METHODS
            and getattr(request.user, "is_catalog_service", False)
            and CATALOG_GROWTH_PAGE_WRITE_SCOPE in request.user.scopes
        )
