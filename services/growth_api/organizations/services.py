from django.db import transaction

from audit.models import ActorType, AuditEvent

from .models import Membership, Organization, OrganizationRole


@transaction.atomic
def create_organization(
    *,
    actor,
    name: str,
    slug: str,
    organization_type: str,
    request_id: str = "",
) -> Organization:
    organization = Organization.objects.create(
        name=name,
        slug=slug,
        type=organization_type,
    )
    Membership.objects.create(
        organization=organization,
        user=actor,
        role=OrganizationRole.ORG_ADMIN,
    )
    AuditEvent.objects.create(
        organization=organization,
        actor_type=ActorType.USER,
        actor_id=str(actor.pk),
        action="organization.created",
        entity_type="Organization",
        entity_id=organization.pk,
        before=None,
        after={"name": organization.name, "slug": organization.slug},
        request_id=request_id,
    )
    return organization
