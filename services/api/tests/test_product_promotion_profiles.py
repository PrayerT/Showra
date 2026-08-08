from copy import deepcopy
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset, AssetType
from domains.products.catalog_portfolio import (
    build_normalized_product_content,
    ensure_catalog_product_snapshot,
)
from domains.products.models import (
    CatalogProductEventOutbox,
    CatalogProductSnapshot,
    CatalogProductSnapshotHead,
    Category,
    Evidence,
    EvidenceType,
    OutboundClaim,
    OutboundClaimStatus,
    Product,
    ProductPromotionProfile,
    ProductPromotionProfileStatus,
    ProductStatus,
)
from domains.products.promotion_profiles import (
    PromotionProfileValidationError,
    current_product_truth_hash,
    published_profile_projection,
    submit_profile,
    withdraw_profile,
)

User = get_user_model()


def _fact(value, evidence_id):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": [str(evidence_id)],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


@pytest.fixture
def promotion_context(db):
    owner = User.objects.create_user(username="promotion-owner")
    editor = User.objects.create_user(username="promotion-editor")
    organization = Organization.objects.create(
        name="Promotion Factory",
        slug="promotion-factory",
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=editor,
        role=OrganizationRole.EDITOR,
    )
    category = Category.objects.create(
        organization=organization,
        key="powder-metallurgy-gears",
        display_name="粉末冶金齿轮",
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        category=category,
        name={},
        model_number={},
        description={},
    )
    original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/original.jpg",
        public_visibility="PRIVATE",
        qa_status="PASSED",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/public.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        source_asset_id=original.id,
        raw_text=(
            "本企业生产 PM-G-100 粉末冶金齿轮；可按图评估，月可用产能 5000 件，"
            "最小起订量 1000 件，标准交期 30 天，可供江苏地区。"
        ),
        created_by="USER",
    )
    product.name = _fact("粉末冶金齿轮", evidence.id)
    product.model_number = _fact("PM-G-100", evidence.id)
    product.description = _fact("用于经技术确认的工业传动场景。", evidence.id)
    product.commercial_terms = {
        "allowed_regions": ["CN-JS"],
        "moq": 1000,
        "lead_time_days": 30,
        "_confirmed_fields": ["allowed_regions", "moq", "lead_time_days"],
        "_fact_metadata": {
            key: {
                "evidence_ids": [str(evidence.id)],
                "source_type": "declared",
            }
            for key in ("allowed_regions", "moq", "lead_time_days")
        },
    }
    product.save(
        update_fields=[
            "name",
            "model_number",
            "description",
            "commercial_terms",
            "updated_at",
        ]
    )
    source_snapshot, created, _ = ensure_catalog_product_snapshot(product_id=product.id)
    assert created is True
    evidence_object = source_snapshot.evidence_bundle[0]
    evidence_ref = {
        "evidence_id": str(evidence.id),
        "content_hash": evidence_object["content_hash"],
    }

    owner_client = APIClient()
    owner_client.force_authenticate(owner)
    editor_client = APIClient()
    editor_client.force_authenticate(editor)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return {
        "owner": owner,
        "editor": editor,
        "organization": organization,
        "category": category,
        "product": product,
        "evidence": evidence,
        "evidence_ref": evidence_ref,
        "owner_client": owner_client,
        "editor_client": editor_client,
        "headers": headers,
        "source_snapshot": source_snapshot,
    }


