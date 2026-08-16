import copy
import uuid
from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import (
    AuditLog,
    Notification,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from domains.analytics.models import BuyerSession, TrackingEvent
from domains.assets.models import Asset, AssetType
from domains.pages.growth_pages import GROWTH_PAGE_CONFIGURATION_KEY
from domains.pages.models import ShareLink, SharePage
from domains.products.catalog_auth import (
    CATALOG_GROWTH_PAGE_WRITE_SCOPE,
    CATALOG_PORTFOLIO_READ_SCOPE,
    issue_catalog_service_token,
)
from domains.products.catalog_portfolio import (
    normalized_content_hash,
    prefixed_content_hash,
    snapshot_contract_document,
)
from domains.products.models import (
    CatalogProductSnapshot,
    CatalogPublicationStatus,
    Product,
    ProductStatus,
)

User = get_user_model()
SERVICE_SIGNING_KEY = "catalog-growth-page-signing-key-0123456789abcdef"


@pytest.fixture(autouse=True)
def catalog_service_settings(settings):
    settings.SHOWRA_CATALOG_SERVICE_SIGNING_KEY = SERVICE_SIGNING_KEY
    settings.SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS = 300


def _fact(value):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": [],
        "confidence": 1,
        "confirmation_status": "confirmed",
    }


def _service_client(organization, *, scopes=(CATALOG_GROWTH_PAGE_WRITE_SCOPE,)):
    client = APIClient()
    token = issue_catalog_service_token(
        organization_id=organization.id,
        scopes=scopes,
    )
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


def _snapshot_for_growth_page(
    organization,
    *,
    suffix="001",
    cta_capabilities=("DRAWING_UPLOAD",),
):
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=_fact(f"粉末冶金齿轮 {suffix}"),
        model_number=_fact(f"PM-G-{suffix}"),
        description=_fact("这段当前 Product 描述未经本页面批准，不得对外投影。"),
        selling_points=["未经本页面批准的实时卖点"],
        certifications=["UNAPPROVED-CERT"],
        commercial_terms={
            "price": "99.00",
            "currency": "CNY",
            "moq": 1000,
            "_confirmed_fields": ["price", "currency", "moq", "selling_points", "certifications"],
        },
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/{suffix}/original.jpg",
        public_visibility="PRIVATE",
        qa_status="PASSED",
    )
    public_asset = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.WHITE_BACKGROUND,
        generated=True,
        mime_type="image/jpeg",
        storage_key=f"org/{organization.id}/{suffix}/public.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
        width=1600,
        height=1600,
    )
    first_evidence_id = str(uuid.uuid4())
    second_evidence_id = str(uuid.uuid4())
    evidence_bundle = []
    for evidence_id, raw_text in (
        (first_evidence_id, "供应商确认支持按图进行技术评估。"),
        (second_evidence_id, "供应商确认支持小批量试制评估。"),
    ):
        material = {
            "evidence_id": evidence_id,
            "evidence_type": "USER_DECLARATION",
            "source_asset_id": None,
            "raw_text": raw_text,
        }
        evidence_bundle.append({**material, "content_hash": prefixed_content_hash(material)})
    selected_claim_id = str(uuid.uuid4())
    unselected_claim_id = str(uuid.uuid4())
    content = {
        "contract_version": "1.0",
        "catalog_organization_id": str(organization.id),
        "catalog_product_id": str(product.id),
        "publication_status": CatalogPublicationStatus.PUBLISHED,
        "product_name": f"粉末冶金齿轮 {suffix}",
        "model_number": f"PM-G-{suffix}",
        "category": "powder-metallurgy-gears",
        "facts": [],
        "approved_claims": [
            {
                "claim_id": selected_claim_id,
                "key": "drawing_evaluation",
                "text": "支持按图进行技术评估。",
                "evidence_ids": [first_evidence_id],
                "approval_scope": "OUTBOUND",
            },
            {
                "claim_id": unselected_claim_id,
                "key": "pilot_production",
                "text": "支持小批量试制评估。",
                "evidence_ids": [second_evidence_id],
                "approval_scope": "OUTBOUND",
            },
        ],
        "applications": [],
        "technical_constraints": [],
        "commercial_constraints": {
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "constraints_known": True,
        },
        "capacity_snapshot": {"status": "UNKNOWN"},
        "certification_snapshot": {
            "certifications": [],
            "external_claim_allowed": False,
        },
        "asset_summary": {
            "public_qa_passed_image_count": 1,
            "original_image_count": 1,
            "page_payload_ready": True,
        },
        "cta_capabilities": list(cta_capabilities),
        "evidence_refs": [
            {
                "evidence_id": item["evidence_id"],
                "content_hash": item["content_hash"],
            }
            for item in evidence_bundle
        ],
    }
    snapshot_id = uuid.uuid4()
    created_at = timezone.now()
    document = snapshot_contract_document(
        snapshot_id=snapshot_id,
        snapshot_version=1,
        product_sequence=1,
        created_at=created_at,
        content=content,
    )
    snapshot = CatalogProductSnapshot.objects.create(
        id=snapshot_id,
        organization=organization,
        product=product,
        snapshot_version=1,
        product_sequence=1,
        publication_status=CatalogPublicationStatus.PUBLISHED,
        material_hash=normalized_content_hash(content),
        content_hash=normalized_content_hash(document),
        content=content,
        evidence_bundle=evidence_bundle,
        snapshot_created_at=created_at,
    )
    return {
        "product": product,
        "public_asset": public_asset,
        "snapshot": snapshot,
        "selected_claim_id": selected_claim_id,
        "unselected_claim_id": unselected_claim_id,
        "selected_evidence_id": first_evidence_id,
    }


