import copy
import importlib
import io
import json
from pathlib import Path

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management import call_command
from django.db import migrations
from django.urls import reverse
from jsonschema import Draft202012Validator, FormatChecker
from rest_framework.test import APIClient

from domains.accounts.models import Organization
from domains.assets.models import Asset, AssetType
from domains.products.catalog_auth import issue_catalog_service_token
from domains.products.catalog_portfolio import (
    catalog_product_event_document,
    ensure_catalog_product_snapshot,
    normalized_content_hash,
    prefixed_content_hash,
)
from domains.products.catalog_tasks import refresh_catalog_product_snapshot
from domains.products.models import (
    CatalogPortfolioRevision,
    CatalogProductEventOutbox,
    CatalogProductSnapshot,
    Category,
    ConfirmationStatus,
    Evidence,
    EvidenceType,
    Product,
    ProductStatus,
)

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "packages" / "contracts" / "schemas"
SERVICE_SIGNING_KEY = "catalog-growth-test-signing-key-0123456789abcdef"


@pytest.fixture(autouse=True)
def catalog_service_settings(settings):
    settings.SHOWRA_CATALOG_SERVICE_SIGNING_KEY = SERVICE_SIGNING_KEY
    settings.SHOWRA_CATALOG_SERVICE_TOKEN_MAX_AGE_SECONDS = 300


def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / name).read_text())
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _fact(value, *, evidence_ids=None, confirmed=True):
    return {
        "value": value,
        "source_type": "declared",
        "evidence_ids": evidence_ids or [],
        "confidence": 1 if confirmed else 0.5,
        "confirmation_status": (
            ConfirmationStatus.CONFIRMED if confirmed else ConfirmationStatus.UNCONFIRMED
        ),
    }


def _create_published_product(
    organization: Organization,
    *,
    suffix: str,
    with_evidence: bool = True,
):
    category, _ = Category.objects.get_or_create(
        organization=organization,
        key="powder-metallurgy-components",
        defaults={"display_name": "粉末冶金件"},
    )
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        category=category,
        name=_fact(f"粉末冶金齿轮 {suffix}", confirmed=False),
        model_number=_fact(f"PM-{suffix}", confirmed=False),
        description=_fact("用于工业传动部件。", confirmed=False),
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
    evidence_ids = []
    if with_evidence:
        evidence = Evidence.objects.create(
            organization=organization,
            product=product,
            type=EvidenceType.USER_DECLARATION,
            source_asset_id=original.id,
            raw_text=f"型号 PM-{suffix}，最小起订量 1000 件，交期 30 天。",
            created_by="USER",
        )
        evidence_ids = [str(evidence.id)]
    Product.objects.filter(id=product.id).update(
        status=ProductStatus.ACTIVE,
        name=_fact(f"粉末冶金齿轮 {suffix}", evidence_ids=evidence_ids),
        model_number=_fact(f"PM-{suffix}", evidence_ids=evidence_ids),
        description=_fact("用于工业传动部件。", evidence_ids=evidence_ids),
        commercial_terms={
            "allowed_regions": ["CN-JS"],
            "moq": 1000,
            "lead_time_days": 30,
            "_confirmed_fields": ["allowed_regions", "moq", "lead_time_days"],
            "_fact_metadata": {
                key: {
                    "evidence_ids": evidence_ids,
                    "source_type": "declared",
                }
                for key in ("allowed_regions", "moq", "lead_time_days")
            },
        },
    )
    product.refresh_from_db()
    snapshot, created, event = ensure_catalog_product_snapshot(product_id=product.id)
    assert created is True
    assert snapshot is not None
    assert event is not None
    return product, snapshot, event


def _service_client(organization: Organization) -> APIClient:
    client = APIClient()
    token = issue_catalog_service_token(organization_id=organization.id)
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.mark.django_db
def test_snapshot_is_immutable_idempotent_and_event_is_conformant():
    organization = Organization.objects.create(name="Sintera", slug="sintera-snapshot")
    product, first, first_event = _create_published_product(organization, suffix="001")

    unchanged, created, event = ensure_catalog_product_snapshot(product_id=product.id)

    assert created is False
    assert event is None
    assert unchanged.id == first.id
    assert CatalogProductSnapshot.objects.filter(product=product).count() == 1
    assert CatalogProductEventOutbox.objects.filter(product=product).count() == 1
    assert CatalogPortfolioRevision.objects.get(organization=organization).revision == 1
    _validator("catalog-product-event.v1.schema.json").validate(
        catalog_product_event_document(first_event)
    )

    linked_evidence_ids = first.content["facts"][0]["evidence_ids"]
    first.content = {"tampered": True}
    with pytest.raises(DjangoValidationError):
        first.save()
    with pytest.raises(DjangoValidationError):
        first.delete()

    Product.objects.filter(id=product.id).update(
        description=_fact(
            "用于工业传动和减速机构。",
            evidence_ids=linked_evidence_ids,
        )
    )
    second, created, second_event = ensure_catalog_product_snapshot(product_id=product.id)
    assert created is True
    assert second.snapshot_version == 2
    assert second.product_sequence == 2
    assert second.id != first.id
    assert second_event.event_type == "PRODUCT_UPDATED"


