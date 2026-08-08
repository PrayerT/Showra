import hashlib

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import APIException, NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import OrganizationRole
from domains.ai.models import GenerationJob
from domains.ai.serializers import GenerationJobSerializer
from domains.ai.types import LogicalTask
from domains.common.api import OrganizationContextMixin, idempotent_create

from .models import Product, ProductPromotionProfile, ProductPromotionProfileStatus
from .promotion_profile_serializers import (
    ProductPromotionProfileSerializer,
    PromotionProfileBatchConfirmSerializer,
    PromotionProfileBatchGenerateSerializer,
    PromotionProfileBatchPublishSerializer,
    PromotionProfileConfirmSerializer,
    PromotionProfileDraftSerializer,
    PromotionProfileGenerateSerializer,
    PromotionProfileReasonSerializer,
    PublishedPromotionProfileSummarySerializer,
)
from .promotion_profile_tasks import process_promotion_profile_draft
from .promotion_profiles import (
    PromotionProfileConflict,
    PromotionProfileValidationError,
    confirm_profile,
    create_profile_draft,
    publish_profile,
    submit_profile,
    withdraw_profile,
)

PROFILE_AUTHOR_ROLES = {
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.EDITOR,
}
PROFILE_CONFIRM_ROLES = {OrganizationRole.OWNER, OrganizationRole.ADMIN}
PROFILE_INTERNAL_READ_ROLES = PROFILE_AUTHOR_ROLES


class PromotionProfileAPIConflict(APIException):
    status_code = 409
    default_code = "PROMOTION_PROFILE_CONFLICT"
    default_detail = "推广档案状态或固定来源已经变化。"


def _translate_domain_error(error):
    if isinstance(error, PromotionProfileConflict):
        raise PromotionProfileAPIConflict(str(error)) from error
    if isinstance(error, PromotionProfileValidationError):
        raise ValidationError({"promotion_profile": str(error)}) from error
    raise error


def _product(organization, product_id):
    return get_object_or_404(Product, organization=organization, id=product_id)


def _profile(organization, product_id, profile_id):
    return get_object_or_404(
        ProductPromotionProfile.objects.select_related(
            "source_catalog_snapshot",
            "published_catalog_snapshot",
        ).prefetch_related("outbound_claims"),
        organization=organization,
        product_id=product_id,
        id=profile_id,
    )


def _lock_batch_profiles(*, organization, items):
    """Lock a bounded batch in one global product/profile order.

    Product rows are acquired first because the single-profile domain services use
    the same order.  A generic 404 deliberately hides whether a missing pair lives
    in another tenant or does not exist at all.
    """

    product_ids = sorted({item["product_id"] for item in items}, key=str)
    locked_product_ids = list(
        Product.objects.select_for_update()
        .filter(organization=organization, id__in=product_ids)
        .order_by("id")
        .values_list("id", flat=True)
    )
    if locked_product_ids != product_ids:
        raise NotFound()

    profile_ids = [item["profile_id"] for item in items]
    profiles = list(
        ProductPromotionProfile.objects.select_for_update(of=("self",))
        .filter(organization=organization, id__in=profile_ids)
        .order_by("product_id", "id")
    )
    expected_pairs = {(item["product_id"], item["profile_id"]) for item in items}
    actual_pairs = {(profile.product_id, profile.id) for profile in profiles}
    if actual_pairs != expected_pairs:
        raise NotFound()
    return profiles


def _batch_profiles_for_response(*, organization, profile_ids):
    return list(
        ProductPromotionProfile.objects.filter(
            organization=organization,
            id__in=profile_ids,
        )
        .select_related("source_catalog_snapshot", "published_catalog_snapshot")
        .prefetch_related("outbound_claims")
        .order_by("product_id", "id")
    )


def _serialize_for_role(request, profile, *, many=False):
    if request.organization_membership.role in PROFILE_INTERNAL_READ_ROLES:
        serializer = ProductPromotionProfileSerializer(profile, many=many)
    else:
        serializer = PublishedPromotionProfileSummarySerializer(profile, many=many)
    return serializer.data


