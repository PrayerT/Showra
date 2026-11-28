import json

from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.generics import RetrieveUpdateAPIView
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView

from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe

from .identity import (
    IdentityRegistrationConflict,
    local_personal_agent_identity,
    register_personal_agent_identity,
    valid_service_signature,
)
from .models import (
    AuditLog,
    Notification,
    NotificationReadReceipt,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from .serializers import (
    AuditLogSerializer,
    EmailTokenObtainPairSerializer,
    MeSerializer,
    NotificationSerializer,
    OrganizationMemberSerializer,
    OrganizationMemberWriteSerializer,
    OrganizationSerializer,
    PersonalAgentIdentityVerifySerializer,
    PersonalAgentRegistrationSerializer,
)

User = get_user_model()

ONBOARDING_STEPS = (
    ("company_profile", "/settings"),
    ("product", "/products"),
    ("page", "/pages/new"),
    ("test_inquiry", "/inquiries"),
)
ONBOARDING_STATUSES = {"PENDING", "COMPLETED", "SKIPPED"}


def _onboarding_actual_state(organization):
    from domains.inquiries.models import Inquiry, InquiryStatus
    from domains.pages.models import SharePage
    from domains.products.models import Product, SourceType

    contact = (
        organization.contact_settings if isinstance(organization.contact_settings, dict) else {}
    )
    company_profile = bool(organization.brand_name.strip()) and any(
        str(contact.get(key, "")).strip()
        for key in ("sales_email", "email", "phone", "whatsapp", "website")
    )
    has_real_product = False
    products = Product.objects.filter(organization=organization).prefetch_related("attributes")
    for product in products:
        if (product.commercial_terms or {}).get("_demo_data") is True:
            continue
        confirmed_name = (
            isinstance(product.name, dict)
            and product.name.get("confirmation_status") == "confirmed"
            and bool(str(product.name.get("value") or "").strip())
        )
        evidence_backed = bool(product.capture_session_id) or any(
            attribute.source_type == SourceType.IMPORTED for attribute in product.attributes.all()
        )
        if product.status == "ACTIVE" or (confirmed_name and evidence_backed):
            has_real_product = True
            break
    return {
        "company_profile": company_profile,
        "product": has_real_product,
        "page": SharePage.objects.filter(
            organization=organization,
            published_at__isnull=False,
        ).exists(),
        "test_inquiry": Inquiry.objects.filter(organization=organization)
        .exclude(status=InquiryStatus.SPAM)
        .exists(),
    }


def _onboarding_payload(organization):
    business_defaults = (
        organization.business_defaults if isinstance(organization.business_defaults, dict) else {}
    )
    onboarding = business_defaults.get("onboarding", {})
    stored_steps = onboarding.get("steps", {}) if isinstance(onboarding, dict) else {}
    actual = _onboarding_actual_state(organization)
    steps = []
    for key, resume_url in ONBOARDING_STEPS:
        stored = stored_steps.get(key, {}) if isinstance(stored_steps, dict) else {}
        stored_status = stored.get("status", "PENDING") if isinstance(stored, dict) else "PENDING"
        if stored_status not in ONBOARDING_STATUSES:
            stored_status = "PENDING"
        effective_status = (
            "COMPLETED" if actual[key] else "SKIPPED" if stored_status == "SKIPPED" else "PENDING"
        )
        steps.append(
            {
                "key": key,
                "actual_completed": actual[key],
                "status": effective_status,
                "stored_status": stored_status,
                "completed_at": stored.get("completed_at") if isinstance(stored, dict) else None,
                "skipped_at": stored.get("skipped_at") if isinstance(stored, dict) else None,
                "resume_url": resume_url,
                "can_mark_completed": actual[key],
                "can_skip": True,
            }
        )
    next_step = next((step for step in steps if step["status"] == "PENDING"), None)
    return {
        "steps": steps,
        "completed_steps": sum(step["status"] != "PENDING" for step in steps),
        "total_steps": len(steps),
        "is_complete": next_step is None,
        "next_step": next_step["key"] if next_step else None,
        "resume_url": next_step["resume_url"] if next_step else None,
        "updated_at": onboarding.get("updated_at") if isinstance(onboarding, dict) else None,
    }


class OnboardingView(OrganizationContextMixin, APIView):
    required_roles_by_method = {
        "PATCH": {OrganizationRole.OWNER, OrganizationRole.ADMIN},
    }

    def get(self, request):
        return Response(_onboarding_payload(request.organization))

    @transaction.atomic
    def patch(self, request):
        step = str(request.data.get("step", "")).strip()
        status_value = str(request.data.get("status", "")).strip().upper()
        step_keys = {key for key, _ in ONBOARDING_STEPS}
        if step not in step_keys:
            raise ValidationError({"step": "不支持的开业步骤。"})
        if status_value not in ONBOARDING_STATUSES:
            raise ValidationError({"status": "状态必须是 PENDING、COMPLETED 或 SKIPPED。"})
        organization = Organization.objects.select_for_update().get(id=request.organization.id)
        actual = _onboarding_actual_state(organization)
        if status_value == "COMPLETED" and not actual[step]:
            raise ValidationError(
                {"status": "该步骤尚未由真实业务数据完成，不能手动伪造完成状态。"}
            )
        business_defaults = dict(organization.business_defaults or {})
        onboarding = dict(business_defaults.get("onboarding", {}) or {})
        steps = dict(onboarding.get("steps", {}) or {})
        now = timezone.now()
        if status_value == "PENDING":
            steps.pop(step, None)
        else:
            steps[step] = {
                "status": status_value,
                "completed_at": now.isoformat() if status_value == "COMPLETED" else None,
                "skipped_at": now.isoformat() if status_value == "SKIPPED" else None,
                "updated_by": request.user.id,
            }
        onboarding.update(
            {
                "steps": steps,
                "updated_at": now.isoformat(),
                "updated_by": request.user.id,
            }
        )
        business_defaults["onboarding"] = onboarding
        organization.business_defaults = business_defaults
        organization.save(update_fields=["business_defaults", "updated_at"])
        AuditLog.objects.create(
            organization=organization,
            actor=request.user,
            action="onboarding.step_updated",
            entity_type="Organization",
            entity_id=organization.id,
            after=json_safe(
                {"step": step, "status": status_value, "actual_completed": actual[step]}
            ),
        )
        return Response(_onboarding_payload(organization))


class EmailLoginView(TokenObtainPairView):
    serializer_class = EmailTokenObtainPairSerializer


class PersonalAgentRegistrationView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = PersonalAgentRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user, organization = register_personal_agent_identity(
                email=serializer.validated_data["email"],
                password=serializer.validated_data["password"],
                company_name=serializer.validated_data["company_name"],
                first_name=serializer.validated_data.get("first_name", ""),
                last_name=serializer.validated_data.get("last_name", ""),
            )
        except IdentityRegistrationConflict as error:
            return Response(
                {
                    "code": "identity_email_taken",
                    "message": "该邮箱已经注册，请直接登录。",
                    "details": {"email": [str(error)]},
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            {
                "provider": "personal_agent",
                "subject": str(user.id),
                "email": user.email,
                "organization": {
                    "id": str(organization.id),
                    "name": organization.name,
                    "slug": organization.slug,
                    "role": "owner",
                },
                "sender_status": "RESERVED",
                "authorization_status": "PENDING",
            },
            status=status.HTTP_201_CREATED,
        )


class PersonalAgentIdentityVerifyView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        try:
            raw_body = request.body.decode("utf-8")
        except UnicodeDecodeError:
            return Response(
                {"message": "invalidIdentityRequest"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not valid_service_signature(request.headers, raw_body):
            return Response(
                {"message": "identityServiceUnauthorized"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError:
            return Response(
                {"message": "invalidIdentityRequest"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = PersonalAgentIdentityVerifySerializer(data=payload)
        if not serializer.is_valid():
            return Response(
                {"message": "invalidIdentityRequest", "details": serializer.errors},
                status=status.HTTP_400_BAD_REQUEST,
            )
        identity = local_personal_agent_identity(
            serializer.validated_data["email"], serializer.validated_data["password"]
        )
        if identity is None:
            return Response(
                {"message": "invalidCredentials"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        return Response(
            {
                "provider": identity.provider,
                "subject": identity.subject,
                "email": identity.email,
                "firstName": identity.first_name,
                "lastName": identity.last_name,
                "emailVerified": False,
                "organizations": [
                    {
                        "id": str(item.id),
                        "name": item.name,
                        "slug": item.slug,
                        "role": item.role,
                    }
                    for item in identity.organizations
                ],
            }
        )


class MeView(APIView):
    def get(self, request):
        return Response(MeSerializer(request.user).data)


class OrganizationListCreateView(APIView):
    def get(self, request):
        organizations = Organization.objects.filter(
            organizationmember__user=request.user,
            organizationmember__is_active=True,
        ).order_by("name")
        return Response(OrganizationSerializer(organizations, many=True).data)

    def post(self, request):
        def create() -> Response:
            serializer = OrganizationSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            with transaction.atomic():
                organization = serializer.save()
                OrganizationMember.objects.create(
                    organization=organization,
                    user=request.user,
                    role=OrganizationRole.OWNER,
                )
                AuditLog.objects.create(
                    organization=organization,
                    actor=request.user,
                    action="organization.created",
                    entity_type="Organization",
                    entity_id=organization.id,
                    after=json_safe(OrganizationSerializer(organization).data),
                )
            return Response(
                OrganizationSerializer(organization).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=None)


class OrganizationDetailView(OrganizationContextMixin, RetrieveUpdateAPIView):
    serializer_class = OrganizationSerializer
    required_roles_by_method = {
        "PATCH": {OrganizationRole.OWNER, OrganizationRole.ADMIN},
        "PUT": {OrganizationRole.OWNER, OrganizationRole.ADMIN},
    }

    def get_object(self):
        organization = self.request.organization
        if str(organization.id) != str(self.kwargs["pk"]):
            from rest_framework.exceptions import NotFound

            raise NotFound()
        return organization

    def perform_update(self, serializer):
        before = json_safe(OrganizationSerializer(self.request.organization).data)
        organization = serializer.save()
        AuditLog.objects.create(
            organization=organization,
            actor=self.request.user,
            action="organization.updated",
            entity_type="Organization",
            entity_id=organization.id,
            before=before,
            after=json_safe(OrganizationSerializer(organization).data),
        )


class OrganizationMemberListCreateView(OrganizationContextMixin, APIView):
    required_roles = {OrganizationRole.OWNER, OrganizationRole.ADMIN}

    @staticmethod
    def _require_path_organization(request, pk):
        if str(request.organization.id) != str(pk):
            raise NotFound()

    def get(self, request, pk):
        self._require_path_organization(request, pk)
        members = OrganizationMember.objects.select_related("user").filter(
            organization=request.organization
        )
        return Response(OrganizationMemberSerializer(members, many=True).data)

    def post(self, request, pk):
        self._require_path_organization(request, pk)

        def create():
            serializer = OrganizationMemberWriteSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            user, _ = User.objects.get_or_create(
                email=serializer.validated_data["email"].lower(),
                defaults={"username": serializer.validated_data["email"].lower()},
            )
            member, created = OrganizationMember.objects.update_or_create(
                organization=request.organization,
                user=user,
                defaults={"role": serializer.validated_data["role"], "is_active": True},
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="member.invited" if created else "member.updated",
                entity_type="OrganizationMember",
                entity_id=member.id,
                after=json_safe(OrganizationMemberSerializer(member).data),
            )
            return Response(
                OrganizationMemberSerializer(member).data,
                status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
            )

        return idempotent_create(request, create, organization=request.organization)


class OrganizationMemberDetailView(OrganizationContextMixin, APIView):
    required_roles = {OrganizationRole.OWNER, OrganizationRole.ADMIN}

    @staticmethod
    def _require_path_organization(request, pk):
        if str(request.organization.id) != str(pk):
            raise NotFound()

    def patch(self, request, pk, member_id):
        self._require_path_organization(request, pk)
        member = get_object_or_404(
            OrganizationMember, id=member_id, organization=request.organization
        )
        serializer = OrganizationMemberWriteSerializer(
            data={"email": member.user.email, **request.data}, partial=True
        )
        serializer.is_valid(raise_exception=True)
        if "role" in serializer.validated_data:
            member.role = serializer.validated_data["role"]
        if "is_active" in request.data:
            member.is_active = bool(request.data["is_active"])
        member.save(update_fields=["role", "is_active", "updated_at"])
        return Response(OrganizationMemberSerializer(member).data)

    def delete(self, request, pk, member_id):
        self._require_path_organization(request, pk)
        member = get_object_or_404(
            OrganizationMember, id=member_id, organization=request.organization
        )
        if member.user_id == request.user.id:
            raise PermissionDenied("不能移除当前登录成员。")
        member.is_active = False
        member.save(update_fields=["is_active", "updated_at"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class AuditLogListView(OrganizationContextMixin, APIView):
    required_roles = {OrganizationRole.OWNER, OrganizationRole.ADMIN}

    def get(self, request):
        logs = (
            AuditLog.objects.select_related("actor")
            .filter(organization=request.organization)
            .order_by("-created_at")[:200]
        )
        return Response(AuditLogSerializer(logs, many=True).data)


class NotificationListView(OrganizationContextMixin, APIView):
    required_roles = {
        OrganizationRole.OWNER,
        OrganizationRole.ADMIN,
        OrganizationRole.SALES,
    }

    def get(self, request):
        notifications = (
            Notification.objects.filter(organization=request.organization)
            .filter(models.Q(user__isnull=True) | models.Q(user=request.user))
            .prefetch_related(
                models.Prefetch(
                    "read_receipts",
                    queryset=NotificationReadReceipt.objects.filter(user=request.user),
                )
            )
        )
        return Response(
            NotificationSerializer(
                notifications.order_by("-created_at")[:100],
                many=True,
                context={"request": request},
            ).data
        )


class NotificationReadView(OrganizationContextMixin, APIView):
    required_roles = {
        OrganizationRole.OWNER,
        OrganizationRole.ADMIN,
        OrganizationRole.SALES,
    }

    def post(self, request, notification_id):
        notification = get_object_or_404(
            Notification,
            id=notification_id,
            organization=request.organization,
        )
        if notification.user_id not in {None, request.user.id}:
            raise PermissionDenied()
        receipt, _ = NotificationReadReceipt.objects.update_or_create(
            organization=request.organization,
            notification=notification,
            user=request.user,
            defaults={"read_at": timezone.now()},
        )
        notification._prefetched_objects_cache = {"read_receipts": [receipt]}
        return Response(NotificationSerializer(notification, context={"request": request}).data)
