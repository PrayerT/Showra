import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from domains.accounts.models import AuditLog, Organization, OrganizationMember, OrganizationRole
from domains.assets.models import Asset, AssetType
from domains.channels.models import (
    ChannelCallbackInbox,
    ChannelConnection,
    ChannelPublication,
    ChannelPublicationRun,
    ChannelRunOperation,
    ChannelRunStatus,
)
from domains.channels.tasks import (
    execute_channel_publication_run,
    process_channel_callback,
)
from domains.integrations.models import IntegrationSecret
from domains.pages.models import (
    SharePage,
    SharePageProduct,
    SharePageStatus,
    SharePageType,
)
from domains.products.models import Product, ProductLocalization, ProductStatus, ProductVariant

User = get_user_model()


def _fact(value):
    return {
        "value": value,
        "source_type": "confirmed",
        "confirmation_status": "confirmed",
        "confidence": 1,
        "evidence_ids": [],
    }


@pytest.fixture
def channel_context(db):
    organization = Organization.objects.create(name="Channel Factory", slug="channel-factory")
    users = {}
    for role in (
        OrganizationRole.OWNER,
        OrganizationRole.ADMIN,
        OrganizationRole.EDITOR,
        OrganizationRole.VIEWER,
    ):
        user = User.objects.create_user(username=f"channel-{role.lower()}")
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
        client = APIClient()
        client.force_authenticate(user)
        users[role] = (user, client)
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=_fact("Confirmed base name"),
        description=_fact("Confirmed base description"),
        commercial_terms={
            "price": "12.50",
            "currency": "USD",
            "internal_cost": "4.00",
            "_confirmed_fields": ["price", "currency"],
        },
    )
    ProductLocalization.objects.create(
        organization=organization,
        product=product,
        language="en",
        name="Published channel name",
        description="Published channel description",
        selling_points=["Published point"],
        status="PUBLISHED",
    )
    ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="CHANNEL-SKU",
        price="12.50",
        currency="USD",
    )
    Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.SCENE_IMAGE,
        mime_type="image/png",
        storage_key="org/channel/image.png",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    page = SharePage.objects.create(
        organization=organization,
        name="Public channel catalog",
        type=SharePageType.PUBLIC_CATALOG,
        status=SharePageStatus.PUBLISHED,
        public_slug="channel-catalog",
        published_at=timezone.now(),
        configuration={
            "localizations": {
                "en": {
                    "name": "Public channel catalog",
                    "eyebrow": "Verified supplier",
                    "hero_title": "Overseas product catalog",
                    "hero_description": "Reviewed products for international buyers.",
                    "cta_label": "Submit inquiry",
                    "response_promise": "We reply within one business day.",
                }
            }
        },
    )
    SharePageProduct.objects.create(
        organization=organization,
        page=page,
        product=product,
    )
    headers = {"HTTP_X_ORGANIZATION_ID": str(organization.id)}
    return organization, users, product, page, headers