@pytest.mark.django_db
def test_snapshot_detail_and_evidence_match_frozen_json_schemas_and_hash():
    organization = Organization.objects.create(name="Sintera", slug="sintera-contract")
    _, snapshot, _ = _create_published_product(organization, suffix="002")
    client = _service_client(organization)

    detail = client.get(reverse("catalog-product-snapshot-detail", args=[snapshot.id]))
    evidence = client.get(reverse("catalog-product-snapshot-evidence", args=[snapshot.id]))

    assert detail.status_code == 200
    assert evidence.status_code == 200
    detail_document = detail.json()
    evidence_document = evidence.json()
    _validator("catalog-product-snapshot.v1.schema.json").validate(detail_document)
    _validator("catalog-product-evidence.v1.schema.json").validate(evidence_document)
    claimed_hash = detail_document.pop("content_hash")
    assert claimed_hash == prefixed_content_hash(detail_document)
    assert evidence_document["catalog_organization_id"] == str(organization.id)
    assert evidence_document["product_id"] == str(snapshot.product_id)
    assert set(evidence_document["evidence"][0]) == {
        "evidence_id",
        "evidence_type",
        "source_asset_id",
        "raw_text",
        "content_hash",
    }
    evidence_item = dict(evidence_document["evidence"][0])
    evidence_hash = evidence_item.pop("content_hash")
    assert evidence_hash == prefixed_content_hash(evidence_item)

    tampered = copy.deepcopy(detail_document)
    tampered["product_name"] = "被篡改的名称"
    assert prefixed_content_hash(tampered) != claimed_hash


@pytest.mark.django_db
def test_confirmed_values_without_evidence_are_unknown_and_never_claims():
    organization = Organization.objects.create(name="Sintera", slug="sintera-unknown")
    _, snapshot, _ = _create_published_product(
        organization,
        suffix="003",
        with_evidence=False,
    )
    client = _service_client(organization)

    response = client.get(reverse("catalog-product-snapshot-detail", args=[snapshot.id]))

    assert response.status_code == 200
    document = response.json()
    assert document["approved_claims"] == []
    assert document["commercial_constraints"] == {
        "allowed_regions": [],
        "moq": None,
        "lead_time_days": None,
        "constraints_known": False,
    }
    assert all(fact["epistemic_type"] == "UNKNOWN" for fact in document["facts"])
    assert all(fact["evidence_ids"] == [] for fact in document["facts"])
    _validator("catalog-product-snapshot.v1.schema.json").validate(document)


@pytest.mark.django_db
def test_portfolio_index_is_tenant_isolated_schema_conformant_and_header_independent():
    first_org = Organization.objects.create(name="First", slug="portfolio-first")
    second_org = Organization.objects.create(name="Second", slug="portfolio-second")
    first_product, first_snapshot, _ = _create_published_product(first_org, suffix="101")
    _create_published_product(second_org, suffix="201")
    client = _service_client(first_org)

    response = client.get(
        reverse("catalog-product-snapshot-index"),
        HTTP_X_ORGANIZATION_ID=str(second_org.id),
    )

    assert response.status_code == 200
    document = response.json()
    _validator("catalog-portfolio-index.v1.schema.json").validate(document)
    assert document["catalog_organization_id"] == str(first_org.id)
    assert document["indexed_product_count"] == 1
    assert [item["product_id"] for item in document["products"]] == [str(first_product.id)]
    assert document["products"][0]["snapshot_id"] == str(first_snapshot.id)
    assert document["products"][0]["commercial_summary"] == {
        "allowed_regions": ["CN-JS"],
        "moq": 1000,
        "lead_time_days": 30,
        "constraints_known": True,
    }
    assert set(document["products"][0]) == {
        "product_id",
        "snapshot_id",
        "snapshot_version",
        "sequence",
        "name",
        "model_number",
        "category",
        "status",
        "claim_summary",
        "commercial_summary",
        "capacity_status",
        "certification_summary",
        "asset_summary",
        "content_hash",
        "updated_at",
    }


