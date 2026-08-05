import json
import time
from datetime import timedelta
from io import BytesIO

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader
from rest_framework.test import APIClient

from domains.accounts.models import (
    IdempotencyRecord,
    Organization,
    OrganizationMember,
    OrganizationRole,
)
from domains.inquiries.models import BuyerContact, Inquiry, InquiryItem
from domains.products.models import Product, ProductStatus, ProductVariant
from domains.transactions.models import (
    ContractEnvelope,
    ExternalEntityMapping,
    ExternalOrder,
    OrchestrationStep,
    PaymentAttempt,
    Quote,
    Shipment,
    TransactionTimelineEvent,
    WebhookReceipt,
)
from domains.transactions.providers import LocalQuoteDocumentProvider
from domains.transactions.services import freeze_and_document, sign_webhook

User = get_user_model()


def confirmed(value):
    return {"value": value, "confirmation_status": "confirmed"}


@pytest.fixture
def transaction_context(db):
    organization = Organization.objects.create(name="交易工厂", slug="tx-factory")
    owner = User.objects.create_user(username="tx-owner", email="owner@example.com")
    sales = User.objects.create_user(username="tx-sales", email="sales@example.com")
    editor = User.objects.create_user(username="tx-editor", email="editor@example.com")
    for user, role in (
        (owner, OrganizationRole.OWNER),
        (sales, OrganizationRole.SALES),
        (editor, OrganizationRole.EDITOR),
    ):
        OrganizationMember.objects.create(organization=organization, user=user, role=role)
    contact = BuyerContact.objects.create(
        organization=organization,
        name="Buyer",
        company="Buyer Co",
        email="buyer@example.com",
    )
    inquiry = Inquiry.objects.create(
        organization=organization,
        number="RFQ-TX-1",
        contact=contact,
        assigned_to=sales,
        trade_terms="FOB Shanghai",
    )
    product = Product.objects.create(
        organization=organization,
        capture_profile="FAST",
        status=ProductStatus.ACTIVE,
        name=confirmed("Motor V1"),
        model_number=confirmed("M-100"),
        commercial_terms={"moq": 100, "lead_time_days": 20},
    )
    variant = ProductVariant.objects.create(
        organization=organization,
        product=product,
        sku="M-100-BLUE",
    )
    InquiryItem.objects.create(
        organization=organization,
        inquiry=inquiry,
        product=product,
        variant=variant,
        quantity=200,
    )
    return {
        "organization": organization,
        "owner": owner,
        "sales": sales,
        "editor": editor,
        "inquiry": inquiry,
        "product": product,
        "variant": variant,
    }


def client_for(context, role):
    client = APIClient()
    client.force_authenticate(context[role])
    return client, {"HTTP_X_ORGANIZATION_ID": str(context["organization"].id)}


def quote_payload(context, unit_price="60.00"):
    return {
        "currency": "USD",
        "tax_amount": "50.00",
        "shipping_amount": "150.00",
        "deposit_percent": "30",
        "discount_percent": "12",
        "trade_terms": "FOB Shanghai",
        "validity_days": 14,
        "lines": [
            {
                "product_id": str(context["product"].id),
                "variant_id": str(context["variant"].id),
                "quantity": "200",
                "unit_price": unit_price,
                "list_unit_price": "70",
                "unit_cost": "35",
                "moq": 100,
                "lead_time_days": 20,
            }
        ],
    }


def create_and_send_quote(context):
    sales_client, headers = client_for(context, "sales")
    created = sales_client.post(
        reverse("inquiry-quotes", args=[context["inquiry"].id]),
        quote_payload(context),
        format="json",
        HTTP_IDEMPOTENCY_KEY="quote-v1",
        **headers,
    )
    assert created.status_code == 201, created.data
    quote_id = created.data["id"]
    submitted = sales_client.post(reverse("quote-submit-approval", args=[quote_id]), {}, **headers)
    assert submitted.status_code == 200, submitted.data
    owner_client, headers = client_for(context, "owner")
    inbox = owner_client.get(reverse("approval-inbox"), **headers)
    assert inbox.status_code == 200
    assert inbox.data["count"] == 1
    assert inbox.data["results"][0]["quote"]["id"] == str(quote_id)
    approved = owner_client.post(
        reverse("quote-approve", args=[quote_id]),
        {"comment": "风险可接受"},
        format="json",
        **headers,
    )
    assert approved.status_code == 200, approved.data
    sent = owner_client.post(
        reverse("quote-send", args=[quote_id]),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="send-v1",
        **headers,
    )
    assert sent.status_code == 200, sent.data
    return Quote.objects.get(id=quote_id), sent.data["buyer_token"]


