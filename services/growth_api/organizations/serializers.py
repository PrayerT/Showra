from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from .models import Membership, Organization, OrganizationType


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ["id", "name", "slug", "type", "status", "created_at", "updated_at"]
        read_only_fields = ["id", "status", "created_at", "updated_at"]


class OrganizationCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    slug = serializers.SlugField(
        max_length=120,
        validators=[UniqueValidator(queryset=Organization.objects.all())],
    )
    type = serializers.ChoiceField(
        choices=[(OrganizationType.SUPPLIER, OrganizationType.SUPPLIER.label)]
    )


class MembershipSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = Membership
        fields = ["id", "organization_id", "user_id", "email", "role", "is_active"]
        read_only_fields = fields