@pytest.mark.django_db
def test_portfolio_cursor_is_stable_and_fails_closed_after_mutation():
    organization = Organization.objects.create(name="Cursor", slug="portfolio-cursor")
    products = [
        _create_published_product(organization, suffix=f"30{index}")[0] for index in range(3)
    ]
    client = _service_client(organization)

    first = client.get(reverse("catalog-product-snapshot-index"), {"limit": 2})
    assert first.status_code == 200
    assert len(first.json()["products"]) == 2
    next_cursor = first.json()["next_cursor"]
    assert next_cursor

    unchanged = client.get(reverse("catalog-product-snapshot-index"), {"cursor": next_cursor})
    assert unchanged.status_code == 200
    assert len(unchanged.json()["products"]) == 1
    assert unchanged.json()["portfolio_cursor"] == first.json()["portfolio_cursor"]

    Product.objects.filter(id=products[0].id).update(
        description=_fact("组合修订变化", confirmed=False)
    )
    ensure_catalog_product_snapshot(product_id=products[0].id)

    stale = client.get(reverse("catalog-product-snapshot-index"), {"cursor": next_cursor})
    assert stale.status_code == 409
    assert stale.json()["code"] == "CATALOG_PORTFOLIO_CURSOR_STALE"


@pytest.mark.django_db
def test_catalog_service_auth_is_required_organization_bound_and_read_only():
    first_org = Organization.objects.create(name="Auth First", slug="auth-first")
    second_org = Organization.objects.create(name="Auth Second", slug="auth-second")
    _, first_snapshot, _ = _create_published_product(first_org, suffix="401")
    anonymous = APIClient()

    assert anonymous.get(reverse("catalog-product-snapshot-index")).status_code == 401

    second_client = _service_client(second_org)
    hidden = second_client.get(reverse("catalog-product-snapshot-detail", args=[first_snapshot.id]))
    assert hidden.status_code == 404

    read_client = _service_client(first_org)
    write_attempt = read_client.post(
        reverse("catalog-product-snapshot-index"),
        {},
        format="json",
    )
    assert write_attempt.status_code in {403, 405}

    missing_scope = APIClient()
    token = issue_catalog_service_token(organization_id=first_org.id, scopes=())
    missing_scope.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert missing_scope.get(reverse("catalog-product-snapshot-index")).status_code == 403


@pytest.mark.django_db
def test_evidence_hash_is_part_of_snapshot_material_identity():
    organization = Organization.objects.create(name="Evidence", slug="evidence-material")
    product, first, _ = _create_published_product(organization, suffix="501")
    evidence = Evidence.objects.get(product=product)

    evidence.raw_text = "修订后的可追溯声明。"
    evidence.save(update_fields=["raw_text", "updated_at"])
    second, created, _ = ensure_catalog_product_snapshot(product_id=product.id)

    assert created is True
    assert second.material_hash != first.material_hash
    assert second.content_hash != first.content_hash
    assert normalized_content_hash(second.content) == second.material_hash


@pytest.mark.django_db
def test_product_event_polling_is_ordered_paginated_schema_conformant_and_tenant_bound():
    first_org = Organization.objects.create(name="Events First", slug="events-first")
    second_org = Organization.objects.create(name="Events Second", slug="events-second")
    for index in range(3):
        _create_published_product(first_org, suffix=f"60{index}")
    _create_published_product(second_org, suffix="699")
    client = _service_client(first_org)

    first = client.get(
        reverse("catalog-product-event-list"),
        {"limit": 2},
        HTTP_X_ORGANIZATION_ID=str(second_org.id),
    )

    assert first.status_code == 200
    first_page = first.json()
    _validator("catalog-product-event-page.v1.schema.json").validate(first_page)
    assert first_page["catalog_organization_id"] == str(first_org.id)
    assert first_page["after_cursor"] == 0
    assert first_page["last_event_cursor"] == 3
    assert first_page["next_cursor"] == 2
    assert [event["event_cursor"] for event in first_page["events"]] == [1, 2]
    assert {event["organization_id"] for event in first_page["events"]} == {str(first_org.id)}
    for event in first_page["events"]:
        _validator("catalog-product-event.v1.schema.json").validate(event)

    second = client.get(
        reverse("catalog-product-event-list"),
        {"after": first_page["next_cursor"], "limit": 2},
    )

    assert second.status_code == 200
    second_page = second.json()
    _validator("catalog-product-event-page.v1.schema.json").validate(second_page)
    assert second_page["after_cursor"] == 2
    assert second_page["last_event_cursor"] == 3
    assert second_page["next_cursor"] is None
    assert [event["event_cursor"] for event in second_page["events"]] == [3]

    caught_up = client.get(reverse("catalog-product-event-list"), {"after": 3})
    assert caught_up.status_code == 200
    assert caught_up.json()["events"] == []
    assert caught_up.json()["last_event_cursor"] == 3
    assert caught_up.json()["next_cursor"] is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "field"),
    [
        ({"after": "not-an-integer"}, "after"),
        ({"after": -1}, "after"),
        ({"limit": 0}, "limit"),
        ({"limit": 501}, "limit"),
        ({"limit": "not-an-integer"}, "limit"),
    ],
)
def test_product_event_polling_rejects_invalid_parameters(query, field):
    organization = Organization.objects.create(
        name=f"Invalid {field} {query}",
        slug=f"invalid-{field}-{abs(hash(str(query)))}",
    )
    client = _service_client(organization)

    response = client.get(reverse("catalog-product-event-list"), query)

    assert response.status_code == 400
    assert field in response.json()["details"]