def _create_payload(context, **overrides):
    payload = {
        "contract_version": "1.0",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "growth_organization_id": "growth-org-001",
        "journey_id": "journey-001",
        "campaign_id": "campaign-001",
        "product_snapshot_id": str(context["snapshot"].id),
        "template_version": "sintera-pm-dfm-v1",
        "approved_claim_refs": [context["selected_claim_id"]],
        "modules": [
            {
                "module_key": "customer-opening",
                "heading": "面向传动项目的按图评估",
                "body": "可能适配贵司的传动场景，建议先确认图纸、公差和工况。",
                "evidence_refs": [context["selected_claim_id"]],
            }
        ],
        "logical_operation_id": "page-operation-001",
        "action_version": 1,
        "recipient_name": "华东电动工具制造有限公司",
        "recipient_label": "技术采购团队",
        "language": "zh-CN",
        "expires_at": (timezone.now() + timedelta(days=14)).isoformat(),
    }
    payload.update(overrides)
    return payload


def _controlled_private_page_payload(context, **overrides):
    payload = {
        "contract_version": "2.0",
        "execution_mode": "LIVE",
        "scenario_id": None,
        "growth_organization_id": "growth-org-private-001",
        "subject_type": "CONTROLLED_PRIVATE_PAGE_CASE",
        "subject_id": str(uuid.uuid4()),
        "subject_version": 1,
        "subject_content_hash": prefixed_content_hash({"case": "private-001"}),
        "authority_ref": "controlled-private-page-authority:private001",
        "authority_hash": prefixed_content_hash({"authority": "private-001"}),
        "study_ref": str(uuid.uuid4()),
        "study_research_scope_hash": prefixed_content_hash({"study": "private-001"}),
        "qualification_supplement_ref": str(uuid.uuid4()),
        "qualification_supplement_hash": prefixed_content_hash({"supplement": "private-001"}),
        "content_plan_artifact_ref": f"agent-artifact:{uuid.uuid4()}",
        "content_plan_artifact_hash": prefixed_content_hash({"artifact": "private-001"}),
        "content_plan_application_ref": f"artifact-application:{uuid.uuid4()}",
        "content_plan_application_hash": prefixed_content_hash({"application": "private-001"}),
        "admission_class": "RESEARCH_REVIEW",
        "unknown_gate_codes": ["APPLICATION_TECHNICAL_FIT"],
        "review_intent": "DRAWING_REVIEW",
        "application_fit_gate_outcome": "UNKNOWN",
        "product_snapshot_id": str(context["snapshot"].id),
        "template_version": "sintera-pm-dfm-v1",
        "approved_claim_refs": [context["selected_claim_id"]],
        "modules": [
            {
                "module_key": "controlled-private-opening",
                "heading": "面向传动项目的内部预览",
                "body": (
                    "仅供内部研究；应用适配未知，需泵体、介质、图纸与寿命要求评审；"
                    "不表示真实买家资格或联系许可。"
                ),
                "evidence_refs": [context["selected_claim_id"]],
            }
        ],
        "logical_operation_id": "controlled-private-page-operation-001",
        "action_version": 1,
        "recipient_name": "华东电动工具制造有限公司",
        "recipient_label": "",
        "language": "zh-CN",
        "public_access": False,
        "delivery_authorization": "NONE",
        "buyer_label_authorization": "NONE",
        "customer_side_effects": False,
        "interaction_authorization": "NONE",
        "expires_at": (timezone.now() + timedelta(days=7)).isoformat(),
    }
    payload.update(overrides)
    return payload


