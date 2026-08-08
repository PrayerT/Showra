import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.products.catalog_portfolio import (
    canonical_json_bytes,
    ensure_catalog_product_snapshot,
)
from domains.products.models import (
    CatalogProductSnapshot,
    Evidence,
    EvidenceType,
    Product,
    ProductStatus,
)

User = get_user_model()


def _fact(value):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


def _declaration_payload():
    as_of = timezone.now() - timedelta(minutes=1)
    return {
        "allowed_regions": ["CN-JS", "DE"],
        "moq": 1000,
        "lead_time_days": 30,
        "application_scope": ["电动工具传动件的前期工程评估"],
        "engineering_boundary": ["材料、尺寸与公差需依据客户图纸进行技术确认"],
        "available_capacity": {
            "quantity": 5000,
            "unit": "PCS",
            "period": "MONTH",
            "as_of": as_of.isoformat(),
            "valid_until": (as_of + timedelta(days=30)).isoformat(),
        },
        "certification_claim_policy": "NO_CLAIM",
        "cta_capabilities": ["DRAWING_UPLOAD", "TECHNICAL_CONFIRMATION"],
        "price_claim_allowed": False,
        "delivery_commitment_allowed": False,
    }


@pytest.fixture
def declaration_context(db):
    owner = User.objects.create_user(username="enterprise-declaration-owner")
    organization = Organization.objects.create(
        name="Enterprise Declaration Factory",
        slug="enterprise-declaration-factory",
    )
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="QUALITY",
        status=ProductStatus.ACTIVE,
        name=_fact("粉末冶金齿轮"),
        model_number=_fact("PM-G-001"),
        description=_fact("用于经工程验证的工业传动场景。"),
    )
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return {
        "owner": owner,
        "organization": organization,
        "product": product,
        "client": client,
        "headers": headers,
    }


@pytest.mark.django_db
def test_owner_declaration_creates_traceable_evidence_snapshot_and_audit(declaration_context):
    context = declaration_context
    before = timezone.now() - timedelta(seconds=2)
    response = context["client"].post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        _declaration_payload(),
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-001",
        **context["headers"],
    )
    after = timezone.now() + timedelta(seconds=2)

    assert response.status_code == 201
    evidence = Evidence.objects.get(id=response.data["evidence_id"])
    assert evidence.organization == context["organization"]
    assert evidence.product == context["product"]
    assert evidence.type == EvidenceType.USER_DECLARATION
    assert evidence.created_by == "USER"
    assert evidence.source_asset_id is None
    assert evidence.model_run_id is None
    declaration = json.loads(evidence.raw_text)
    assert evidence.raw_text == canonical_json_bytes(declaration).decode("utf-8")
    assert declaration["catalog_product_id"] == str(context["product"].id)
    assert "declared_by_user_id" not in declaration
    assert declaration["certification_claim_policy"] == "NO_CLAIM"
    assert declaration["price_claim_allowed"] is False
    assert declaration["delivery_commitment_allowed"] is False
    assert declaration["final_technical_fit_claim_allowed"] is False
    assert declaration["lead_time_semantics"] == "PLANNING_BOUNDARY_NOT_ORDER_COMMITMENT"
    declared_at = datetime.fromisoformat(declaration["declared_at"].replace("Z", "+00:00"))
    assert before <= declared_at <= after
    assert evidence.created_at == declared_at

    context["product"].refresh_from_db()
    terms = context["product"].commercial_terms
    assert terms["allowed_regions"] == ["CN-JS", "DE"]
    assert terms["moq"] == 1000
    assert terms["lead_time_days"] == 30
    assert {"allowed_regions", "moq", "lead_time_days"}.issubset(terms["_confirmed_fields"])
    for field_name in ("allowed_regions", "moq", "lead_time_days"):
        assert terms["_fact_metadata"][field_name]["evidence_ids"] == [str(evidence.id)]
        assert terms["_fact_metadata"][field_name]["source_type"] == "declared"
    assert terms["_fact_metadata"]["lead_time_days"]["non_binding"] is True

    snapshot = CatalogProductSnapshot.objects.get(id=response.data["snapshot"]["id"])
    frozen_evidence = next(
        item for item in snapshot.evidence_bundle if item["evidence_id"] == str(evidence.id)
    )
    assert frozen_evidence["content_hash"] == response.data["evidence_content_hash"]
    assert response.data["snapshot"]["content_hash"] == f"sha256:{snapshot.content_hash}"
    assert response.data["snapshot"]["version"] == snapshot.snapshot_version
    assert snapshot.content["commercial_constraints"] == {
        "allowed_regions": ["CN-JS", "DE"],
        "constraints_known": True,
        "lead_time_days": 30,
        "moq": 1000,
    }
    assert (
        AuditLog.objects.filter(
            organization=context["organization"],
            action="product.enterprise_declaration_created",
            entity_type="Evidence",
            entity_id=evidence.id,
        ).count()
        == 1
    )

    unchanged, created, event = ensure_catalog_product_snapshot(product_id=context["product"].id)
    assert unchanged.id == snapshot.id
    assert created is False
    assert event is None