def _create_active_connection(context, *, behavior=None):
    organization, users, _, _, headers = context
    owner, client = users[OrganizationRole.OWNER]
    response = client.post(
        reverse("channel-connection-list"),
        {
            "name": "Mock overseas channel",
            "provider_key": "mock_channel",
            "config": {
                "require_token": True,
                "public_origin": "https://public.example.test",
                "mock_behavior": behavior or {},
            },
            "credentials": {"token": "channel-secret", "callback_secret": "callback-key"},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="channel-connection-1",
        **headers,
    )
    assert response.status_code == 201
    assert "secret_ref" not in response.data
    assert "credentials" not in response.data
    assert response.data["credentials_configured"] is True
    connection = ChannelConnection.objects.get(id=response.data["id"])
    protected = IntegrationSecret.objects.get(
        organization=organization,
        ref=connection.secret_ref,
    ).protected_payload
    assert "channel-secret" not in protected
    assert (
        client.post(
            reverse("channel-connection-test", args=[connection.id]), {}, **headers
        ).status_code
        == 200
    )
    assert (
        client.post(
            reverse("channel-connection-activate", args=[connection.id]), {}, **headers
        ).status_code
        == 200
    )
    return owner, client, connection


@pytest.mark.django_db
def test_channel_validate_permissions_missing_fields_and_feed(channel_context):
    organization, users, product, page, headers = channel_context
    _, owner_client, connection = _create_active_connection(channel_context)
    _, editor = users[OrganizationRole.EDITOR]
    _, viewer = users[OrganizationRole.VIEWER]
    payload = {
        "connection_id": str(connection.id),
        "page_id": str(page.id),
        "language": "en",
    }
    validation = editor.post(
        reverse("channel-publication-validate"), payload, format="json", **headers
    )
    assert validation.status_code == 200
    assert validation.data["valid"] is True
    assert validation.data["product_count"] == 1
    assert (
        viewer.post(
            reverse("channel-publication-validate"), payload, format="json", **headers
        ).status_code
        == 403
    )
    assert (
        editor.post(
            reverse("channel-publication-publish"),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="editor-publish",
            **headers,
        ).status_code
        == 403
    )
    sensitive = owner_client.post(
        reverse("channel-connection-list"),
        {
            "name": "Forbidden nested secret",
            "provider_key": "mock_channel",
            "config": {"nested": [{"auth_token": "must-not-save"}]},
        },
        format="json",
        HTTP_IDEMPOTENCY_KEY="channel-sensitive-config",
        **headers,
    )
    assert sensitive.status_code == 400
    legacy = ChannelConnection.objects.create(
        organization=organization,
        name="Legacy channel config",
        config={"nested": {"client_secret": "legacy-leak", "safe": "visible"}},
    )
    legacy_get = owner_client.get(reverse("channel-connection-detail", args=[legacy.id]), **headers)
    assert legacy_get.data["config"] == {"nested": {"safe": "visible"}}

    localization = ProductLocalization.objects.get(product=product, language="en")
    localization.status = "DRAFT"
    localization.save(update_fields=["status", "updated_at"])
    missing = owner_client.post(
        reverse("channel-publication-validate"), payload, format="json", **headers
    )
    assert missing.status_code == 400
    error = next(
        item for item in missing.data["errors"] if item["code"] == "LOCALIZATION_NOT_PUBLISHED"
    )
    assert error["product_id"] == str(product.id)
    assert error["field"] == "localization.status"
    assert error["fix_url"]
    localization.status = "PUBLISHED"
    localization.save(update_fields=["status", "updated_at"])
    asset = Asset.objects.get(product=product, type=AssetType.SCENE_IMAGE)
    historical_original = Asset.objects.create(
        organization=organization,
        product=product,
        type=AssetType.ORIGINAL_IMAGE,
        mime_type="image/jpeg",
        storage_key="org/channel/historical-public-original.jpg",
        public_visibility="PUBLIC",
        qa_status="PASSED",
    )
    asset.public_visibility = "PRIVATE"
    asset.save(update_fields=["public_visibility", "updated_at"])
    no_asset = owner_client.post(
        reverse("channel-publication-validate"), payload, format="json", **headers
    )
    assert no_asset.status_code == 400
    assert "ASSET_REQUIRED" in {item["code"] for item in no_asset.data["errors"]}
    asset.public_visibility = "PUBLIC"
    asset.save(update_fields=["public_visibility", "updated_at"])

    feed = owner_client.get(
        reverse("channel-feed-csv"),
        {"page_id": str(page.id), "language": "en"},
        **headers,
    )
    assert feed.status_code == 200
    assert feed["X-Showra-Feed-Type"] == "FALLBACK_CSV_NOT_DIRECT_CONNECTION"
    body = feed.content.decode("utf-8-sig")
    assert "Published channel name" in body
    assert "://testserver/api/v1/public/assets/" in body
    assert str(asset.id) in body
    assert str(historical_original.id) not in body
    assert "internal_cost" not in body

    targeted = SharePage.objects.create(
        organization=organization,
        name="Forbidden targeted",
        type=SharePageType.TARGETED,
        status=SharePageStatus.PUBLISHED,
    )
    SharePageProduct.objects.create(organization=organization, page=targeted, product=product)
    targeted_payload = {**payload, "page_id": str(targeted.id)}
    denied = owner_client.post(
        reverse("channel-publication-validate"),
        targeted_payload,
        format="json",
        **headers,
    )
    assert denied.status_code == 400
    assert "PUBLIC_CATALOG_REQUIRED" in {item["code"] for item in denied.data["errors"]}


@pytest.mark.django_db
def test_publish_update_outdated_unpublish_and_idempotency(channel_context):
    _, users, product, page, headers = channel_context
    _, client, connection = _create_active_connection(channel_context)
    payload = {
        "connection_id": str(connection.id),
        "page_id": str(page.id),
        "language": "en",
    }
    with patch("domains.channels.views.execute_channel_publication_run.delay"):
        queued = client.post(
            reverse("channel-publication-publish"),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="publish-en",
            **headers,
        )
        replay = client.post(
            reverse("channel-publication-publish"),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="publish-en",
            **headers,
        )
    assert queued.status_code == 202
    assert replay.status_code == 202
    assert replay["Idempotency-Replayed"] == "true"
    assert ChannelPublicationRun.objects.filter(operation=ChannelRunOperation.PUBLISH).count() == 1
    run_id = queued.data["run"]["id"]
    execute_channel_publication_run.run(run_id)
    publication = ChannelPublication.objects.get(id=queued.data["publication"]["id"])
    publication.refresh_from_db()
    assert publication.status == "PUBLISHED"
    assert publication.external_id.startswith("mock_")
    assert publication.items.get().external_id.startswith("mock_")
    assert publication.items.get().published_by_id == users[OrganizationRole.OWNER][0].id

    edited = client.patch(
        reverse("product-localization-detail", args=[product.id, "en"]),
        {"description": "Edited channel description"},
        format="json",
        **headers,
    )
    assert edited.status_code == 200
    publication.refresh_from_db()
    assert publication.status == "OUTDATED"
    assert publication.items.get().status == "OUTDATED"
    blocked = client.post(
        reverse("channel-publication-update"),
        {"publication_id": str(publication.id)},
        format="json",
        HTTP_IDEMPOTENCY_KEY="update-blocked",
        **headers,
    )
    assert blocked.status_code == 400
    client.post(
        reverse("product-localization-transition", args=[product.id, "en", "approve"]),
        {},
        format="json",
        **headers,
    )
    client.post(
        reverse("product-localization-transition", args=[product.id, "en", "publish"]),
        {},
        format="json",
        **headers,
    )
    with patch("domains.channels.views.execute_channel_publication_run.delay"):
        update = client.post(
            reverse("channel-publication-update"),
            {"publication_id": str(publication.id)},
            format="json",
            HTTP_IDEMPOTENCY_KEY="update-approved",
            **headers,
        )
    assert update.status_code == 202
    execute_channel_publication_run.run(update.data["run"]["id"])
    publication.refresh_from_db()
    assert publication.status == "PUBLISHED"
    assert publication.version == 2
    assert publication.channel_updated_at is not None
    assert AuditLog.objects.filter(
        action="channel_publication.update_queued",
        entity_id=publication.id,
    ).exists()

    with patch("domains.channels.views.execute_channel_publication_run.delay"):
        unpublish = client.post(
            reverse("channel-publication-unpublish"),
            {"publication_id": str(publication.id)},
            format="json",
            HTTP_IDEMPOTENCY_KEY="unpublish-en",
            **headers,
        )
    assert unpublish.status_code == 202
    execute_channel_publication_run.run(unpublish.data["run"]["id"])
    publication.refresh_from_db()
    assert publication.status == "UNPUBLISHED"
    assert publication.unpublished_at is not None
    assert AuditLog.objects.filter(
        action="channel_publication.unpublish_queued",
        entity_id=publication.id,
    ).exists()


@pytest.mark.django_db
def test_mock_provider_field_rejection_retry_failure_and_tenant(channel_context):
    organization, users, _, page, headers = channel_context
    _, client, connection = _create_active_connection(channel_context)
    connection.config["reject_fields"] = ["name"]
    connection.save(update_fields=["config", "updated_at"])
    payload = {
        "connection_id": str(connection.id),
        "page_id": str(page.id),
        "language": "en",
    }
    rejected = client.post(
        reverse("channel-publication-validate"), payload, format="json", **headers
    )
    assert rejected.status_code == 400
    assert rejected.data["errors"][0]["product_id"]
    assert rejected.data["errors"][0]["field"] == "name"

    connection.config.pop("reject_fields")
    connection.save(update_fields=["config", "updated_at"])
    with patch("domains.channels.views.execute_channel_publication_run.delay"):
        queued = client.post(
            reverse("channel-publication-publish"),
            payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="rate-limit-publication",
            **headers,
        )
    publication = ChannelPublication.objects.get(id=queued.data["publication"]["id"])
    connection.config["mock_behavior"] = {"rate_limit_operations": ["publish"]}
    connection.save(update_fields=["config", "updated_at"])
    run = ChannelPublicationRun.objects.get(id=queued.data["run"]["id"])
    with patch("domains.channels.tasks.execute_channel_publication_run.apply_async") as retry:
        execute_channel_publication_run.run(str(run.id))
        run.refresh_from_db()
        assert run.status == ChannelRunStatus.RETRYING
        execute_channel_publication_run.run(str(run.id))
        execute_channel_publication_run.run(str(run.id))
        assert retry.call_count == 2
    run.refresh_from_db()
    publication.refresh_from_db()
    assert run.status == ChannelRunStatus.FAILED
    assert publication.status == "FAILED"
    assert run.error_code == "RATE_LIMITED"

    other = Organization.objects.create(name="Other channel", slug="other-channel")
    other_owner = User.objects.create_user(username="other-channel-owner")
    OrganizationMember.objects.create(
        organization=other, user=other_owner, role=OrganizationRole.OWNER
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    assert (
        other_client.get(
            reverse("channel-publication-detail", args=[publication.id]),
            HTTP_X_ORGANIZATION_ID=str(other.id),
        ).status_code
        == 404
    )


def _callback(client, connection, event_id, payload, secret="callback-key"):
    timestamp = str(int(time.time()))
    body = json.dumps(payload, separators=(",", ":")).encode()
    signature = hmac.new(
        secret.encode(),
        timestamp.encode() + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        reverse("public-channel-callback", args=[connection.id]),
        body,
        content_type="application/json",
        HTTP_X_SHOWRA_TIMESTAMP=timestamp,
        HTTP_X_SHOWRA_EVENT_ID=event_id,
        HTTP_X_SHOWRA_SIGNATURE=f"sha256={signature}",
    )


@pytest.mark.django_db
def test_signed_callback_duplicate_conflict_and_out_of_order(channel_context):
    _, _, _, page, headers = channel_context
    _, client, connection = _create_active_connection(
        channel_context, behavior={"review_pending": True}
    )
    with patch("domains.channels.views.execute_channel_publication_run.delay"):
        queued = client.post(
            reverse("channel-publication-publish"),
            {
                "connection_id": str(connection.id),
                "page_id": str(page.id),
                "language": "en",
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="review-publication",
            **headers,
        )
    execute_channel_publication_run.run(queued.data["run"]["id"])
    publication = ChannelPublication.objects.get(id=queued.data["publication"]["id"])
    assert publication.status == "REVIEW_PENDING"
    occurred = timezone.now()
    payload = {
        "external_id": publication.external_id,
        "status": "APPROVED",
        "occurred_at": occurred.isoformat(),
    }
    with patch("domains.channels.views.process_channel_callback.delay"):
        accepted = _callback(client, connection, "callback-1", payload)
    assert accepted.status_code == 202
    inbox = ChannelCallbackInbox.objects.get(event_id="callback-1")
    process_channel_callback.run(str(inbox.id))
    publication.refresh_from_db()
    assert publication.status == "PUBLISHED"

    duplicate = _callback(client, connection, "callback-1", payload)
    assert duplicate.status_code == 202
    assert duplicate.data["classification"] == "DUPLICATE"
    conflict = _callback(
        client,
        connection,
        "callback-1",
        {**payload, "status": "REJECTED"},
    )
    assert conflict.status_code == 409
    assert conflict.data["classification"] == "EVENT_ID_CONFLICT"
    older = {
        **payload,
        "status": "REJECTED",
        "occurred_at": (occurred - timedelta(seconds=1)).isoformat(),
    }
    with patch("domains.channels.views.process_channel_callback.delay"):
        old_response = _callback(client, connection, "callback-2", older)
    assert old_response.status_code == 409
    assert old_response.data["classification"] == "OUT_OF_ORDER"
    old_inbox = ChannelCallbackInbox.objects.get(event_id="callback-2")
    old_inbox.refresh_from_db()
    publication.refresh_from_db()
    assert old_inbox.status == "IGNORED"
    assert old_inbox.error_code == "OUT_OF_ORDER"
    assert publication.status == "PUBLISHED"
    bad = _callback(client, connection, "callback-bad", payload, secret="wrong")
    assert bad.status_code == 401
    assert bad.data["code"] == "BAD_SIGNATURE"
    expired_payload = {
        **payload,
        "occurred_at": (timezone.now() - timedelta(minutes=10)).isoformat(),
    }
    expired = _callback(client, connection, "callback-expired", expired_payload)
    assert expired.status_code == 409
    assert expired.data["classification"] == "EXPIRED"
    expired_inbox = ChannelCallbackInbox.objects.get(event_id="callback-expired")
    assert expired_inbox.status == "IGNORED"
    assert expired_inbox.error_code == "EXPIRED"
    assert AuditLog.objects.filter(action="channel_callback.applied").exists()
    assert AuditLog.objects.filter(action="channel_callback.ignored").exists()