def post_signed_webhook(client, provider, event_id, payload, *, signature=None, timestamp=None):
    timestamp = str(timestamp or int(time.time()))
    raw = json.dumps(payload, separators=(",", ":")).encode()
    signature = signature or sign_webhook(provider, timestamp, raw)
    return client.post(
        reverse("transaction-webhook", args=[provider]),
        data=raw,
        content_type="application/json",
        HTTP_X_SHOWRA_TIMESTAMP=timestamp,
        HTTP_X_SHOWRA_EVENT_ID=event_id,
        HTTP_X_SHOWRA_SIGNATURE=f"sha256={signature}",
    )


@pytest.mark.django_db
def test_quote_snapshot_approval_pdf_secure_link_expiry_v2_roles_and_tenant(transaction_context):
    context = transaction_context
    sales_client, headers = client_for(context, "sales")
    providers = sales_client.get(reverse("transaction-providers"), **headers)
    assert providers.status_code == 200
    assert all(item["state_label"] == "未启用" for item in providers.data["providers"])
    editor_client, _ = client_for(context, "editor")
    assert (
        editor_client.get(
            reverse("inquiry-quotes", args=[context["inquiry"].id]), **headers
        ).status_code
        == 403
    )
    other_sales = User.objects.create_user(username="tx-other-sales")
    OrganizationMember.objects.create(
        organization=context["organization"], user=other_sales, role=OrganizationRole.SALES
    )
    other_contact = BuyerContact.objects.create(
        organization=context["organization"], name="Other", email="other@example.com"
    )
    other_inquiry = Inquiry.objects.create(
        organization=context["organization"],
        number="RFQ-TX-OTHER",
        contact=other_contact,
        assigned_to=other_sales,
    )
    assert (
        sales_client.get(reverse("inquiry-quotes", args=[other_inquiry.id]), **headers).status_code
        == 404
    )
    invalid_payload = quote_payload(context)
    invalid_payload["currency"] = "US"
    invalid_payload["validity_days"] = 0
    invalid_payload["lines"][0]["unit_price"] = "NaN"
    assert (
        sales_client.post(
            reverse("inquiry-quotes", args=[context["inquiry"].id]),
            invalid_payload,
            format="json",
            HTTP_IDEMPOTENCY_KEY="invalid-quote",
            **headers,
        ).status_code
        == 400
    )
    response = sales_client.post(
        reverse("inquiry-quotes", args=[context["inquiry"].id]),
        quote_payload(context),
        format="json",
        HTTP_IDEMPOTENCY_KEY="create-quote",
        **headers,
    )
    assert response.status_code == 201, response.data
    quote = Quote.objects.get(id=response.data["id"])
    v1 = quote.versions.get(version=1)
    frozen_name = v1.lines.get().product_name
    context["product"].name = confirmed("Motor changed later")
    context["product"].save()
    assert v1.lines.get().product_name == frozen_name == "Motor V1"

    submit = sales_client.post(reverse("quote-submit-approval", args=[quote.id]), {}, **headers)
    assert submit.status_code == 200
    assert submit.data["status"] == "PENDING_APPROVAL"
    assert "AMOUNT_THRESHOLD" in submit.data["approval"]["reasons"]
    assert (
        sales_client.post(reverse("quote-approve", args=[quote.id]), {}, **headers).status_code
        == 403
    )
    assert (
        sales_client.post(
            reverse("quote-send", args=[quote.id]),
            {},
            HTTP_IDEMPOTENCY_KEY="sales-cannot-send",
            **headers,
        ).status_code
        == 403
    )

    owner_client, headers = client_for(context, "owner")
    assert (
        owner_client.post(
            reverse("quote-approve", args=[quote.id]), {"comment": "批准"}, format="json", **headers
        ).status_code
        == 200
    )
    sent = owner_client.post(
        reverse("quote-send", args=[quote.id]),
        {},
        HTTP_IDEMPOTENCY_KEY="send-approved",
        **headers,
    )
    assert sent.status_code == 200, sent.data
    token = sent.data["buyer_token"]
    replayed_send = owner_client.post(
        reverse("quote-send", args=[quote.id]),
        {},
        HTTP_IDEMPOTENCY_KEY="send-approved",
        **headers,
    )
    assert replayed_send.data["state"] == "already_sent"
    assert replayed_send.data["buyer_token"] is None
    assert token not in str(
        list(IdempotencyRecord.objects.filter(organization=context["organization"]).values())
    )
    quote.refresh_from_db()
    v1.refresh_from_db()
    assert quote.buyer_token_hash and token not in quote.buyer_token_hash
    assert v1.frozen_at and v1.pdf_hash and bytes(v1.pdf_content).startswith(b"%PDF-1.4")
    pdf = owner_client.get(reverse("quote-pdf", args=[quote.id, 1]), **headers)
    assert pdf.status_code == 200
    assert pdf["X-Content-SHA256"] == v1.pdf_hash
    original_pdf = bytes(v1.pdf_content)
    freeze_and_document(v1)
    v1.refresh_from_db()
    assert bytes(v1.pdf_content) == original_pdf

    public_client = APIClient()
    public = public_client.get(reverse("public-quote", args=[token]))
    assert public.status_code == 200
    assert "unit_cost" not in public.data["version"]["lines"][0]
    assert public_client.get(reverse("public-quote-pdf", args=[token])).status_code == 200
    quote.buyer_token_expires_at = timezone.now() - timedelta(seconds=1)
    quote.save(update_fields=["buyer_token_expires_at"])
    expired = public_client.post(
        reverse("public-quote-decision", args=[token, "accept"]),
        {},
        HTTP_IDEMPOTENCY_KEY="expired-accept",
    )
    assert expired.status_code == 410

    assert (
        owner_client.patch(
            reverse("quote-version-detail", args=[quote.id, 1]),
            quote_payload(context),
            format="json",
            **headers,
        ).status_code
        == 400
    )
    v2 = sales_client.post(
        reverse("quote-versions", args=[quote.id]),
        quote_payload(context, unit_price="62.00"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="quote-v2",
        **headers,
    )
    assert v2.status_code == 400
    v2 = owner_client.post(
        reverse("quote-lifecycle", args=[quote.id, "revise"]),
        quote_payload(context, unit_price="62.00"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="owner-revise-v2",
        **headers,
    )
    assert v2.status_code == 201, v2.data
    assert v2.data["version"] == 2
    assert v2.data["snapshot_hash"] != v1.snapshot_hash
    invalid_policy = owner_client.patch(
        reverse("approval-policy"),
        {"amount_threshold": "-1", "discount_threshold_percent": "101"},
        format="json",
        **headers,
    )
    assert invalid_policy.status_code == 400

    other = Organization.objects.create(name="Other", slug="tx-other")
    other_owner = User.objects.create_user(username="tx-other-owner")
    OrganizationMember.objects.create(
        organization=other, user=other_owner, role=OrganizationRole.OWNER
    )
    other_client = APIClient()
    other_client.force_authenticate(other_owner)
    assert (
        other_client.get(
            reverse("quote-versions", args=[quote.id]), HTTP_X_ORGANIZATION_ID=str(other.id)
        ).status_code
        == 404
    )
    assert (
        other_client.get(
            reverse("quote-pdf", args=[quote.id, 1]), HTTP_X_ORGANIZATION_ID=str(other.id)
        ).status_code
        == 404
    )


@pytest.mark.django_db
def test_full_sandbox_failed_payment_order_recovery_idempotency_and_ordering(transaction_context):
    context = transaction_context
    owner_client, headers = client_for(context, "owner")
    for kind in ("ESIGN", "PAYMENT", "ORDER", "CARRIER", "CRM"):
        configured = owner_client.post(
            reverse("transaction-providers"),
            {"kind": kind, "enabled": True},
            format="json",
            **headers,
        )
        assert configured.status_code == 201
    quote, token = create_and_send_quote(context)
    accepted = APIClient().post(
        reverse("public-quote-decision", args=[token, "accept"]),
        {},
        HTTP_IDEMPOTENCY_KEY="buyer-accept",
    )
    assert accepted.status_code == 200, accepted.data
    version = quote.versions.get(version=1)
    sales_client, sales_headers = client_for(context, "sales")
    assert (
        sales_client.post(
            reverse("quote-versions", args=[quote.id]),
            quote_payload(context, unit_price="61"),
            format="json",
            HTTP_IDEMPOTENCY_KEY="accepted-cannot-change",
            **sales_headers,
        ).status_code
        == 400
    )
    owner_client, owner_headers = client_for(context, "owner")
    assert (
        owner_client.post(
            reverse("quote-lifecycle", args=[quote.id, "withdraw"]),
            {},
            HTTP_IDEMPOTENCY_KEY="accepted-withdraw-forbidden",
            **owner_headers,
        ).status_code
        == 400
    )
    assert (
        owner_client.post(
            reverse("quote-lifecycle", args=[quote.id, "revise"]),
            quote_payload(context),
            format="json",
            HTTP_IDEMPOTENCY_KEY="accepted-revise-forbidden",
            **owner_headers,
        ).status_code
        == 400
    )
    contract = ContractEnvelope.objects.get(version=version)
    assert not PaymentAttempt.objects.filter(version=version).exists()
    assert ExternalEntityMapping.objects.filter(organization=context["organization"]).count() == 2

    signed = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "esign",
            "event_id": "esign-signed-1",
            "payload": {"external_id": contract.external_id, "status": "SIGNED"},
        },
        format="json",
        **headers,
    )
    assert signed.status_code == 200, signed.data
    payment = PaymentAttempt.objects.get(version=version)
    duplicate = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "esign",
            "event_id": "esign-signed-1",
            "payload": {"external_id": contract.external_id, "status": "SIGNED"},
        },
        format="json",
        **headers,
    )
    assert duplicate.data["state"] == "duplicate"
    assert ContractEnvelope.objects.filter(version=version).count() == 1

    public_client = APIClient()
    webhook_payload = {
        "organization_id": str(context["organization"].id),
        "external_id": contract.external_id,
        "status": "SIGNED",
        "occurred_at": timezone.now().isoformat(),
    }
    bad_signature = post_signed_webhook(
        public_client, "esign", "bad-signature-1", webhook_payload, signature="wrong"
    )
    assert bad_signature.status_code == 401
    rejected_receipt = WebhookReceipt.objects.get(
        provider="rejected_esign", event_id="bad-signature-1"
    )
    assert rejected_receipt.payload == {}
    assert rejected_receipt.signature_verified is False
    naive_payload = {
        **webhook_payload,
        "occurred_at": timezone.now().replace(tzinfo=None).isoformat(),
    }
    assert (
        post_signed_webhook(public_client, "esign", "naive-time-1", naive_payload).data["state"]
        == "invalid_occurred_at"
    )
    expired_payload = {
        **webhook_payload,
        "occurred_at": (timezone.now() - timedelta(minutes=10)).isoformat(),
    }
    assert (
        post_signed_webhook(public_client, "esign", "expired-payload-1", expired_payload).data[
            "state"
        ]
        == "expired"
    )
    conflict_id = "esign-conflict-1"
    assert (
        post_signed_webhook(public_client, "esign", conflict_id, webhook_payload).status_code == 200
    )
    assert (
        post_signed_webhook(
            public_client,
            "esign",
            conflict_id,
            {**webhook_payload, "status": "DECLINED"},
        ).status_code
        == 409
    )
    contract.refresh_from_db()
    contract_time = contract.status_occurred_at
    old_contract_event = {
        **webhook_payload,
        "status": "DECLINED",
        "occurred_at": (contract_time - timedelta(seconds=1)).isoformat(),
    }
    old_contract_response = post_signed_webhook(
        public_client, "esign", "esign-old-declined", old_contract_event
    )
    assert old_contract_response.status_code == 200
    assert old_contract_response.data["classification"] == "IGNORED_OLD_EVENT"
    contract.refresh_from_db()
    assert contract.status == "SIGNED"

    failed = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "payment",
            "event_id": "payment-failed-1",
            "payload": {"external_id": payment.external_id, "status": "FAILED"},
        },
        format="json",
        **headers,
    )
    assert failed.status_code == 200
    assert (
        owner_client.post(
            reverse("transaction-provider-action", args=["ORDER", "outage"]), {}, **headers
        ).status_code
        == 200
    )
    succeeded = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "payment",
            "event_id": "payment-success-1",
            "payload": {"external_id": payment.external_id, "status": "SUCCEEDED"},
        },
        format="json",
        **headers,
    )
    assert succeeded.status_code == 200, succeeded.data
    payment.refresh_from_db()
    assert payment.status == "SUCCEEDED"
    payment_down_event = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "payment",
            "event_id": "payment-late-failed",
            "occurred_at": (payment.status_occurred_at + timedelta(milliseconds=1)).isoformat(),
            "payload": {"external_id": payment.external_id, "status": "FAILED"},
        },
        format="json",
        **headers,
    )
    assert payment_down_event.status_code == 200
    assert payment_down_event.data["classification"] == "IGNORED_INVALID_TRANSITION"
    payment.refresh_from_db()
    assert payment.status == "SUCCEEDED"
    order_step = OrchestrationStep.objects.get(version=version, step="ORDER_CREATE")
    assert order_step.status == "FAILED" and order_step.last_error
    assert ExternalOrder.objects.filter(version=version).count() == 0
    assert WebhookReceipt.objects.get(event_id="payment-success-1").status == "PROCESSED"

    owner_client.post(
        reverse("transaction-provider-action", args=["ORDER", "recover"]), {}, **headers
    )
    retried = owner_client.post(
        reverse("transaction-step-retry", args=[order_step.id]), {}, **headers
    )
    assert retried.status_code == 200, retried.data
    assert retried.data["state"] == "succeeded"
    assert ExternalOrder.objects.filter(version=version).count() == 1
    shipment = Shipment.objects.get(order__version=version)
    order = ExternalOrder.objects.get(version=version)
    order_list = owner_client.get(reverse("fulfillment-order-list"), **headers)
    assert order_list.status_code == 200 and order_list.data["count"] == 1
    order_detail = owner_client.get(reverse("fulfillment-order-detail", args=[order.id]), **headers)
    assert order_detail.status_code == 200
    assert order_detail.data["order"]["shipments"][0]["id"] == str(shipment.id)
    version_response = owner_client.get(
        reverse("quote-version-detail", args=[quote.id, 1]), **headers
    )
    assert version_response.data["contract"]["id"] == str(contract.id)
    assert version_response.data["payments"][0]["id"] == str(payment.id)
    assert version_response.data["external_order"]["id"] == str(order.id)
    assert version_response.data["external_order"]["shipments"]
    replay = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "payment",
            "event_id": "payment-success-1",
            "payload": {"external_id": payment.external_id, "status": "SUCCEEDED"},
        },
        format="json",
        **headers,
    )
    assert replay.data["state"] == "duplicate"
    assert ExternalOrder.objects.filter(version=version).count() == 1

    delivered_at = timezone.now()
    for index, carrier_status in enumerate(("PICKED_UP", "IN_TRANSIT", "DELIVERED"), 1):
        moved = owner_client.post(
            reverse("transaction-sandbox-event"),
            {
                "provider": "carrier",
                "event_id": f"carrier-{carrier_status.lower()}",
                "occurred_at": (delivered_at + timedelta(milliseconds=index)).isoformat(),
                "payload": {"external_id": shipment.external_id, "status": carrier_status},
            },
            format="json",
            **headers,
        )
        assert moved.status_code == 200, moved.data
    out_of_order = owner_client.post(
        reverse("transaction-sandbox-event"),
        {
            "provider": "carrier",
            "event_id": "carrier-old-transit",
            "occurred_at": (delivered_at - timedelta(seconds=1)).isoformat(),
            "payload": {"external_id": shipment.external_id, "status": "IN_TRANSIT"},
        },
        format="json",
        **headers,
    )
    assert out_of_order.status_code == 200
    assert out_of_order.data["classification"] == "IGNORED_OLD_EVENT"
    shipment.refresh_from_db()
    assert shipment.status == "DELIVERED"
    for provider, event_id, classification in (
        ("esign", "esign-old-declined", "IGNORED_OLD_EVENT"),
        ("payment", "payment-late-failed", "IGNORED_INVALID_TRANSITION"),
        ("carrier", "carrier-old-transit", "IGNORED_OLD_EVENT"),
    ):
        evidence = TransactionTimelineEvent.objects.get(
            organization=context["organization"],
            dedupe_key=f"webhook:{provider}:{event_id}:ignored",
        )
        assert evidence.event_type == "STATUS_UPDATE_IGNORED"
        assert evidence.details["classification"] == classification
        assert evidence.details["downstream_triggered"] is False
    assert (
        ExternalEntityMapping.objects.filter(
            organization=context["organization"], entity_type="CONTACT"
        ).count()
        == 1
    )
    assert (
        ExternalEntityMapping.objects.filter(
            organization=context["organization"], entity_type="DEAL"
        ).count()
        == 1
    )
    timeline_response = owner_client.get(
        reverse("inquiry-transaction-timeline", args=[context["inquiry"].id]), **headers
    )
    assert timeline_response.status_code == 200
    assert timeline_response.data["assigned_to"]["email"] == context["sales"].email
    assert any(item["external_id"] for item in timeline_response.data["events"])
    assert any(
        item["event_type"] == "ORCHESTRATION_FAILED" for item in timeline_response.data["events"]
    )
    downstream_types = {
        "CONTRACT_SENT",
        "CONTRACT_STATUS",
        "PAYMENT_CREATED",
        "PAYMENT_STATUS",
        "ORDER_CREATED",
        "SHIPMENT_STATUS",
        "CRM_SYNCED",
        "STATUS_UPDATE_IGNORED",
    }
    downstream_events = [
        item for item in timeline_response.data["events"] if item["event_type"] in downstream_types
    ]
    assert downstream_events
    assert all(item["details"].get("quote_version") == 1 for item in downstream_events)
    inquiry_detail = owner_client.get(
        reverse("inquiry-detail", args=[context["inquiry"].id]), **headers
    )
    assert str(inquiry_detail.data["accepted_quote"]["total_amount"]) == "12200.00"
    attribution = owner_client.get(reverse("attribution-summary"), **headers)
    assert attribution.data["authoritative_revenue"]["amounts_by_currency"] == {"USD": "12200.00"}

    missing_payload = {
        "organization_id": str(context["organization"].id),
        "external_id": "PAY-LATE-RETRY",
        "status": "FAILED",
        "occurred_at": timezone.now().isoformat(),
    }
    first_failed = post_signed_webhook(
        APIClient(), "payment", "payment-retry-same-event", missing_payload
    )
    assert first_failed.status_code == 202
    assert first_failed.data["classification"] == "FAILED_RETRYABLE"
    assert first_failed.data["attempt_count"] == 1
    PaymentAttempt.objects.create(
        organization=context["organization"],
        version=version,
        external_id="PAY-LATE-RETRY",
        attempt_number=2,
        amount="10.00",
        currency="USD",
        status="PENDING",
        status_occurred_at=timezone.now() - timedelta(seconds=1),
    )
    retried_same_event = post_signed_webhook(
        APIClient(), "payment", "payment-retry-same-event", missing_payload
    )
    assert retried_same_event.status_code == 200
    assert retried_same_event.data["classification"] == "APPLIED"
    assert retried_same_event.data["attempt_count"] == 2
    assert (
        post_signed_webhook(
            APIClient(), "payment", "payment-retry-same-event", missing_payload
        ).data["classification"]
        == "DUPLICATE"
    )

    pending_refund = PaymentAttempt.objects.create(
        organization=context["organization"],
        version=version,
        external_id="PAY-PENDING-REFUND",
        attempt_number=3,
        amount="10.00",
        currency="USD",
        status="PENDING",
        status_occurred_at=timezone.now() - timedelta(seconds=1),
    )
    refund_payload = {
        "organization_id": str(context["organization"].id),
        "external_id": pending_refund.external_id,
        "status": "REFUNDED",
        "occurred_at": timezone.now().isoformat(),
    }
    invalid_refund = post_signed_webhook(
        APIClient(), "payment", "payment-invalid-refund", refund_payload
    )
    assert invalid_refund.data["classification"] == "IGNORED_INVALID_TRANSITION"
    pending_refund.refresh_from_db()
    assert pending_refund.status == "PENDING"
    refund_evidence = TransactionTimelineEvent.objects.get(
        organization=context["organization"],
        dedupe_key="webhook:payment:payment-invalid-refund:ignored",
    )
    assert refund_evidence.external_id == pending_refund.external_id

    manual_shipment = Shipment.objects.create(
        organization=context["organization"],
        order=order,
        external_id="SHP-MANUAL-SECOND",
        tracking_number="MANUAL-2",
        status="CREATED",
        status_rank=10,
        occurred_at=timezone.now() - timedelta(seconds=1),
        history=[],
    )
    manual_move = owner_client.post(
        reverse("shipment-manual", args=[manual_shipment.id]),
        {"status": "PICKED_UP", "note": "仓库电话确认"},
        format="json",
        **headers,
    )
    assert manual_move.status_code == 200
    assert TransactionTimelineEvent.objects.filter(
        inquiry=context["inquiry"],
        event_type="SHIPMENT_STATUS",
        entity_id=manual_shipment.id,
        details__source="MANUAL",
    ).exists()
    assert OrchestrationStep.objects.filter(
        version=version, step="CRM_PICKED_UP", status="SUCCEEDED"
    ).exists()
    # A second parcel's manual pickup must not regress a deal already marked delivered.
    assert (
        ExternalEntityMapping.objects.get(
            organization=context["organization"], entity_type="DEAL"
        ).sync_status
        == "DELIVERED"
    )