def _additional_product_context(
    context,
    *,
    suffix,
    organization=None,
    category=None,
    headers=None,
):
    organization = organization or context["organization"]
    category = category or context["category"]
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        category=category,
        name={},
        model_number={},
        description={},
    )
    original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/original-{suffix}.jpg",
        public_visibility="PRIVATE",
        qa_status="PASSED",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/products/{product.id}/public-{suffix}.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    evidence = Evidence.objects.create(
        organization=organization,
        product=product,
        type=EvidenceType.USER_DECLARATION,
        source_asset_id=original.id,
        raw_text=(
            f"本企业生产 PM-G-{suffix} 粉末冶金齿轮；可按图评估，"
            "月可用产能 5000 件，最小起订量 1000 件，标准交期 30 天，"
            "可供江苏地区。"
        ),
        created_by="USER",
    )
    product.name = _fact(f"粉末冶金齿轮 {suffix}", evidence.id)
    product.model_number = _fact(f"PM-G-{suffix}", evidence.id)
    product.description = _fact("用于经技术确认的工业传动场景。", evidence.id)
    product.commercial_terms = {
        "allowed_regions": ["CN-JS"],
        "moq": 1000,
        "lead_time_days": 30,
        "_confirmed_fields": ["allowed_regions", "moq", "lead_time_days"],
        "_fact_metadata": {
            key: {
                "evidence_ids": [str(evidence.id)],
                "source_type": "declared",
            }
            for key in ("allowed_regions", "moq", "lead_time_days")
        },
    }
    product.save(
        update_fields=[
            "name",
            "model_number",
            "description",
            "commercial_terms",
            "updated_at",
        ]
    )
    source_snapshot, created, _ = ensure_catalog_product_snapshot(product_id=product.id)
    assert created is True
    evidence_object = next(
        item
        for item in source_snapshot.evidence_bundle
        if str(item["evidence_id"]) == str(evidence.id)
    )
    derived_context = dict(context)
    derived_context.update(
        {
            "organization": organization,
            "category": category,
            "product": product,
            "evidence": evidence,
            "evidence_ref": {
                "evidence_id": str(evidence.id),
                "content_hash": evidence_object["content_hash"],
            },
            "headers": headers or {"HTTP_X_ORGANIZATION_ID": str(organization.id)},
            "source_snapshot": source_snapshot,
        }
    )
    return derived_context


def _draft_document(evidence_id):
    return {
        "applications": [
            {
                "key": "industrial_drive",
                "value": "可能用于需按图确认的工业传动场景",
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [str(evidence_id)],
            }
        ],
        "technical_constraints": [
            {
                "key": "final_fit_confirmation",
                "value": "建议验证图纸、公差和工况",
                "unit": None,
                "epistemic_type": "HYPOTHESIS",
                "evidence_ids": [str(evidence_id)],
            }
        ],
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
            "external_claim_allowed": False,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
    }


def _confirmed_document(evidence_id):
    now = timezone.now()
    return {
        "applications": [
            {
                "key": "industrial_drive",
                "value": "工业传动件按图评估",
                "unit": None,
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [str(evidence_id)],
            }
        ],
        "technical_constraints": [
            {
                "key": "final_fit_confirmation",
                "value": "REQUIRED",
                "unit": None,
                "epistemic_type": "VERIFIED_FACT",
                "evidence_ids": [str(evidence_id)],
            }
        ],
        "capacity_snapshot": {
            "status": "AVAILABLE",
            "quantity": 5000,
            "unit": "pieces",
            "period": "MONTH",
            "source_ref": f"evidence:{evidence_id}",
            "as_of": (now - timedelta(minutes=1)).isoformat(),
            "valid_until": (now + timedelta(days=30)).isoformat(),
        },
        "certification_snapshot": {
            "scope_known": True,
            "claim_policy": "NO_CLAIM",
            "external_claim_allowed": False,
        },
        "cta_capabilities": ["DRAWING_UPLOAD"],
    }