@pytest.mark.django_db
def test_product_event_polling_fails_closed_for_cursor_ahead_of_stream():
    organization = Organization.objects.create(name="Ahead", slug="event-cursor-ahead")
    _create_published_product(organization, suffix="701")
    client = _service_client(organization)

    response = client.get(reverse("catalog-product-event-list"), {"after": 2})

    assert response.status_code == 409
    assert response.json()["code"] == "CATALOG_PRODUCT_EVENT_CURSOR_AHEAD"


@pytest.mark.django_db
def test_product_event_polling_requires_read_scope_and_rejects_writes():
    organization = Organization.objects.create(name="Event Auth", slug="event-auth")
    _create_published_product(organization, suffix="801")

    assert APIClient().get(reverse("catalog-product-event-list")).status_code == 401

    missing_scope = APIClient()
    token = issue_catalog_service_token(organization_id=organization.id, scopes=())
    missing_scope.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    assert missing_scope.get(reverse("catalog-product-event-list")).status_code == 403

    client = _service_client(organization)
    assert client.post(reverse("catalog-product-event-list"), {}, format="json").status_code in {
        403,
        405,
    }


@pytest.mark.django_db
def test_catalog_snapshot_backfill_command_is_explicit_and_idempotent():
    organization = Organization.objects.create(name="Backfill", slug="catalog-backfill")
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        name=_fact("待回填粉末冶金件", confirmed=False),
        model_number=_fact("PM-BACKFILL", confirmed=False),
        description=_fact("用于验证显式快照回填命令。", confirmed=False),
    )
    Product.objects.filter(id=product.id).update(status=ProductStatus.ACTIVE)

    first_output = io.StringIO()
    call_command(
        "backfill_catalog_product_snapshots",
        organization_id=str(organization.id),
        stdout=first_output,
    )
    second_output = io.StringIO()
    call_command(
        "backfill_catalog_product_snapshots",
        organization_id=str(organization.id),
        stdout=second_output,
    )

    assert CatalogProductSnapshot.objects.filter(product=product).count() == 1
    assert CatalogProductEventOutbox.objects.filter(product=product).count() == 1
    assert "created=1, unchanged=0" in first_output.getvalue()
    assert "created=0, unchanged=1" in second_output.getvalue()


@pytest.mark.django_db
def test_periodic_snapshot_repair_recovers_a_missed_change_hint():
    organization = Organization.objects.create(name="Repair", slug="catalog-repair")
    product = Product.objects.create(
        organization=organization,
        status=ProductStatus.NEEDS_REVIEW,
        capture_profile="FAST",
        name=_fact("待修复粉末冶金齿轮", confirmed=False),
        model_number=_fact("PM-REPAIR", confirmed=False),
        description=_fact("初始版本。", confirmed=False),
    )

    # QuerySet.update deliberately bypasses post_save. The periodic task must
    # still converge the immutable snapshot/outbox projection.
    Product.objects.filter(id=product.id).update(status=ProductStatus.ACTIVE)
    first = refresh_catalog_product_snapshot.run(str(product.id))
    assert first["outcome"] == "CREATED"
    assert CatalogProductSnapshot.objects.filter(product=product).count() == 1
    assert CatalogProductEventOutbox.objects.filter(product=product).count() == 1

    Product.objects.filter(id=product.id).update(
        description=_fact("未送达低延迟回调的更新版本。", confirmed=False)
    )
    second = refresh_catalog_product_snapshot.run(str(product.id))
    replay = refresh_catalog_product_snapshot.run(str(product.id))

    assert second["outcome"] == "CREATED"
    assert replay["outcome"] == "UNCHANGED"
    assert CatalogProductSnapshot.objects.filter(product=product).count() == 2
    assert CatalogProductEventOutbox.objects.filter(product=product).count() == 2


def test_catalog_snapshot_schema_migration_does_not_import_runtime_backfill_code():
    migration_module = importlib.import_module(
        "domains.products.migrations.0009_catalog_product_snapshot_and_outbox"
    )

    assert not any(
        isinstance(operation, migrations.RunPython)
        for operation in migration_module.Migration.operations
    )
