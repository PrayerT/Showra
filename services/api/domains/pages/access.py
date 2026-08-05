from django.conf import settings
from django.core import signing
from django.utils import timezone

from .models import ShareLink, SharePageStatus

ACCESS_GRANT_SALT = "showra.targeted-page-access.v1"


class AccessGrantInvalid(Exception):
    pass


class AccessGrantExpired(Exception):
    pass


def public_page_state(page, *, link=None):
    if page.status != SharePageStatus.PUBLISHED:
        return "paused"
    now = timezone.now()
    if page.expires_at and page.expires_at <= now:
        return "expired"
    if link is not None:
        if not link.is_active:
            return "expired"
        if link.expires_at and link.expires_at <= now:
            return "expired"
    return None


def password_is_valid(link, password):
    return not link.password_hash or link.verify_password(password or "")


def response_hours_for_page(page):
    candidates = [
        (page.configuration or {}).get("response_hours"),
        (page.organization.business_defaults or {}).get("inquiry_response_hours"),
        24,
    ]
    for value in candidates:
        try:
            hours = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= hours <= 720:
            return hours
    return 24


def issue_access_grant(link):
    ttl_seconds = int(getattr(settings, "SHOWRA_PAGE_ACCESS_TTL_SECONDS", 900))
    token = signing.dumps(
        {"link_id": str(link.id), "page_id": str(link.page_id)},
        key=settings.SECRET_KEY,
        salt=ACCESS_GRANT_SALT,
        compress=True,
    )
    return token, ttl_seconds


def validate_access_grant(token, *, link):
    if not token:
        raise AccessGrantInvalid()
    ttl_seconds = int(getattr(settings, "SHOWRA_PAGE_ACCESS_TTL_SECONDS", 900))
    try:
        payload = signing.loads(
            token,
            key=settings.SECRET_KEY,
            salt=ACCESS_GRANT_SALT,
            max_age=ttl_seconds,
        )
    except signing.SignatureExpired as error:
        raise AccessGrantExpired() from error
    except signing.BadSignature as error:
        raise AccessGrantInvalid() from error
    if payload.get("link_id") != str(link.id) or payload.get("page_id") != str(link.page_id):
        raise AccessGrantInvalid()
    return payload


def resolve_access_grant(token):
    """Resolve a signed grant to its active link without requiring a URL token."""
    if not token:
        raise AccessGrantInvalid()
    ttl_seconds = int(getattr(settings, "SHOWRA_PAGE_ACCESS_TTL_SECONDS", 900))
    try:
        payload = signing.loads(
            token,
            key=settings.SECRET_KEY,
            salt=ACCESS_GRANT_SALT,
            max_age=ttl_seconds,
        )
    except signing.SignatureExpired as error:
        raise AccessGrantExpired() from error
    except signing.BadSignature as error:
        raise AccessGrantInvalid() from error
    try:
        link = ShareLink.objects.select_related("page").get(
            id=payload.get("link_id"),
            page_id=payload.get("page_id"),
        )
    except (ShareLink.DoesNotExist, ValueError, TypeError) as error:
        raise AccessGrantInvalid() from error
    return link