def _create_profile(context, *, key="promotion-create"):
    response = context["owner_client"].post(
        reverse("product-promotion-profile-list", args=[context["product"].id]),
        {
            "draft_document": _draft_document(context["evidence"].id),
            "claims": [
                {
                    "claim_key": "drawing_evaluation",
                    "claim_type": "CAPABILITY",
                    "language": "zh-CN",
                    "draft_text": "可能支持按图评估，待企业确认。",
                    "evidence_refs": [context["evidence_ref"]],
                }
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
        **context["headers"],
    )
    assert response.status_code == 201, response.data
    return response


def _submit_created_profile(context, created, *, key):
    response = context["owner_client"].post(
        reverse(
            "product-promotion-profile-submit",
            args=[context["product"].id, created.data["id"]],
        ),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
        **context["headers"],
    )
    assert response.status_code == 200, response.data
    return response


def _batch_confirm_item(context, created, *, document=None):
    return {
        "product_id": str(context["product"].id),
        "profile_id": created.data["id"],
        "confirmed_document": document or _confirmed_document(context["evidence"].id),
        "claim_decisions": [
            {
                "claim_id": created.data["claims"][0]["id"],
                "decision": "APPROVE",
                "confirmed_text": "支持按图进行技术评估。",
            }
        ],
    }


def _publish_profile(context, *, key_prefix):
    created = _create_profile(context, key=f"{key_prefix}-create")
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]
    requests = [
        (
            "product-promotion-profile-submit",
            {},
            f"{key_prefix}-submit",
        ),
        (
            "product-promotion-profile-confirm",
            {
                "confirmed_document": _confirmed_document(context["evidence"].id),
                "claim_decisions": [
                    {
                        "claim_id": claim_id,
                        "decision": "APPROVE",
                        "confirmed_text": "支持按图进行技术评估。",
                    }
                ],
            },
            f"{key_prefix}-confirm",
        ),
        (
            "product-promotion-profile-publish",
            {},
            f"{key_prefix}-publish",
        ),
    ]
    response = None
    for route_name, payload, idempotency_key in requests:
        response = context["owner_client"].post(
            reverse(route_name, args=[context["product"].id, profile_id]),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY=idempotency_key,
            **context["headers"],
        )
        assert response.status_code == 200, response.data
    return ProductPromotionProfile.objects.get(id=profile_id), response


@pytest.mark.django_db
def test_profile_publish_projects_to_immutable_v1_and_withdraws_fail_closed(
    promotion_context,
):
    context = promotion_context
    created = _create_profile(context)
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]
    assert created.data["status"] == ProductPromotionProfileStatus.AI_DRAFT

    submitted = context["owner_client"].post(
        reverse(
            "product-promotion-profile-submit",
            args=[context["product"].id, profile_id],
        ),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-submit",
        **context["headers"],
    )
    assert submitted.status_code == 200, submitted.data
    assert submitted.data["status"] == ProductPromotionProfileStatus.PENDING_CONFIRMATION

    confirmed = context["owner_client"].post(
        reverse(
            "product-promotion-profile-confirm",
            args=[context["product"].id, profile_id],
        ),
        {
            "confirmed_document": _confirmed_document(context["evidence"].id),
            "claim_decisions": [
                {
                    "claim_id": claim_id,
                    "decision": "APPROVE",
                    "confirmed_text": "支持按图进行技术评估。",
                }
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-confirm",
        **context["headers"],
    )
    assert confirmed.status_code == 200, confirmed.data
    assert confirmed.data["status"] == ProductPromotionProfileStatus.CONFIRMED

    published = context["owner_client"].post(
        reverse(
            "product-promotion-profile-publish",
            args=[context["product"].id, profile_id],
        ),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-publish",
        **context["headers"],
    )
    assert published.status_code == 200, published.data
    assert published.data["status"] == ProductPromotionProfileStatus.PUBLISHED
    assert {item["status"] for item in published.data["claims"]} == {OutboundClaimStatus.PUBLISHED}
    published_snapshot_id = published.data["published_catalog_snapshot_id"]
    assert published_snapshot_id

    profile = ProductPromotionProfile.objects.get(id=profile_id)
    snapshot = profile.published_catalog_snapshot
    assert snapshot.content["approved_claims"] == [
        {
            "claim_id": claim_id,
            "key": "drawing_evaluation",
            "text": "支持按图进行技术评估。",
            "evidence_ids": [str(context["evidence"].id)],
            "approval_scope": "OUTBOUND",
        }
    ]
    assert snapshot.content["applications"][0]["epistemic_type"] == "VERIFIED_FACT"
    assert snapshot.content["capacity_snapshot"]["status"] == "AVAILABLE"
    assert snapshot.content["cta_capabilities"] == ["DRAWING_UPLOAD"]

    withdrawn = context["owner_client"].post(
        reverse(
            "product-promotion-profile-withdraw",
            args=[context["product"].id, profile_id],
        ),
        {"reason": "产能信息需要重新确认"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-withdraw",
        **context["headers"],
    )
    assert withdrawn.status_code == 200, withdrawn.data
    assert withdrawn.data["status"] == ProductPromotionProfileStatus.WITHDRAWN
    context["product"].refresh_from_db()
    current_snapshot, was_created, _ = ensure_catalog_product_snapshot(
        product_id=context["product"].id
    )
    assert was_created is False
    assert current_snapshot.id != snapshot.id
    assert current_snapshot.content["approved_claims"] == []
    assert current_snapshot.content["capacity_snapshot"] == {"status": "UNKNOWN"}
    # Historical publication is immutable and remains auditable.
    snapshot.refresh_from_db()
    assert snapshot.content["approved_claims"][0]["claim_id"] == claim_id


@pytest.mark.django_db
def test_editor_can_submit_but_cannot_confirm_or_publish(promotion_context):
    context = promotion_context
    created = _create_profile(context, key="promotion-create-for-editor")
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]

    submitted = context["editor_client"].post(
        reverse(
            "product-promotion-profile-submit",
            args=[context["product"].id, profile_id],
        ),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-editor-submit",
        **context["headers"],
    )
    assert submitted.status_code == 200

    forbidden = context["editor_client"].post(
        reverse(
            "product-promotion-profile-confirm",
            args=[context["product"].id, profile_id],
        ),
        {
            "confirmed_document": _confirmed_document(context["evidence"].id),
            "claim_decisions": [
                {
                    "claim_id": claim_id,
                    "decision": "APPROVE",
                    "confirmed_text": "支持按图进行技术评估。",
                }
            ],
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-editor-confirm",
        **context["headers"],
    )
    assert forbidden.status_code == 403


@pytest.mark.django_db
def test_batch_confirm_is_explicit_and_never_auto_publishes(promotion_context):
    contexts = [
        promotion_context,
        _additional_product_context(promotion_context, suffix="BATCH-CONFIRM"),
    ]
    created_by_product = {}
    for index, context in enumerate(contexts):
        created = _create_profile(context, key=f"batch-confirm-create-{index}")
        created_by_product[str(context["product"].id)] = created

    items = [
        _batch_confirm_item(context, created_by_product[str(context["product"].id)])
        for context in contexts
    ]
    response = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {"items": items},
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-confirm-explicit",
        **promotion_context["headers"],
    )

    assert response.status_code == 200, response.data
    assert response.data["count"] == 2
    assert response.data["auto_publish"] is False
    assert {item["status"] for item in response.data["profiles"]} == {
        ProductPromotionProfileStatus.CONFIRMED
    }
    assert all(item["published_catalog_snapshot_id"] is None for item in response.data["profiles"])


@pytest.mark.django_db
def test_batch_confirm_partial_failure_rolls_back_every_profile(promotion_context):
    contexts = sorted(
        [
            promotion_context,
            _additional_product_context(promotion_context, suffix="BATCH-ROLLBACK"),
        ],
        key=lambda context: str(context["product"].id),
    )
    created = []
    for index, context in enumerate(contexts):
        profile = _create_profile(context, key=f"batch-rollback-create-{index}")
        created.append(profile)

    invalid_document = deepcopy(_confirmed_document(contexts[1]["evidence"].id))
    invalid_document["cta_capabilities"] = ["UNSAFE_AUTO_QUOTE"]
    response = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {
            "items": [
                _batch_confirm_item(contexts[0], created[0]),
                _batch_confirm_item(
                    contexts[1],
                    created[1],
                    document=invalid_document,
                ),
            ]
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-confirm-rollback",
        **promotion_context["headers"],
    )

    assert response.status_code == 400, response.data
    assert set(
        ProductPromotionProfile.objects.filter(
            id__in=[profile.data["id"] for profile in created]
        ).values_list("status", flat=True)
    ) == {ProductPromotionProfileStatus.AI_DRAFT}


@pytest.mark.django_db
def test_batch_review_endpoints_forbid_editor(promotion_context):
    context = promotion_context
    created = _create_profile(context, key="batch-editor-create")
    _submit_created_profile(context, created, key="batch-editor-submit")
    item = _batch_confirm_item(context, created)

    confirm_response = context["editor_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {"items": [item]},
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-editor-confirm",
        **context["headers"],
    )
    publish_response = context["editor_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": [
                {
                    "product_id": str(context["product"].id),
                    "profile_id": created.data["id"],
                }
            ],
            "acknowledge_external_use": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-editor-publish",
        **context["headers"],
    )

    assert confirm_response.status_code == 403
    assert publish_response.status_code == 403


@pytest.mark.django_db
def test_batch_publish_requires_acknowledgement_and_confirmed_state(
    promotion_context,
):
    context = promotion_context
    created = _create_profile(context, key="batch-publish-create")
    _submit_created_profile(context, created, key="batch-publish-submit")
    publish_items = [
        {
            "product_id": str(context["product"].id),
            "profile_id": created.data["id"],
        }
    ]
    not_confirmed = context["owner_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": publish_items,
            "acknowledge_external_use": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-publish-not-confirmed",
        **context["headers"],
    )
    assert not_confirmed.status_code == 409

    confirmed = context["owner_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {"items": [_batch_confirm_item(context, created)]},
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-publish-confirm",
        **context["headers"],
    )
    assert confirmed.status_code == 200, confirmed.data

    not_acknowledged = context["owner_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": publish_items,
            "acknowledge_external_use": False,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-publish-no-ack",
        **context["headers"],
    )
    assert not_acknowledged.status_code == 400
    profile = ProductPromotionProfile.objects.get(id=created.data["id"])
    assert profile.status == ProductPromotionProfileStatus.CONFIRMED
    assert profile.published_catalog_snapshot_id is None

    published = context["owner_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": publish_items,
            "acknowledge_external_use": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="batch-publish-acknowledged",
        **context["headers"],
    )
    assert published.status_code == 200, published.data
    assert published.data["external_use_acknowledged"] is True
    assert published.data["profiles"][0]["status"] == (ProductPromotionProfileStatus.PUBLISHED)
    assert published.data["profiles"][0]["published_catalog_snapshot_id"]


@pytest.mark.django_db
def test_batch_publish_partial_failure_rolls_back_all_publication(promotion_context):
    contexts = sorted(
        [
            promotion_context,
            _additional_product_context(promotion_context, suffix="PUBLISH-ROLLBACK"),
        ],
        key=lambda context: str(context["product"].id),
    )
    created = []
    for index, context in enumerate(contexts):
        profile = _create_profile(context, key=f"publish-rollback-create-{index}")
        _submit_created_profile(
            context,
            profile,
            key=f"publish-rollback-submit-{index}",
        )
        created.append(profile)
    confirmed = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {
            "items": [
                _batch_confirm_item(context, profile)
                for context, profile in zip(contexts, created, strict=True)
            ]
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="publish-rollback-confirm",
        **promotion_context["headers"],
    )
    assert confirmed.status_code == 200, confirmed.data

    contexts[1]["evidence"].raw_text = "第二个产品证据已变更，整批发布必须失败。"
    contexts[1]["evidence"].save(update_fields=["raw_text", "updated_at"])
    failed = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": [
                {
                    "product_id": str(context["product"].id),
                    "profile_id": profile.data["id"],
                }
                for context, profile in zip(contexts, created, strict=True)
            ],
            "acknowledge_external_use": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="publish-rollback-fail",
        **promotion_context["headers"],
    )

    assert failed.status_code == 409, failed.data
    profiles = ProductPromotionProfile.objects.filter(
        id__in=[profile.data["id"] for profile in created]
    )
    assert set(profiles.values_list("status", flat=True)) == {
        ProductPromotionProfileStatus.CONFIRMED
    }
    assert not profiles.exclude(published_catalog_snapshot_id=None).exists()


