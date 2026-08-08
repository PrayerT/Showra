from django.db import transaction

from audit.models import ActorType, AuditEvent
from common.exceptions import GrowthConflict

from .models import Membership, Organization, OrganizationRole, OrganizationType


@transaction.atomic
def create_organization(
    *,
    actor,
    name: str,
    slug: str,
    organization_type: str,
    request_id: str = "",
) -> Organization:
    if organization_type != OrganizationType.SUPPLIER:
        raise GrowthConflict(
            "Growth 自助入口只允许创建供应商组织。",
            code="supplier_organization_required",
        )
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
    from teams.services import provision_company_growth_team

    provision_company_growth_team(
        organization=organization,
        actor=actor,
        request_id=request_id,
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
