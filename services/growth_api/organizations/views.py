from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .permissions import OrganizationContextPermission
from .selectors import organizations_for_user
from .serializers import (
    MembershipSerializer,
    OrganizationCreateSerializer,
    OrganizationSerializer,
)
from .services import create_organization


class OrganizationListCreateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        organizations = organizations_for_user(request.user).order_by("name")
        return Response(OrganizationSerializer(organizations, many=True).data)

    def post(self, request):
        serializer = OrganizationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        organization = create_organization(
            actor=request.user,
            name=serializer.validated_data["name"],
            slug=serializer.validated_data["slug"],
            organization_type=serializer.validated_data["type"],
            request_id=request.request_id,
        )
        return Response(OrganizationSerializer(organization).data, status=status.HTTP_201_CREATED)


class OrganizationContextView(APIView):
    permission_classes = [IsAuthenticated, OrganizationContextPermission]

    def get(self, request):
        return Response(
            {
                "organization": OrganizationSerializer(request.organization).data,
                "membership": MembershipSerializer(request.organization_membership).data,
            }
        )