@pytest.mark.django_db
def test_batch_review_cross_tenant_pair_returns_generic_404(promotion_context):
    foreign_organization = Organization.objects.create(
        name="Foreign Promotion Factory",
        slug="foreign-promotion-factory",
    )
    OrganizationMember.objects.create(
        organization=foreign_organization,
        user=promotion_context["owner"],
        role=OrganizationRole.OWNER,
    )
    foreign_category = Category.objects.create(
        organization=foreign_organization,
        key="foreign-powder-metallurgy-gears",
        display_name="外部租户粉末冶金齿轮",
    )
    foreign_context = _additional_product_context(
        promotion_context,
        suffix="FOREIGN",
        organization=foreign_organization,
        category=foreign_category,
    )
    foreign_created = _create_profile(foreign_context, key="foreign-profile-create")
    _submit_created_profile(
        foreign_context,
        foreign_created,
        key="foreign-profile-submit",
    )

    response = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-confirm-batch"),
        {"items": [_batch_confirm_item(foreign_context, foreign_created)]},
        format="json",
        HTTP_IDEMPOTENCY_KEY="cross-tenant-batch-confirm",
        **promotion_context["headers"],
    )

    assert response.status_code == 404
    assert foreign_created.data["id"] not in str(response.data)
    assert str(foreign_organization.id) not in str(response.data)

    publish_response = promotion_context["owner_client"].post(
        reverse("product-promotion-profile-publish-batch"),
        {
            "items": [
                {
                    "product_id": str(foreign_context["product"].id),
                    "profile_id": foreign_created.data["id"],
                }
            ],
            "acknowledge_external_use": True,
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="cross-tenant-batch-publish",
        **promotion_context["headers"],
    )
    assert publish_response.status_code == 404
    assert foreign_created.data["id"] not in str(publish_response.data)
    assert str(foreign_organization.id) not in str(publish_response.data)


@pytest.mark.django_db
def test_evidence_hash_drift_blocks_publication(promotion_context):
    context = promotion_context
    created = _create_profile(context, key="promotion-create-stale")
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]
    for route_name, payload, key in [
        ("product-promotion-profile-submit", {}, "promotion-stale-submit"),
        (
            "product-promotion-profile-confirm",
            {
                "confirmed_document": _confirmed_document(context["evidence"].id),
                "claim_decisions": [
                    {
                        "claim_id": claim_id,
                        "decision": "APPROVE",
                        "confirmed_text": "支持按图进行技术评估。",
                    }
                ],
            },
            "promotion-stale-confirm",
        ),
    ]:
        response = context["owner_client"].post(
            reverse(route_name, args=[context["product"].id, profile_id]),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY=key,
            **context["headers"],
        )
        assert response.status_code == 200, response.data

    context["evidence"].raw_text = "证据已被修订，旧批准不得继续使用。"
    context["evidence"].save(update_fields=["raw_text", "updated_at"])
    ensure_catalog_product_snapshot(product_id=context["product"].id)

    blocked = context["owner_client"].post(
        reverse(
            "product-promotion-profile-publish",
            args=[context["product"].id, profile_id],
        ),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-stale-publish",
        **context["headers"],
    )
    assert blocked.status_code == 409, blocked.data
    assert ProductPromotionProfile.objects.get(id=profile_id).status != (
        ProductPromotionProfileStatus.PUBLISHED
    )