class ProductPromotionProfileListCreateView(OrganizationContextMixin, APIView):
    required_roles_by_method = {"POST": PROFILE_AUTHOR_ROLES}

    def get(self, request, product_id):
        _product(request.organization, product_id)
        profiles = (
            ProductPromotionProfile.objects.filter(
                organization=request.organization,
                product_id=product_id,
            )
            .prefetch_related("outbound_claims")
            .order_by("-version")
        )
        if request.organization_membership.role not in PROFILE_INTERNAL_READ_ROLES:
            profiles = profiles.filter(status=ProductPromotionProfileStatus.PUBLISHED)
        return Response(_serialize_for_role(request, profiles, many=True))

    def post(self, request, product_id):
        product = _product(request.organization, product_id)
        serializer = PromotionProfileDraftSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        def create():
            try:
                profile = create_profile_draft(
                    organization=request.organization,
                    product_id=product.id,
                    draft_document=data["draft_document"],
                    claims=data["claims"],
                    actor=request.user,
                    generation_job_id=data.get("generation_job_id"),
                    model_run_id=data.get("model_run_id"),
                    prompt_version=data.get("prompt_version", ""),
                    idempotency_key=request.headers.get("Idempotency-Key", "").strip(),
                )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            return Response(
                ProductPromotionProfileSerializer(profile).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


def _queue_generation_job(*, request, product, idempotency_key):
    job = GenerationJob.objects.create(
        organization=request.organization,
        logical_task=LogicalTask.PROMOTION_PROFILE_DRAFT.value,
        idempotency_key=idempotency_key,
        input_payload={
            "product_id": str(product.id),
            "actor_id": request.user.id,
            "trigger": "promotion_profile_generation",
            "review_required": True,
            "auto_confirm": False,
            "auto_publish": False,
        },
    )
    transaction.on_commit(lambda: process_promotion_profile_draft.delay(str(job.id)))
    return job


class ProductPromotionProfileGenerateView(OrganizationContextMixin, APIView):
    required_roles = PROFILE_AUTHOR_ROLES

    def post(self, request, product_id):
        product = _product(request.organization, product_id)
        serializer = PromotionProfileGenerateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        def create():
            job = _queue_generation_job(
                request=request,
                product=product,
                idempotency_key=request.headers["Idempotency-Key"],
            )
            return Response(
                GenerationJobSerializer(job).data,
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ProductPromotionProfileBatchGenerateView(OrganizationContextMixin, APIView):
    """Queue review-only AI drafts for a bounded product portfolio in one action."""

    required_roles = PROFILE_AUTHOR_ROLES

    def post(self, request):
        serializer = PromotionProfileBatchGenerateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        requested_ids = serializer.validated_data.get("product_ids")
        products = Product.objects.filter(
            organization=request.organization,
            status="ACTIVE",
        ).order_by("id")
        if requested_ids is not None:
            products = products.filter(id__in=requested_ids)
        products = list(products[:51])
        if len(products) > 50:
            raise ValidationError({"product_ids": "单次最多生成 50 个产品的推广草稿。"})
        if requested_ids is not None and len(products) != len(requested_ids):
            raise ValidationError({"product_ids": "包含不存在、未发布或无权访问的产品。"})
        if not products:
            raise ValidationError({"product_ids": "没有可生成推广草稿的已发布产品。"})

        def create():
            jobs = []
            request_key = request.headers["Idempotency-Key"]
            for product in products:
                derived_key = "promotion-profile:"
                derived_key += hashlib.sha256(f"{request_key}:{product.id}".encode()).hexdigest()
                jobs.append(
                    _queue_generation_job(
                        request=request,
                        product=product,
                        idempotency_key=derived_key,
                    )
                )
            return Response(
                {
                    "count": len(jobs),
                    "jobs": GenerationJobSerializer(jobs, many=True).data,
                    "review_required": True,
                    "auto_confirm": False,
                    "auto_publish": False,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ProductPromotionProfileBatchConfirmView(OrganizationContextMixin, APIView):
    """Enterprise-confirm up to 50 profiles without publishing any of them."""

    required_roles = PROFILE_CONFIRM_ROLES

    def post(self, request):
        serializer = PromotionProfileBatchConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = sorted(
            serializer.validated_data["items"],
            key=lambda item: (str(item["product_id"]), str(item["profile_id"])),
        )

        def confirm_batch():
            try:
                with transaction.atomic():
                    locked_profiles = _lock_batch_profiles(
                        organization=request.organization,
                        items=items,
                    )
                    statuses = {profile.id: profile.status for profile in locked_profiles}
                    for item in items:
                        current_status = statuses[item["profile_id"]]
                        if current_status == ProductPromotionProfileStatus.AI_DRAFT:
                            submit_profile(
                                organization=request.organization,
                                profile_id=item["profile_id"],
                                actor=request.user,
                            )
                        elif current_status != (ProductPromotionProfileStatus.PENDING_CONFIRMATION):
                            raise PromotionProfileConflict(
                                "批量确认仅接受 AI 草稿或待确认推广档案。"
                            )
                        confirm_profile(
                            organization=request.organization,
                            profile_id=item["profile_id"],
                            confirmed_document=item["confirmed_document"],
                            claim_decisions=item["claim_decisions"],
                            actor=request.user,
                        )
                    profiles = _batch_profiles_for_response(
                        organization=request.organization,
                        profile_ids=[item["profile_id"] for item in items],
                    )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            return Response(
                {
                    "count": len(profiles),
                    "profiles": ProductPromotionProfileSerializer(
                        profiles,
                        many=True,
                    ).data,
                    "auto_publish": False,
                }
            )

        return idempotent_create(
            request,
            confirm_batch,
            organization=request.organization,
        )


class ProductPromotionProfileBatchPublishView(OrganizationContextMixin, APIView):
    """Explicitly publish one already-confirmed profile per product."""

    required_roles = PROFILE_CONFIRM_ROLES

    def post(self, request):
        serializer = PromotionProfileBatchPublishSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        items = sorted(
            serializer.validated_data["items"],
            key=lambda item: (str(item["product_id"]), str(item["profile_id"])),
        )

        def publish_batch():
            try:
                with transaction.atomic():
                    locked_profiles = _lock_batch_profiles(
                        organization=request.organization,
                        items=items,
                    )
                    if any(
                        profile.status != ProductPromotionProfileStatus.CONFIRMED
                        for profile in locked_profiles
                    ):
                        raise PromotionProfileConflict("批量发布仅接受已确认且尚未发布的推广档案。")
                    for item in items:
                        publish_profile(
                            organization=request.organization,
                            profile_id=item["profile_id"],
                            actor=request.user,
                        )
                    profiles = _batch_profiles_for_response(
                        organization=request.organization,
                        profile_ids=[item["profile_id"] for item in items],
                    )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            return Response(
                {
                    "count": len(profiles),
                    "profiles": ProductPromotionProfileSerializer(
                        profiles,
                        many=True,
                    ).data,
                    "external_use_acknowledged": True,
                }
            )

        return idempotent_create(
            request,
            publish_batch,
            organization=request.organization,
        )


class ProductPromotionProfileDetailView(OrganizationContextMixin, APIView):
    def get(self, request, product_id, profile_id):
        _product(request.organization, product_id)
        profile = _profile(request.organization, product_id, profile_id)
        if (
            request.organization_membership.role not in PROFILE_INTERNAL_READ_ROLES
            and profile.status != ProductPromotionProfileStatus.PUBLISHED
        ):
            raise NotFound()
        return Response(_serialize_for_role(request, profile))


class ProductPromotionProfileSubmitView(OrganizationContextMixin, APIView):
    required_roles = PROFILE_AUTHOR_ROLES

    def post(self, request, product_id, profile_id):
        _product(request.organization, product_id)
        _profile(request.organization, product_id, profile_id)

        def submit():
            try:
                profile = submit_profile(
                    organization=request.organization,
                    profile_id=profile_id,
                    actor=request.user,
                )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            if str(profile.product_id) != str(product_id):
                raise NotFound()
            return Response(ProductPromotionProfileSerializer(profile).data)

        return idempotent_create(request, submit, organization=request.organization)


class ProductPromotionProfileConfirmView(OrganizationContextMixin, APIView):
    required_roles = PROFILE_CONFIRM_ROLES

    def post(self, request, product_id, profile_id):
        _product(request.organization, product_id)
        _profile(request.organization, product_id, profile_id)
        serializer = PromotionProfileConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        def confirm():
            try:
                profile = confirm_profile(
                    organization=request.organization,
                    profile_id=profile_id,
                    confirmed_document=data["confirmed_document"],
                    claim_decisions=data["claim_decisions"],
                    actor=request.user,
                )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            if str(profile.product_id) != str(product_id):
                raise NotFound()
            return Response(ProductPromotionProfileSerializer(profile).data)

        return idempotent_create(request, confirm, organization=request.organization)


class ProductPromotionProfilePublishView(OrganizationContextMixin, APIView):
    required_roles = PROFILE_CONFIRM_ROLES

    def post(self, request, product_id, profile_id):
        _product(request.organization, product_id)
        _profile(request.organization, product_id, profile_id)

        def publish():
            try:
                profile = publish_profile(
                    organization=request.organization,
                    profile_id=profile_id,
                    actor=request.user,
                )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            if str(profile.product_id) != str(product_id):
                raise NotFound()
            return Response(ProductPromotionProfileSerializer(profile).data)

        return idempotent_create(request, publish, organization=request.organization)


class ProductPromotionProfileWithdrawView(OrganizationContextMixin, APIView):
    required_roles = PROFILE_CONFIRM_ROLES

    def post(self, request, product_id, profile_id):
        _product(request.organization, product_id)
        _profile(request.organization, product_id, profile_id)
        serializer = PromotionProfileReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        def withdraw():
            try:
                profile = withdraw_profile(
                    organization=request.organization,
                    profile_id=profile_id,
                    actor=request.user,
                    reason=serializer.validated_data.get("reason", ""),
                )
            except (PromotionProfileConflict, PromotionProfileValidationError) as error:
                _translate_domain_error(error)
            if str(profile.product_id) != str(product_id):
                raise NotFound()
            return Response(ProductPromotionProfileSerializer(profile).data)

        return idempotent_create(request, withdraw, organization=request.organization)
