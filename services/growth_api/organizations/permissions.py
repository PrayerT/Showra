import uuid

from rest_framework.permissions import BasePermission

from .models import Membership


class OrganizationContextPermission(BasePermission):
    message = "当前用户无权访问该组织。"

    def has_permission(self, request, view) -> bool:
        organization_id = request.headers.get("X-Organization-ID", "").strip()
        if not organization_id or not request.user.is_authenticated:
            return False
        try:
            organization_id = uuid.UUID(organization_id)
        except ValueError:
            return False

        membership = (
            Membership.objects.select_related("organization")
            .filter(
                organization_id=organization_id,
                user=request.user,
                is_active=True,
            )
            .first()
        )
        if membership is None:
            return False

        required_roles = getattr(view, "required_roles", ())
        if required_roles and membership.role not in required_roles:
            self.message = "当前角色无权执行此操作。"
            return False

        request.organization = membership.organization
        request.organization_membership = membership
        return True