@pytest.mark.django_db
def test_explicit_empty_or_corrupt_current_evidence_fails_projection_closed(
    promotion_context,
):
    context = promotion_context
    profile, _ = _publish_profile(context, key_prefix="projection-evidence")
    original_truth_hash = profile.source_truth_hash

    assert published_profile_projection(context["product"], evidence_bundle=[]) is None
    corrupt_bundle = [dict(item) for item in profile.source_catalog_snapshot.evidence_bundle]
    corrupt_bundle[0]["raw_text"] = "tampered without updating content hash"
    assert (
        published_profile_projection(
            context["product"],
            evidence_bundle=corrupt_bundle,
        )
        is None
    )

    # A promotion publication changes the public ProductSnapshot but not the core
    # truth hash to which enterprise confirmation was bound.
    assert current_product_truth_hash(context["product"]) == original_truth_hash


@pytest.mark.django_db
def test_deleting_last_evidence_before_head_refresh_removes_promotion_projection(
    promotion_context,
):
    context = promotion_context
    _publish_profile(context, key_prefix="delete-last-evidence")

    context["evidence"].delete()
    content, evidence_bundle = build_normalized_product_content(context["product"])

    assert evidence_bundle == []
    assert content["approved_claims"] == []
    assert content["applications"] == []
    assert content["capacity_snapshot"] == {"status": "UNKNOWN"}