def _create_page(client, context, *, key="growth-page-create", payload=None):
    return client.post(
        reverse("catalog-growth-page-create"),
        payload or _create_payload(context),
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def _operation_payload(context, **overrides):
    payload = {
        "catalog_organization_id": str(context["snapshot"].organization_id),
        "execution_mode": "LIVE",
    }
    payload.update(overrides)
    return payload


@pytest.mark.django_db
def test_growth_page_service_scope_tenant_isolation_and_idempotency():
    first_org = Organization.objects.create(name="First Factory", slug="growth-page-first")
    second_org = Organization.objects.create(name="Second Factory", slug="growth-page-second")
    context = _snapshot_for_growth_page(first_org)

    assert _create_page(APIClient(), context).status_code == 401
    read_client = _service_client(first_org, scopes=(CATALOG_PORTFOLIO_READ_SCOPE,))
    assert _create_page(read_client, context).status_code == 403
    hidden = _create_page(_service_client(second_org), context)
    assert hidden.status_code == 404

    client = _service_client(first_org)
    payload = _create_payload(context)
    created = _create_page(client, context, payload=payload)
    replay = _create_page(client, context, payload=payload)

    assert created.status_code == 201, created.data
    assert created.data["status"] == "GENERATED"
    assert created.data["provider_id"] == "showra-catalog-pages-v1"
    assert created.data["catalog_organization_id"] == str(first_org.id)
    assert created.data["execution_mode"] == "LIVE"
    assert created.data["public_access"] is False
    assert created.data["simulation"] is False
    assert created.data["controlled_preview_ref"].startswith("/s/")
    assert replay.status_code == 201
    assert replay["Idempotency-Replayed"] == "true"
    assert replay.data == created.data
    assert SharePage.objects.filter(organization=first_org).count() == 1
    assert ShareLink.objects.filter(organization=first_org).count() == 1

    changed = _create_page(
        client,
        context,
        payload={**payload, "recipient_name": "另一家企业"},
    )
    assert changed.status_code == 409
    assert changed.data["code"] == "idempotency_conflict"


@pytest.mark.django_db
def test_controlled_private_page_uses_explicit_case_subject_and_zero_effect_contract():
    organization = Organization.objects.create(
        name="Private Preview Factory",
        slug="controlled-private-page",
    )
    context = _snapshot_for_growth_page(organization)
    client = _service_client(organization)
    payload = _controlled_private_page_payload(context)

    created = _create_page(
        client,
        context,
        key="controlled-private-page-create",
        payload=payload,
    )

    assert created.status_code == 201, created.data
    assert created.data["execution_mode"] == "LIVE"
    assert created.data["subject_type"] == "CONTROLLED_PRIVATE_PAGE_CASE"
    assert created.data["subject_id"] == payload["subject_id"]
    assert created.data["subject_version"] == 1
    assert created.data["subject_content_hash"] == payload["subject_content_hash"]
    assert created.data["authority_hash"] == payload["authority_hash"]
    assert created.data["study_research_scope_hash"] == payload["study_research_scope_hash"]
    assert created.data["qualification_supplement_hash"] == payload["qualification_supplement_hash"]
    assert created.data["public_access"] is False
    assert created.data["delivery_authorization"] == "NONE"
    assert created.data["buyer_label_authorization"] == "NONE"
    assert created.data["customer_side_effects"] is False
    assert created.data["admission_class"] == "RESEARCH_REVIEW"
    assert created.data["unknown_gate_codes"] == ["APPLICATION_TECHNICAL_FIT"]
    assert created.data["review_intent"] == "DRAWING_REVIEW"
    assert created.data["application_fit_gate_outcome"] == "UNKNOWN"
    assert created.data["interaction_authorization"] == "NONE"
    assert created.data["simulation"] is False
    assert "journey_id" not in created.data

    page = SharePage.objects.get(id=created.data["page_version_id"])
    link = page.share_links.get()
    material = page.configuration[GROWTH_PAGE_CONFIGURATION_KEY]["version_material"]
    assert material["contract_version"] == "2.0"
    assert material["subject_id"] == payload["subject_id"]
    assert material["public_payload"]["configuration"]["page_variant"] == (
        "CONTROLLED_PRIVATE_PAGE_CASE_V1"
    )
    assert material["public_payload"]["configuration"]["review_intent"] == ("DRAWING_REVIEW")
    assert material["public_payload"]["configuration"]["admission_class"] == ("RESEARCH_REVIEW")
    assert material["public_payload"]["configuration"]["unknown_gate_codes"] == [
        "APPLICATION_TECHNICAL_FIT"
    ]
    assert (
        "泵体、介质、图纸与寿命要求"
        in material["public_payload"]["configuration"]["unknown_disclosure"]
    )
    assert "journey_id" not in material
    assert "campaign_id" not in material
    assert link.campaign == ""
    assert link.source == "DIRECT"
    assert page.public_slug is None
    assert page.tracking_level == "OFF"
    assert material["public_payload"]["tracking_level"] == "OFF"


@pytest.mark.django_db
def test_controlled_private_share_token_never_creates_tracking_or_buyer_signals():
    organization = Organization.objects.create(
        name="Private Zero Tracking Factory",
        slug="controlled-private-zero-tracking",
    )
    context = _snapshot_for_growth_page(organization)
    service = _service_client(organization)
    created = _create_page(
        service,
        context,
        key="controlled-private-zero-tracking-create",
        payload=_controlled_private_page_payload(context),
    )
    assert created.status_code == 201, created.data
    page = SharePage.objects.get(id=created.data["page_version_id"])
    link = page.share_links.get()
    published = service.post(
        reverse("catalog-growth-page-publish", args=[page.id]),
        _operation_payload(context),
        format="json",
    )
    assert published.status_code == 200, published.data

    # The signed page contract is the final fence even if the mutable column drifts.
    SharePage.objects.filter(id=page.id).update(tracking_level="BASIC")
    response = APIClient().post(
        reverse("public-event-batch"),
        {
            "anonymous_id": "must-not-be-persisted",
            "share_token": link.token,
            "events": [
                {
                    "event_id": str(uuid.uuid4()),
                    "event_type": "page_view",
                    "page_id": str(page.id),
                    "occurred_at": timezone.now().isoformat(),
                }
            ],
        },
        format="json",
    )

    assert response.status_code == 202
    assert response.data == {"accepted": 0, "tracking_level": "OFF"}
    assert BuyerSession.objects.filter(page=page).count() == 0
    assert TrackingEvent.objects.filter(page=page).count() == 0
    assert Notification.objects.filter(organization=organization).count() == 0


@pytest.mark.django_db
def test_evidence_review_exposes_exact_three_unknowns_without_interaction() -> None:
    organization = Organization.objects.create(
        name="Evidence Review Factory",
        slug="controlled-evidence-review",
    )
    context = _snapshot_for_growth_page(organization)
    client = _service_client(organization)
    payload = _controlled_private_page_payload(
        context,
        admission_class="EVIDENCE_REVIEW",
        unknown_gate_codes=[
            "ACCOUNT_TYPE",
            "APPLICATION_TECHNICAL_FIT",
            "EXCLUSION",
        ],
    )

    created = _create_page(
        client,
        context,
        key="controlled-evidence-review-create",
        payload=payload,
    )

    assert created.status_code == 201, created.data
    assert created.data["admission_class"] == "EVIDENCE_REVIEW"
    assert created.data["unknown_gate_codes"] == [
        "ACCOUNT_TYPE",
        "APPLICATION_TECHNICAL_FIT",
        "EXCLUSION",
    ]
    page = SharePage.objects.get(id=created.data["page_version_id"])
    configuration = page.configuration[GROWTH_PAGE_CONFIGURATION_KEY]["version_material"][
        "public_payload"
    ]["configuration"]
    assert configuration["admission_class"] == "EVIDENCE_REVIEW"
    assert configuration["unknown_gate_codes"] == created.data["unknown_gate_codes"]
    assert "账户类型、应用技术适配与排除项均尚未核实" in configuration["unknown_disclosure"]
    assert configuration["interaction_authorization"] == "NONE"
    assert configuration["cta_label"] == "内部预览 · 不可发送"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("journey_id", "fake-journey"),
        ("campaign_id", "fake-campaign"),
        ("cta_intent", "SAMPLE_REQUEST"),
        ("public_access", True),
        ("delivery_authorization", "ACTIVE"),
        ("buyer_label_authorization", "ACTIVE_BUYER_SIGNAL"),
        ("customer_side_effects", True),
        ("interaction_authorization", "ACTIVE"),
        ("application_fit_gate_outcome", "PASS"),
    ),
)
def test_controlled_private_page_rejects_send_identity_or_authority_fields(field, value):
    organization = Organization.objects.create(
        name=f"Private Preview Reject {field}",
        slug=f"controlled-private-reject-{field.replace('_', '-')}",
    )
    context = _snapshot_for_growth_page(organization)

    response = _create_page(
        _service_client(organization),
        context,
        key=f"controlled-private-reject-{field}",
        payload=_controlled_private_page_payload(context, **{field: value}),
    )

    assert response.status_code == 400
    assert SharePage.objects.filter(organization=organization).count() == 0


