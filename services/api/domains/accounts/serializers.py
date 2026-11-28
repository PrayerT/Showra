from django.contrib.auth import get_user_model
from django.utils.text import slugify
from rest_framework import serializers
from rest_framework_simplejwt.tokens import RefreshToken

from .identity import (
    PROVIDER,
    IdentityConflict,
    IdentityProviderUnavailable,
    identity_provider_enabled,
    project_identity,
    verify_credentials,
)
from .models import (
    AuditLog,
    ExternalIdentity,
    Notification,
    Organization,
    OrganizationMember,
)

User = get_user_model()


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = [
            "id",
            "name",
            "slug",
            "brand_name",
            "default_language",
            "default_currency",
            "description",
            "brand_settings",
            "contact_settings",
            "business_defaults",
            "notification_preferences",
            "privacy_settings",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_slug(self, value: str) -> str:
        normalized = slugify(value)
        if not normalized:
            raise serializers.ValidationError("slug 必须包含可用于 URL 的字符。")
        return normalized


class OrganizationMemberSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(source="user.email", read_only=True)

    class Meta:
        model = OrganizationMember
        fields = ["id", "user_id", "email", "role", "is_active", "created_at"]


class MeSerializer(serializers.ModelSerializer):
    organizations = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "email", "organizations"]

    def get_organizations(self, user):
        memberships = OrganizationMember.objects.select_related("organization").filter(
            user=user, is_active=True
        )
        return [
            {
                "id": str(membership.organization_id),
                "name": membership.organization.name,
                "slug": membership.organization.slug,
                "role": membership.role,
            }
            for membership in memberships
        ]


class OrganizationMemberWriteSerializer(serializers.Serializer):
    email = serializers.EmailField()
    role = serializers.ChoiceField(choices=OrganizationMember._meta.get_field("role").choices)


class AuditLogSerializer(serializers.ModelSerializer):
    actor_email = serializers.EmailField(source="actor.email", read_only=True, allow_null=True)

    class Meta:
        model = AuditLog
        exclude = ["organization"]


class NotificationSerializer(serializers.ModelSerializer):
    read_at = serializers.SerializerMethodField()

    class Meta:
        model = Notification
        exclude = ["organization", "user"]

    def get_read_at(self, notification):
        request = self.context.get("request")
        if request is None:
            return None
        receipt = next(
            (item for item in notification.read_receipts.all() if item.user_id == request.user.id),
            None,
        )
        return receipt.read_at if receipt else None


class EmailTokenObtainPairSerializer(serializers.Serializer):
    email = serializers.EmailField(required=False)
    username = serializers.CharField(required=False)
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        email = attrs.get("email", "").strip()
        username = attrs.get("username", "").strip()
        if not email and not username:
            raise serializers.ValidationError("请输入邮箱或用户名。")
        user = (
            User.objects.filter(email__iexact=email).first()
            if email
            else User.objects.filter(username=username).first()
        )
        linked = bool(
            user and ExternalIdentity.objects.filter(user=user, provider=PROVIDER).exists()
        )
        if identity_provider_enabled() and email:
            try:
                identity = verify_credentials(email, attrs["password"])
            except IdentityProviderUnavailable:
                if linked:
                    raise
                identity = None
            if identity is not None:
                try:
                    user = project_identity(identity, attrs["password"])
                except IdentityConflict as error:
                    raise serializers.ValidationError("邮箱或密码不正确。") from error
        if user is None or not user.is_active:
            raise serializers.ValidationError("邮箱或密码不正确。")
        if not ExternalIdentity.objects.filter(
            user=user, provider=PROVIDER
        ).exists() and not user.check_password(attrs["password"]):
            raise serializers.ValidationError("邮箱或密码不正确。")
        refresh = RefreshToken.for_user(user)
        return {"refresh": str(refresh), "access": str(refresh.access_token)}


class PersonalAgentRegistrationSerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, min_length=12, max_length=128)
    company_name = serializers.CharField(max_length=255)
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)

    def validate_company_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("企业名称不能为空。")
        return value

    def validate_password(self, value):
        if not any(character.isupper() for character in value) or not any(
            character.isdigit() for character in value
        ):
            raise serializers.ValidationError("密码至少 12 位，并包含大写字母和数字。")
        return value


class PersonalAgentIdentityVerifySerializer(serializers.Serializer):
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(write_only=True, min_length=1, max_length=128)