@pytest.mark.django_db
def test_ai_cannot_submit_or_withdraw_enterprise_controlled_profile(promotion_context):
    context = promotion_context
    created = _create_profile(context, key="actor-none-submit")
    with pytest.raises(PromotionProfileValidationError):
        submit_profile(
            organization=context["organization"],
            profile_id=created.data["id"],
            actor=None,
        )

    profile, _ = _publish_profile(context, key_prefix="actor-none-withdraw")
    with pytest.raises(PromotionProfileValidationError):
        withdraw_profile(
            organization=context["organization"],
            profile_id=profile.id,
            actor=None,
            reason="AI must not withdraw",
        )


@pytest.mark.django_db(transaction=True)
def test_postgres_guards_reject_direct_lineage_mutation_and_delete(promotion_context):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger contract")
    context = promotion_context
    created = _create_profile(context, key="promotion-postgres-guard")
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]

    with pytest.raises(DatabaseError), transaction.atomic():
        ProductPromotionProfile.objects.filter(id=profile_id).update(draft_document={})
    with pytest.raises(DatabaseError), transaction.atomic():
        ProductPromotionProfile.objects.filter(id=profile_id).delete()

    from domains.products.models import OutboundClaim

    with pytest.raises(DatabaseError), transaction.atomic():
        OutboundClaim.objects.filter(id=claim_id).update(draft_text="tampered")
    with pytest.raises(DatabaseError), transaction.atomic():
        OutboundClaim.objects.filter(id=claim_id).delete()


