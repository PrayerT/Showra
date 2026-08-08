from django.conf import settings
from django.db import models

from common.models import TimeStampedUUIDModel


class OrganizationType(models.TextChoices):
    SUPPLIER = "SUPPLIER", "Supplier"
    CUSTOMER = "CUSTOMER", "Customer"
    PLATFORM = "PLATFORM", "Platform"


class OrganizationStatus(models.TextChoices):
    ACTIVE = "ACTIVE", "Active"
    SUSPENDED = "SUSPENDED", "Suspended"


class Organization(TimeStampedUUIDModel):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=120, unique=True)
    type = models.CharField(
        max_length=16,
        choices=OrganizationType,
        default=OrganizationType.SUPPLIER,
    )
    status = models.CharField(
        max_length=16,
        choices=OrganizationStatus,
        default=OrganizationStatus.ACTIVE,
    )

    def __str__(self) -> str:
        return self.name


class OrganizationRole(models.TextChoices):
    ORG_ADMIN = "ORG_ADMIN", "Organization admin"
    OPERATOR = "OPERATOR", "Growth operator"
    SALES_MANAGER = "SALES_MANAGER", "Sales manager"
    SALES_REP = "SALES_REP", "Sales representative"
    TECH_REVIEWER = "TECH_REVIEWER", "Technical reviewer"
    DATA_REVIEWER = "DATA_REVIEWER", "Data reviewer"
    VIEWER = "VIEWER", "Viewer"


class Membership(TimeStampedUUIDModel):
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="growth_memberships",
    )
    role = models.CharField(
        max_length=32,
        choices=OrganizationRole,
        default=OrganizationRole.VIEWER,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "user"],
                name="growth_unique_organization_user",
            )
        ]