@pytest.mark.django_db
def test_growth_page_sandbox_mode_lineage_survives_each_lifecycle_operation():
    organization = Organization.objects.create(
        name="Sandbox Factory",
        slug="growth-page-sandbox",
    )
    context = _snapshot_for_growth_page(organization)
    service = _service_client(organization)
    created = _create_page(
        service,
        context,
        key="sandbox-growth-page",
        payload=_create_payload(
            context,
            execution_mode="SANDBOX",
            scenario_id="controlled-sandbox-001",
        ),
    )

    assert created.status_code == 201, created.data
    assert created.data["catalog_organization_id"] == str(organization.id)
    assert created.data["execution_mode"] == "SANDBOX"
    assert created.data["simulation"] is True

    scope = _operation_payload(context, execution_mode="SANDBOX")
    published = service.post(
        reverse("catalog-growth-page-publish", args=[created.data["page_version_id"]]),
        scope,
        format="json",
    )
    validation = service.post(
        reverse("catalog-growth-page-validate", args=[created.data["page_version_id"]]),
        scope,
        format="json",
    )

    assert published.status_code == 200, published.data
    assert validation.status_code == 200, validation.data
    for response in (published, validation):
        assert response.data["catalog_organization_id"] == str(organization.id)
        assert response.data["execution_mode"] == "SANDBOX"
        assert response.data["simulation"] is True
        assert response.data["content_hash"] == created.data["content_hash"]
        assert response.data["controlled_preview_ref"] == created.data["controlled_preview_ref"]