@pytest.mark.django_db(transaction=True)
def test_postgres_catalog_snapshot_head_and_outbox_integrity_guards(promotion_context):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger contract")
    context = promotion_context
    snapshot = context["source_snapshot"]
    head = CatalogProductSnapshotHead.objects.get(product=context["product"])
    event = CatalogProductEventOutbox.objects.get(snapshot=snapshot)

    with pytest.raises(DatabaseError), transaction.atomic():
        CatalogProductSnapshot.objects.filter(id=snapshot.id).update(content={})
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM products_catalogproductsnapshot WHERE id = %s",
            [snapshot.id],
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        CatalogProductSnapshotHead.objects.filter(id=head.id).update(
            snapshot_version=head.snapshot_version + 1
        )
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM products_catalogproductsnapshothead WHERE id = %s",
            [head.id],
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        CatalogProductEventOutbox.objects.filter(id=event.id).update(payload={})
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM products_catalogproducteventoutbox WHERE id = %s",
            [event.id],
        )

    # Delivery bookkeeping remains mutable without opening the immutable event body.
    CatalogProductEventOutbox.objects.filter(id=event.id).update(
        status="FAILED",
        attempt_count=1,
        available_at=timezone.now(),
        last_error_code="temporary_failure",
    )

    # A real material change still appends a snapshot and atomically advances the head.
    Product.objects.filter(id=context["product"].id).update(
        description=_fact("用于需重新确认参数的工业传动场景。", context["evidence"].id)
    )
    next_snapshot, created, next_event = ensure_catalog_product_snapshot(
        product_id=context["product"].id
    )
    assert created is True
    assert next_event is not None
    assert next_snapshot.snapshot_version == snapshot.snapshot_version + 1
    head.refresh_from_db()
    assert head.snapshot_id == next_snapshot.id
    assert head.snapshot_version == next_snapshot.snapshot_version
    assert head.product_sequence == next_snapshot.product_sequence


@pytest.mark.django_db(transaction=True)
def test_postgres_promotion_state_and_audit_guards_allow_only_domain_path(
    promotion_context,
):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL trigger contract")
    context = promotion_context
    created = _create_profile(context, key="promotion-state-guard")
    profile_id = created.data["id"]
    claim_id = created.data["claims"][0]["id"]

    with pytest.raises(DatabaseError), transaction.atomic():
        ProductPromotionProfile.objects.filter(id=profile_id).update(status="PUBLISHED")
    with pytest.raises(DatabaseError), transaction.atomic():
        ProductPromotionProfile.objects.filter(id=profile_id).update(status="WITHDRAWN")
    with pytest.raises(DatabaseError), transaction.atomic():
        OutboundClaim.objects.filter(id=claim_id).update(status="PUBLISHED")
    with pytest.raises(DatabaseError), transaction.atomic():
        # AI_DRAFT -> PENDING is a legal edge, but submitted_at is mandatory.
        ProductPromotionProfile.objects.filter(id=profile_id).update(status="PENDING_CONFIRMATION")

    profile, _ = _publish_profile(context, key_prefix="promotion-legal-state-path")
    claim = profile.outbound_claims.get(status="PUBLISHED")
    with pytest.raises(DatabaseError), transaction.atomic():
        ProductPromotionProfile.objects.filter(id=profile.id).update(
            published_at=profile.published_at + timedelta(seconds=1)
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        OutboundClaim.objects.filter(id=claim.id).update(
            confirmed_at=claim.confirmed_at + timedelta(seconds=1)
        )

    withdrawn = context["owner_client"].post(
        reverse(
            "product-promotion-profile-withdraw",
            args=[context["product"].id, profile.id],
        ),
        {"reason": "数据库状态机合法撤回验证"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="promotion-legal-withdraw",
        **context["headers"],
    )
    assert withdrawn.status_code == 200, withdrawn.data
    assert withdrawn.data["status"] == ProductPromotionProfileStatus.WITHDRAWN