@pytest.mark.django_db
def test_buyer_reject_is_authoritative_and_does_not_mark_inquiry_won(transaction_context):
    quote, token = create_and_send_quote(transaction_context)
    rejected = APIClient().post(
        reverse("public-quote-decision", args=[token, "reject"]),
        {"note": "价格超出预算"},
        format="json",
        HTTP_IDEMPOTENCY_KEY="buyer-reject",
    )
    assert rejected.status_code == 200
    quote.refresh_from_db()
    transaction_context["inquiry"].refresh_from_db()
    assert quote.status == "REJECTED"
    assert transaction_context["inquiry"].status != "WON"
    opposite = APIClient().post(
        reverse("public-quote-decision", args=[token, "accept"]),
        {},
        HTTP_IDEMPOTENCY_KEY="opposite-after-reject",
    )
    assert opposite.status_code == 400
    owner_client, headers = client_for(transaction_context, "owner")
    revised = owner_client.post(
        reverse("quote-lifecycle", args=[quote.id, "revise"]),
        quote_payload(transaction_context, unit_price="63.00"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="revise-after-buyer-reject",
        **headers,
    )
    assert revised.status_code == 201
    quote.refresh_from_db()
    assert quote.buyer_token_hash == ""
    assert APIClient().get(reverse("public-quote", args=[token])).status_code == 404


@pytest.mark.django_db
def test_sent_quote_requires_owner_withdraw_before_revision(transaction_context):
    context = transaction_context
    quote, token = create_and_send_quote(context)
    sales_client, headers = client_for(context, "sales")
    assert (
        sales_client.post(
            reverse("quote-versions", args=[quote.id]),
            quote_payload(context, unit_price="61"),
            format="json",
            HTTP_IDEMPOTENCY_KEY="sales-silent-v2",
            **headers,
        ).status_code
        == 400
    )
    owner_client, headers = client_for(context, "owner")
    assert (
        owner_client.post(
            reverse("quote-lifecycle", args=[quote.id, "revise"]),
            quote_payload(context, unit_price="61"),
            format="json",
            HTTP_IDEMPOTENCY_KEY="revise-before-withdraw",
            **headers,
        ).status_code
        == 400
    )
    withdrawn = owner_client.post(
        reverse("quote-lifecycle", args=[quote.id, "withdraw"]),
        {},
        format="json",
        HTTP_IDEMPOTENCY_KEY="owner-withdraw-v1",
        **headers,
    )
    assert withdrawn.status_code == 200, withdrawn.data
    assert APIClient().get(reverse("public-quote", args=[token])).status_code == 404
    quote.refresh_from_db()
    v1 = quote.versions.get(version=1)
    assert quote.status == "WITHDRAWN"
    assert quote.buyer_token_hash == ""
    assert quote.withdrawn_by == context["owner"]
    assert v1.status == "WITHDRAWN" and v1.frozen_at is not None
    revised = owner_client.post(
        reverse("quote-lifecycle", args=[quote.id, "revise"]),
        quote_payload(context, unit_price="61"),
        format="json",
        HTTP_IDEMPOTENCY_KEY="owner-revise-after-withdraw",
        **headers,
    )
    assert revised.status_code == 201, revised.data
    assert revised.data["version"] == 2
    assert revised.data["status"] == "DRAFT"
    v1.refresh_from_db()
    assert v1.status == "WITHDRAWN" and v1.frozen_at is not None


@pytest.mark.django_db
def test_quote_pdf_supports_chinese_multipage_and_is_deterministic(transaction_context):
    context = transaction_context
    context["product"].name = confirmed("工业电机中文型号")
    context["product"].save(update_fields=["name", "updated_at"])
    payload = quote_payload(context, unit_price="60")
    payload["payment_terms"] = "签署合同后支付百分之三十定金，发货前付清余款"
    payload["notes"] = "中文报价备注：包装、验货和交期以本版本为准。"
    payload["lines"] = [dict(payload["lines"][0]) for _ in range(75)]
    sales_client, headers = client_for(context, "sales")
    created = sales_client.post(
        reverse("inquiry-quotes", args=[context["inquiry"].id]),
        payload,
        format="json",
        HTTP_IDEMPOTENCY_KEY="multipage-quote",
        **headers,
    )
    assert created.status_code == 201, created.data
    quote = Quote.objects.get(id=created.data["id"])
    assert (
        sales_client.post(
            reverse("quote-submit-approval", args=[quote.id]), {}, **headers
        ).status_code
        == 200
    )
    owner_client, headers = client_for(context, "owner")
    assert (
        owner_client.post(
            reverse("quote-approve", args=[quote.id]), {"comment": "批准多页报价"}, **headers
        ).status_code
        == 200
    )
    sent = owner_client.post(
        reverse("quote-send", args=[quote.id]),
        {},
        HTTP_IDEMPOTENCY_KEY="send-multipage",
        **headers,
    )
    assert sent.status_code == 200, sent.data
    version = quote.versions.get(version=1)
    content = bytes(version.pdf_content)
    reader = PdfReader(BytesIO(content))
    extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert len(reader.pages) >= 2
    assert "Showra 正式报价单" in extracted
    assert "工业电机中文型号" in extracted
    assert "中文报价备注" in extracted
    assert LocalQuoteDocumentProvider.generate(version) == content


@pytest.mark.django_db
def test_crm_stage_is_whitelisted_monotonic_and_ignored_updates_are_evidence(
    transaction_context,
):
    context = transaction_context
    owner_client, headers = client_for(context, "owner")
    configured = owner_client.post(
        reverse("transaction-providers"),
        {"kind": "CRM", "enabled": True},
        format="json",
        **headers,
    )
    assert configured.status_code == 201
    quote, _ = create_and_send_quote(context)
    mapping = ExternalEntityMapping.objects.get(
        organization=context["organization"], entity_type="DEAL"
    )
    delivered_at = timezone.now()
    delivered = owner_client.post(
        reverse("crm-sync"),
        {
            "quote_id": str(quote.id),
            "stage": "DELIVERED",
            "occurred_at": delivered_at.isoformat(),
        },
        format="json",
        **headers,
    )
    assert delivered.status_code == 200
    assert delivered.data["classification"] == "APPLIED"
    mapping.refresh_from_db()
    assert mapping.sync_status == "DELIVERED"
    assert mapping.status_occurred_at == delivered_at

    manual_regression = owner_client.post(
        reverse("crm-sync"),
        {
            "quote_id": str(quote.id),
            "stage": "PAID",
            "occurred_at": (delivered_at + timedelta(seconds=1)).isoformat(),
        },
        format="json",
        **headers,
    )
    assert manual_regression.status_code == 200
    assert manual_regression.data["classification"] == "IGNORED_INVALID_TRANSITION"
    invalid_stage = owner_client.post(
        reverse("crm-sync"),
        {"quote_id": str(quote.id), "stage": "ARBITRARY"},
        format="json",
        **headers,
    )
    assert invalid_stage.status_code == 400

    scenarios = [
        ("crm-old", "DELIVERED", delivered_at - timedelta(seconds=1), "IGNORED_OLD_EVENT"),
        (
            "crm-regression",
            "PICKED_UP",
            delivered_at + timedelta(seconds=2),
            "IGNORED_INVALID_TRANSITION",
        ),
        (
            "crm-no-change",
            "DELIVERED",
            delivered_at + timedelta(seconds=3),
            "IGNORED_NO_CHANGE",
        ),
    ]
    for event_id, stage, occurred_at, classification in scenarios:
        response = post_signed_webhook(
            APIClient(),
            "crm",
            event_id,
            {
                "organization_id": str(context["organization"].id),
                "external_id": mapping.external_id,
                "status": stage,
                "occurred_at": occurred_at.isoformat(),
            },
        )
        assert response.status_code == 200
        assert response.data["classification"] == classification
        evidence = TransactionTimelineEvent.objects.get(
            organization=context["organization"],
            dedupe_key=f"webhook:crm:{event_id}:ignored",
        )
        assert evidence.event_type == "STATUS_UPDATE_IGNORED"
        assert evidence.external_id == mapping.external_id
        assert evidence.details["classification"] == classification
        assert evidence.details["downstream_triggered"] is False
    mapping.refresh_from_db()
    assert mapping.sync_status == "DELIVERED"
    assert mapping.status_occurred_at == delivered_at
