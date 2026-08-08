from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import OrganizationRole
from domains.common.api import OrganizationContextMixin, idempotent_create

from .enterprise_declaration_serializers import EnterpriseDeclarationSerializer
from .enterprise_declarations import (
    EnterpriseDeclarationError,
    EnterpriseDeclarationValidationError,
    create_enterprise_declaration,
)
from .models import Product


class ProductEnterpriseDeclarationView(OrganizationContextMixin, APIView):
    required_roles = {OrganizationRole.OWNER, OrganizationRole.ADMIN}

    def post(self, request, product_id):
        # Resolve inside the current tenant first so the API never discloses a
        # cross-organization product. The domain service locks the same row before
        # it mutates any fact.
        get_object_or_404(
            Product.objects.only("id").filter(organization=request.organization),
            id=product_id,
        )
        serializer = EnterpriseDeclarationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        def create():
            try:
                result = create_enterprise_declaration(
                    organization=request.organization,
                    product_id=product_id,
                    actor=request.user,
                    declaration=serializer.validated_data,
                    trace_id=getattr(request, "trace_id", ""),
                )
            except EnterpriseDeclarationValidationError as error:
                raise ValidationError({"enterprise_declaration": str(error)}) from error
            except EnterpriseDeclarationError as error:
                if str(error) == "PRODUCT_NOT_FOUND":
                    raise NotFound() from error
                raise ValidationError({"enterprise_declaration": str(error)}) from error
            return Response(result, status=status.HTTP_201_CREATED)

        return idempotent_create(request, create, organization=request.organization)