@pytest.mark.django_db
def test_growth_page_projects_only_selected_claims_and_hides_internal_envelope():
    organization = Organization.objects.create(
        name="Sintera",
        slug="growth-page-projection",
        brand_name="Sintera PM",
    )
    owner = User.objects.create_user(username="growth-page-owner")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    context = _snapshot_for_growth_page(organization)
    created = _create_page(_service_client(organization), context)
    assert created.status_code == 201, created.data
    page = SharePage.objects.get(id=created.data["page_version_id"])

    envelope = page.configuration[GROWTH_PAGE_CONFIGURATION_KEY]
    material = envelope["version_material"]
    assert envelope["content_hash"] == prefixed_content_hash(material)
    product = material["public_payload"]["products"][0]
    public_configuration = material["public_payload"]["configuration"]
    assert public_configuration["page_variant"] == "GROWTH_PERSONALIZED_V1"
    assert public_configuration["template_version"] == "sintera-pm-dfm-v1"
    assert public_configuration["modules"] == _create_payload(context)["modules"]
    assert public_configuration["cta_label"] == "上传图纸进行技术确认"
    assert "cta_intent" not in material
    assert product["approved_claims"] == [context["snapshot"].content["approved_claims"][0]]
    assert product["description"]["value"] == "支持按图进行技术评估。"
    assert product["commercial_terms"] == {}
    assert product["certifications"] == []
    rendered = str(material)
    assert "支持小批量试制评估" not in rendered
    assert "未经本页面批准" not in rendered
    assert "UNAPPROVED-CERT" not in rendered
    assert "99.00" not in rendered

    user_client = APIClient()
    user_client.force_authenticate(owner)
    detail = user_client.get(
        reverse("share-page-detail", args=[page.id]),
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    assert detail.status_code == 200
    assert GROWTH_PAGE_CONFIGURATION_KEY not in detail.data["configuration"]
    assert "version_material" not in str(detail.data)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("cta_intent", "cta_capabilities", "language", "expected_label"),
    (
        ("TECHNICAL_REQUIREMENTS", (), "zh-CN", "提交技术需求"),
        ("DRAWING_REVIEW", ("DRAWING_UPLOAD",), "en", "Upload drawing for review"),
        ("SAMPLE_REQUEST", ("SAMPLE_REQUEST",), "zh-CN", "申请样品"),
    ),
)
def test_growth_page_explicit_cta_intent_is_capability_bound_and_frozen(
    cta_intent,
    cta_capabilities,
    language,
    expected_label,
):
    organization = Organization.objects.create(
        name=f"CTA Factory {cta_intent}",
        slug=f"growth-page-cta-{cta_intent.lower().replace('_', '-')}",
    )
    context = _snapshot_for_growth_page(
        organization,
        cta_capabilities=cta_capabilities,
    )
    response = _create_page(
        _service_client(organization),
        context,
        key=f"growth-page-{cta_intent.lower()}",
        payload=_create_payload(context, cta_intent=cta_intent, language=language),
    )

    assert response.status_code == 201, response.data
    page = SharePage.objects.get(id=response.data["page_version_id"])
    material = page.configuration[GROWTH_PAGE_CONFIGURATION_KEY]["version_material"]
    assert material["cta_intent"] == cta_intent
    assert material["public_payload"]["configuration"]["cta_label"] == expected_label


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("cta_intent", "cta_capabilities"),
    (
        ("DRAWING_REVIEW", ()),
        ("SAMPLE_REQUEST", ("DRAWING_UPLOAD",)),
    ),
)
def test_growth_page_explicit_cta_intent_without_capability_fails_closed(
    cta_intent,
    cta_capabilities,
):
    organization = Organization.objects.create(
        name=f"Blocked CTA Factory {cta_intent}",
        slug=f"growth-page-blocked-cta-{cta_intent.lower().replace('_', '-')}",
    )
    context = _snapshot_for_growth_page(
        organization,
        cta_capabilities=cta_capabilities,
    )
    response = _create_page(
        _service_client(organization),
        context,
        key=f"growth-page-blocked-{cta_intent.lower()}",
        payload=_create_payload(context, cta_intent=cta_intent),
    )

    assert response.status_code == 400
    assert "cta_intent" in response.data["details"]
    assert SharePage.objects.filter(organization=organization).count() == 0