@pytest.mark.django_db
def test_declaration_idempotency_replays_without_duplicate_evidence_or_snapshot(
    declaration_context,
):
    context = declaration_context
    payload = _declaration_payload()
    url = reverse("product-enterprise-declaration", args=[context["product"].id])
    first = context["client"].post(
        url,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-replay",
        **context["headers"],
    )
    replay = context["client"].post(
        url,
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-replay",
        **context["headers"],
    )
    changed_payload = deepcopy(payload)
    changed_payload["moq"] = 2000
    conflict = context["client"].post(
        url,
        changed_payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-replay",
        **context["headers"],
    )

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == first.data
    assert conflict.status_code == 409
    assert Evidence.objects.filter(product=context["product"]).count() == 1
    assert CatalogProductSnapshot.objects.filter(product=context["product"]).count() == 1
    assert AuditLog.objects.filter(action="product.enterprise_declaration_created").count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("forged_field", ["actor_id", "evidence_id", "model_run_id"])
def test_declaration_rejects_client_forged_provenance_fields(
    declaration_context,
    forged_field,
):
    context = declaration_context
    payload = _declaration_payload()
    payload[forged_field] = "forged"

    response = context["client"].post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"enterprise-declaration-forged-{forged_field}",
        **context["headers"],
    )

    assert response.status_code == 400
    assert Evidence.objects.filter(product=context["product"]).count() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mutation", "value"),
    [
        ("price_claim_allowed", True),
        ("delivery_commitment_allowed", True),
        ("certification_claim_policy", "IATF_CLAIM"),
        ("application_scope", ["报价 10 元即可供货"]),
        ("engineering_boundary", ["保证适配所有客户图纸"]),
        ("allowed_regions", ["CN-JS", "CN-JS"]),
        ("cta_capabilities", ["DRAWING_UPLOAD", "DRAWING_UPLOAD"]),
    ],
)
def test_declaration_fails_closed_for_claims_and_duplicate_boundaries(
    declaration_context,
    mutation,
    value,
):
    context = declaration_context
    payload = _declaration_payload()
    payload[mutation] = value

    response = context["client"].post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY=f"enterprise-declaration-block-{mutation}",
        **context["headers"],
    )

    assert response.status_code == 400
    assert Evidence.objects.filter(product=context["product"]).count() == 0


@pytest.mark.django_db
def test_declaration_rejects_invalid_capacity_window(declaration_context):
    context = declaration_context
    payload = _declaration_payload()
    as_of = timezone.now() - timedelta(minutes=1)
    payload["available_capacity"]["as_of"] = as_of.isoformat()
    payload["available_capacity"]["valid_until"] = (as_of + timedelta(days=91)).isoformat()

    response = context["client"].post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-invalid-capacity",
        **context["headers"],
    )

    assert response.status_code == 400
    assert Evidence.objects.filter(product=context["product"]).count() == 0


@pytest.mark.django_db
def test_declaration_is_owner_admin_only_and_cross_tenant_product_is_404(
    declaration_context,
):
    context = declaration_context
    editor = User.objects.create_user(username="enterprise-declaration-editor")
    OrganizationMember.objects.create(
        organization=context["organization"],
        user=editor,
        role=OrganizationRole.EDITOR,
    )
    editor_client = APIClient()
    editor_client.force_authenticate(editor)
    forbidden = editor_client.post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        _declaration_payload(),
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-editor",
        **context["headers"],
    )
    assert forbidden.status_code == 403

    other_organization = Organization.objects.create(
        name="Other Declaration Factory",
        slug="other-declaration-factory",
    )
    OrganizationMember.objects.create(
        organization=other_organization,
        user=context["owner"],
        role=OrganizationRole.OWNER,
    )
    hidden = context["client"].post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        _declaration_payload(),
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-cross-tenant",
        HTTP_X_ORGANIZATION_ID=str(other_organization.id),
    )
    assert hidden.status_code == 404
    assert Evidence.objects.filter(product=context["product"]).count() == 0


@pytest.mark.django_db
def test_admin_can_create_declaration(declaration_context):
    context = declaration_context
    admin = User.objects.create_user(username="enterprise-declaration-admin")
    OrganizationMember.objects.create(
        organization=context["organization"],
        user=admin,
        role=OrganizationRole.ADMIN,
    )
    client = APIClient()
    client.force_authenticate(admin)

    response = client.post(
        reverse("product-enterprise-declaration", args=[context["product"].id]),
        _declaration_payload(),
        format="json",
        HTTP_IDEMPOTENCY_KEY="enterprise-declaration-admin",
        **context["headers"],
    )

    assert response.status_code == 201
    assert Evidence.objects.get(id=response.data["evidence_id"]).created_by == "USER"


@pytest.mark.django_db
def test_declaration_rolls_back_evidence_product_and_audit_when_snapshot_fails(
    declaration_context,
    monkeypatch,
):
    context = declaration_context
    before_terms = deepcopy(context["product"].commercial_terms)

    def fail_snapshot(*, product_id):
        raise RuntimeError(f"snapshot failed for {product_id}")

    monkeypatch.setattr(
        "domains.products.enterprise_declarations.ensure_catalog_product_snapshot",
        fail_snapshot,
    )
    with pytest.raises(RuntimeError, match="snapshot failed"):
        context["client"].post(
            reverse("product-enterprise-declaration", args=[context["product"].id]),
            _declaration_payload(),
            format="json",
            HTTP_IDEMPOTENCY_KEY="enterprise-declaration-rollback",
            **context["headers"],
        )

    context["product"].refresh_from_db()
    assert context["product"].commercial_terms == before_terms
    assert Evidence.objects.filter(product=context["product"]).count() == 0
    assert CatalogProductSnapshot.objects.filter(product=context["product"]).count() == 0
    assert AuditLog.objects.filter(action="product.enterprise_declaration_created").count() == 0