@pytest.mark.django_db
def test_growth_page_rejects_unknown_cta_intent_before_materialization():
    organization = Organization.objects.create(
        name="Invalid CTA Factory",
        slug="growth-page-invalid-cta",
    )
    context = _snapshot_for_growth_page(organization)

    response = _create_page(
        _service_client(organization),
        context,
        key="growth-page-invalid-cta",
        payload=_create_payload(context, cta_intent="AUTO_QUOTE"),
    )

    assert response.status_code == 400
    assert "cta_intent" in response.data["details"]
    assert SharePage.objects.filter(organization=organization).count() == 0


@pytest.mark.django_db
def test_growth_page_claim_and_evidence_validation_fail_closed():
    organization = Organization.objects.create(name="Evidence Factory", slug="growth-page-evidence")
    context = _snapshot_for_growth_page(organization)
    client = _service_client(organization)

    unknown_claim = _create_page(
        client,
        context,
        key="unknown-claim",
        payload=_create_payload(context, approved_claim_refs=["not-approved"]),
    )
    assert unknown_claim.status_code == 400
    assert SharePage.objects.count() == 0

    invalid_module = copy.deepcopy(_create_payload(context))
    invalid_module["modules"][0]["evidence_refs"] = ["unapproved-evidence"]
    response = _create_page(
        client,
        context,
        key="unknown-evidence",
        payload=invalid_module,
    )
    assert response.status_code == 400
    assert SharePage.objects.count() == 0

    broken_bundle = copy.deepcopy(context["snapshot"].evidence_bundle)
    broken_bundle[0]["raw_text"] = "证据内容被篡改"
    CatalogProductSnapshot.objects.filter(id=context["snapshot"].id).update(
        evidence_bundle=broken_bundle
    )
    corrupted = _create_page(client, context, key="corrupt-evidence")
    assert corrupted.status_code == 500
    assert corrupted.data["code"] == "GROWTH_PAGE_INTEGRITY_ERROR"
    assert SharePage.objects.count() == 0


@pytest.mark.django_db
def test_growth_page_publish_public_views_are_frozen_then_disable():
    organization = Organization.objects.create(name="Lifecycle Factory", slug="growth-page-life")
    context = _snapshot_for_growth_page(organization)
    service = _service_client(organization)
    created = _create_page(service, context)
    page_id = created.data["page_version_id"]
    page = SharePage.objects.get(id=page_id)
    link = page.share_links.get()

    wrong_mode_publish = service.post(
        reverse("catalog-growth-page-publish", args=[page_id]),
        _operation_payload(context, execution_mode="SANDBOX"),
        format="json",
    )
    wrong_organization_validate = service.post(
        reverse("catalog-growth-page-validate", args=[page_id]),
        _operation_payload(context, catalog_organization_id=str(uuid.uuid4())),
        format="json",
    )
    page.refresh_from_db()
    assert wrong_mode_publish.status_code == 409
    assert wrong_mode_publish.data["code"] == "GROWTH_PAGE_SCOPE_MISMATCH"
    assert wrong_organization_validate.status_code == 409
    assert wrong_organization_validate.data["code"] == "GROWTH_PAGE_SCOPE_MISMATCH"
    assert page.status == "DRAFT"

    before_publish = service.post(
        reverse("catalog-growth-page-validate", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    assert before_publish.status_code == 200
    assert before_publish.data["status"] == "BLOCKED"
    assert before_publish.data["reason_codes"] == ["PAGE_NOT_PUBLISHED"]
    assert APIClient().get(reverse("public-targeted-page", args=[link.token])).status_code == 423

    published = service.post(
        reverse("catalog-growth-page-publish", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    published_again = service.post(
        reverse("catalog-growth-page-publish", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    assert published.status_code == 200
    assert published.data["status"] == "VALIDATING"
    assert published.data["catalog_organization_id"] == str(organization.id)
    assert published.data["execution_mode"] == "LIVE"
    assert published.data["simulation"] is False
    assert published_again.data == published.data
    assert AuditLog.objects.filter(action="growth_page.published", entity_id=page.id).count() == 1

    validation = service.post(
        reverse("catalog-growth-page-validate", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    assert validation.status_code == 200
    assert validation.data["status"] == "READY"
    assert validation.data["reachable"] is True
    assert validation.data["reason_codes"] == ["CONTROLLED_PAGE_READY"]
    assert validation.data["catalog_organization_id"] == str(organization.id)
    assert validation.data["execution_mode"] == "LIVE"
    assert validation.data["simulation"] is False
    assert validation.data["content_hash"] == created.data["content_hash"]
    assert validation.data["controlled_preview_ref"] == created.data["controlled_preview_ref"]

    public = APIClient()
    page_response = public.get(reverse("public-targeted-page", args=[link.token]))
    assert page_response.status_code == 200, page_response.data
    assert GROWTH_PAGE_CONFIGURATION_KEY not in page_response.data["configuration"]
    assert page_response.data["share_token"] == link.token
    assert page_response.data["recipient"]["name"] == "华东电动工具制造有限公司"
    before_product = page_response.data["products"][0]
    product_response = public.get(
        reverse("public-product", args=[page.id, context["product"].id]),
        {"share_token": link.token},
        HTTP_X_PAGE_ACCESS_TOKEN=page_response.data["access_token"],
    )
    assert product_response.status_code == 200
    assert product_response.data == before_product

    Product.objects.filter(id=context["product"].id).update(
        name=_fact("实时 Product 已改名"),
        description=_fact("实时 Product 已改写"),
        selling_points=["实时 Product 新卖点"],
        certifications=["NEW-CERT"],
        commercial_terms={
            "price": "1.00",
            "_confirmed_fields": ["price", "selling_points", "certifications"],
        },
    )
    after_page = public.get(reverse("public-targeted-page", args=[link.token]))
    assert after_page.status_code == 200
    assert after_page.data["products"][0] == before_product
    assert "实时 Product" not in str(after_page.data)
    assert "NEW-CERT" not in str(after_page.data)
    assert "1.00" not in str(after_page.data)

    wrong_mode_disable = service.post(
        reverse("catalog-growth-page-disable", args=[page_id]),
        {
            **_operation_payload(context, execution_mode="SANDBOX"),
            "reason": "错误模式不得停用",
        },
        format="json",
    )
    assert wrong_mode_disable.status_code == 409
    assert wrong_mode_disable.data["code"] == "GROWTH_PAGE_SCOPE_MISMATCH"
    assert public.get(reverse("public-targeted-page", args=[link.token])).status_code == 200

    disabled = service.post(
        reverse("catalog-growth-page-disable", args=[page_id]),
        {**_operation_payload(context), "reason": "Campaign 已停止"},
        format="json",
    )
    disabled_again = service.post(
        reverse("catalog-growth-page-disable", args=[page_id]),
        {**_operation_payload(context), "reason": "重试停用"},
        format="json",
    )
    assert disabled.status_code == 204
    assert disabled_again.status_code == 204
    assert AuditLog.objects.filter(action="growth_page.disabled", entity_id=page.id).count() == 1
    disabled_validation = service.post(
        reverse("catalog-growth-page-validate", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    assert disabled_validation.data["status"] == "DISABLED"
    assert disabled_validation.data["reachable"] is False
    assert public.get(reverse("public-targeted-page", args=[link.token])).status_code == 423


@pytest.mark.django_db
def test_growth_managed_page_rejects_ordinary_page_and_link_mutations():
    organization = Organization.objects.create(name="Protected Factory", slug="growth-page-protect")
    owner = User.objects.create_user(username="growth-page-protected-owner")
    OrganizationMember.objects.create(
        organization=organization,
        user=owner,
        role=OrganizationRole.OWNER,
    )
    context = _snapshot_for_growth_page(organization)
    created = _create_page(_service_client(organization), context)
    page = SharePage.objects.get(id=created.data["page_version_id"])
    link = page.share_links.get()
    client = APIClient()
    client.force_authenticate(owner)
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}

    patch_page = client.patch(
        reverse("share-page-detail", args=[page.id]),
        {"name": "试图改写"},
        format="json",
        **headers,
    )
    transition = client.post(
        reverse("share-page-transition", args=[page.id, "publish"]),
        {},
        format="json",
        **headers,
    )
    add_link = client.post(
        reverse("share-link-list", args=[page.id]),
        {"recipient_name": "另一个客户"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="attempt-extra-link",
        **headers,
    )
    patch_link = client.patch(
        reverse("share-link-detail", args=[page.id, link.id]),
        {"recipient_name": "改写客户"},
        format="json",
        **headers,
    )
    for response in (patch_page, transition, add_link, patch_link):
        assert response.status_code == 409
        assert response.data["code"] == "GROWTH_PAGE_MANAGED_EXTERNALLY"

    reserved_configuration = client.post(
        reverse("share-page-list"),
        {
            "name": "伪造 Growth 页面",
            "type": "TARGETED",
            "configuration": {GROWTH_PAGE_CONFIGURATION_KEY: {"contract_version": "1.0"}},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="reserved-envelope",
        **headers,
    )
    assert reserved_configuration.status_code == 400


@pytest.mark.django_db
def test_growth_page_public_and_validation_fail_closed_after_version_tampering():
    organization = Organization.objects.create(
        name="Integrity Factory",
        slug="growth-page-integrity",
    )
    context = _snapshot_for_growth_page(organization)
    service = _service_client(organization)
    created = _create_page(service, context)
    page_id = created.data["page_version_id"]
    service.post(
        reverse("catalog-growth-page-publish", args=[page_id]),
        _operation_payload(context),
        format="json",
    )
    page = SharePage.objects.get(id=page_id)
    link = page.share_links.get()
    configuration = copy.deepcopy(page.configuration)
    configuration[GROWTH_PAGE_CONFIGURATION_KEY]["version_material"]["public_payload"]["name"] = (
        "被篡改的页面"
    )
    SharePage.objects.filter(id=page.id).update(configuration=configuration)

    validation = service.post(
        reverse("catalog-growth-page-validate", args=[page.id]),
        _operation_payload(context),
        format="json",
    )
    public = APIClient().get(reverse("public-targeted-page", args=[link.token]))
    assert validation.status_code == 500
    assert validation.data["code"] == "GROWTH_PAGE_INTEGRITY_ERROR"
    assert public.status_code == 500
    assert public.data["code"] == "GROWTH_PAGE_INTEGRITY_ERROR"


@pytest.mark.django_db
def test_growth_page_lifecycle_fails_closed_after_preview_reference_tampering():
    organization = Organization.objects.create(
        name="Preview Integrity Factory",
        slug="growth-page-preview-integrity",
    )
    context = _snapshot_for_growth_page(organization)
    service = _service_client(organization)
    created = _create_page(service, context)
    page = SharePage.objects.get(id=created.data["page_version_id"])
    ShareLink.objects.filter(page=page).update(token="Z" * 43)

    validation = service.post(
        reverse("catalog-growth-page-validate", args=[page.id]),
        _operation_payload(context),
        format="json",
    )
    disable = service.post(
        reverse("catalog-growth-page-disable", args=[page.id]),
        {**_operation_payload(context), "reason": "must not accept drift"},
        format="json",
    )

    assert validation.status_code == 500
    assert validation.data["code"] == "GROWTH_PAGE_INTEGRITY_ERROR"
    assert disable.status_code == 500
    assert disable.data["code"] == "GROWTH_PAGE_INTEGRITY_ERROR"


@pytest.mark.django_db
def test_growth_product_catalog_creates_multi_product_page():
    organization = Organization.objects.create(
        name="Product Catalog Factory", slug="growth-product-catalog"
    )
    first = _snapshot_for_growth_page(organization, suffix="101")
    second = _snapshot_for_growth_page(organization, suffix="102")
    client = _service_client(organization)

    payload = {
        "contract_version": "3.0",
        "execution_mode": "LIVE",
        "growth_organization_id": "growth-org-001",
        "journey_id": "journey-catalog-001",
        "campaign_id": "campaign-catalog-001",
        "recipient_name": "扬州海昌新材股份有限公司",
        "recipient_label": "",
        "product_snapshot_ids": [str(first["snapshot"].id), str(second["snapshot"].id)],
        "title_hint": "粉末冶金零部件协同制造产品选集",
        "language": "zh-CN",
    }
    created = client.post(
        reverse("catalog-growth-product-catalog-create"),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="product-catalog-create-001",
    )

    assert created.status_code == 201, created.data
    assert created.data["status"] == "READY"
    assert created.data["provider_id"] == "showra-catalog-pages-v1"
    assert created.data["execution_mode"] == "LIVE"
    assert created.data["public_access"] is False
    assert created.data["simulation"] is False
    assert created.data["controlled_preview_ref"].startswith("/s/")
    assert created.data["product_count"] == 2
    page = SharePage.objects.get(id=created.data["page_version_id"])
    assert page.type == "TARGETED"
    assert page.status == "PUBLISHED"
    assert page.page_products.count() == 2
    assert page.share_links.get().recipient_name == "扬州海昌新材股份有限公司"
    assert page.configuration["cta_label"] == "浏览推荐产品"
