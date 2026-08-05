from django.conf import settings
from django.db import models

from domains.common.models import OrganizationScopedModel


class Quote(OrganizationScopedModel):
    inquiry = models.ForeignKey(
        "inquiries.Inquiry", on_delete=models.PROTECT, related_name="quotes"
    )
    number = models.CharField(max_length=48)
    status = models.CharField(max_length=24, default="DRAFT")
    current_version = models.PositiveIntegerField(default=1)
    accepted_version = models.ForeignKey(
        "QuoteVersion",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="accepted_for_quotes",
    )
    buyer_token_hash = models.CharField(max_length=64, blank=True)
    buyer_token_expires_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawn_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="withdrawn_quotes",
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "number"], name="unique_org_quote_number"
            )
        ]


class QuoteVersion(OrganizationScopedModel):
    quote = models.ForeignKey(Quote, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=24, default="DRAFT")
    currency = models.CharField(max_length=3, default="USD")
    subtotal = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    shipping_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    total_amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    deposit_percent = models.DecimalField(max_digits=5, decimal_places=2, default=30)
    discount_percent = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    trade_terms = models.CharField(max_length=80, blank=True)
    payment_terms = models.CharField(max_length=255, blank=True)
    validity_days = models.PositiveSmallIntegerField(default=14)
    valid_until = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)
    snapshot_hash = models.CharField(max_length=64, blank=True)
    pdf_content = models.BinaryField(null=True, blank=True)
    pdf_hash = models.CharField(max_length=64, blank=True)
    frozen_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    buyer_decided_at = models.DateTimeField(null=True, blank=True)
    buyer_decision_note = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["quote", "version"], name="unique_quote_version")
        ]
        ordering = ["version"]


class QuoteLine(OrganizationScopedModel):
    version = models.ForeignKey(QuoteVersion, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(
        "products.Product", null=True, blank=True, on_delete=models.SET_NULL
    )
    variant = models.ForeignKey(
        "products.ProductVariant", null=True, blank=True, on_delete=models.SET_NULL
    )
    product_name = models.CharField(max_length=255)
    model_number = models.CharField(max_length=120, blank=True)
    sku = models.CharField(max_length=120, blank=True)
    quantity = models.DecimalField(max_digits=16, decimal_places=3)
    unit_price = models.DecimalField(max_digits=16, decimal_places=2)
    list_unit_price = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    unit_cost = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    moq = models.PositiveIntegerField(default=1)
    lead_time_days = models.PositiveIntegerField(default=0)
    snapshot = models.JSONField(default=dict, blank=True)


class ApprovalPolicy(OrganizationScopedModel):
    name = models.CharField(max_length=120, default="老板审批规则")
    is_active = models.BooleanField(default=True)
    amount_threshold = models.DecimalField(max_digits=16, decimal_places=2, default=10000)
    discount_threshold_percent = models.DecimalField(max_digits=7, decimal_places=2, default=10)
    margin_floor_percent = models.DecimalField(max_digits=7, decimal_places=2, default=15)


class ApprovalRequest(OrganizationScopedModel):
    version = models.OneToOneField(QuoteVersion, on_delete=models.CASCADE, related_name="approval")
    status = models.CharField(max_length=24, default="PENDING")
    reasons = models.JSONField(default=list)
    risk_snapshot = models.JSONField(default=dict)
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="submitted_quote_approvals"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="decided_quote_approvals",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    comment = models.TextField(blank=True)


class TransactionProviderConfig(OrganizationScopedModel):
    kind = models.CharField(max_length=24)
    provider_key = models.CharField(max_length=64)
    enabled = models.BooleanField(default=False)
    environment = models.CharField(max_length=16, default="SANDBOX")
    health_status = models.CharField(max_length=24, default="NOT_TESTED")
    last_health_at = models.DateTimeField(null=True, blank=True)
    failure_mode = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "kind"], name="unique_org_tx_provider")
        ]


class ContractEnvelope(OrganizationScopedModel):
    version = models.OneToOneField(QuoteVersion, on_delete=models.PROTECT, related_name="contract")
    provider = models.CharField(max_length=64, default="mock_esign")
    external_id = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=24, default="CREATED")
    evidence_hash = models.CharField(max_length=64, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    signed_at = models.DateTimeField(null=True, blank=True)
    status_occurred_at = models.DateTimeField(null=True, blank=True)


class PaymentAttempt(OrganizationScopedModel):
    version = models.ForeignKey(QuoteVersion, on_delete=models.PROTECT, related_name="payments")
    provider = models.CharField(max_length=64, default="mock_payment")
    external_id = models.CharField(max_length=120, unique=True)
    attempt_number = models.PositiveIntegerField(default=1)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=24, default="PENDING")
    paid_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    status_occurred_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["version", "attempt_number"], name="unique_payment_attempt"
            )
        ]


class ExternalOrder(OrganizationScopedModel):
    version = models.OneToOneField(
        QuoteVersion, on_delete=models.PROTECT, related_name="external_order"
    )
    provider = models.CharField(max_length=64, default="mock_order")
    external_id = models.CharField(max_length=120, unique=True)
    idempotency_key = models.CharField(max_length=120, unique=True)
    status = models.CharField(max_length=24, default="CREATED")
    created_external_at = models.DateTimeField(null=True, blank=True)


class Shipment(OrganizationScopedModel):
    order = models.ForeignKey(ExternalOrder, on_delete=models.PROTECT, related_name="shipments")
    provider = models.CharField(max_length=64, default="mock_carrier")
    external_id = models.CharField(max_length=120, unique=True)
    tracking_number = models.CharField(max_length=120)
    status = models.CharField(max_length=24, default="CREATED")
    status_rank = models.PositiveSmallIntegerField(default=10)
    occurred_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    history = models.JSONField(default=list)


class ExternalEntityMapping(OrganizationScopedModel):
    provider = models.CharField(max_length=64)
    entity_type = models.CharField(max_length=32)
    internal_id = models.UUIDField()
    external_id = models.CharField(max_length=120)
    sync_status = models.CharField(max_length=24, default="SYNCED")
    last_synced_at = models.DateTimeField(null=True, blank=True)
    status_occurred_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "provider", "entity_type", "internal_id"],
                name="unique_tx_internal_mapping",
            ),
            models.UniqueConstraint(
                fields=["organization", "provider", "entity_type", "external_id"],
                name="unique_tx_external_mapping",
            ),
        ]


class WebhookReceipt(OrganizationScopedModel):
    provider = models.CharField(max_length=32)
    event_id = models.CharField(max_length=160)
    payload_hash = models.CharField(max_length=64)
    occurred_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=32, default="RECEIVED")
    payload = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    signature_verified = models.BooleanField(default=False)
    rejection_reason = models.CharField(max_length=64, blank=True)
    attempt_count = models.PositiveIntegerField(default=1)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    retryable = models.BooleanField(default=False)
    classification = models.CharField(max_length=48, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "provider", "event_id"], name="unique_tx_webhook_event"
            )
        ]


class OrchestrationStep(OrganizationScopedModel):
    version = models.ForeignKey(
        QuoteVersion, on_delete=models.CASCADE, related_name="orchestration_steps"
    )
    step = models.CharField(max_length=32)
    status = models.CharField(max_length=24, default="PENDING")
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True)
    external_id = models.CharField(max_length=120, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["version", "step"], name="unique_quote_orchestration_step"
            )
        ]


class TransactionTimelineEvent(OrganizationScopedModel):
    inquiry = models.ForeignKey(
        "inquiries.Inquiry", on_delete=models.CASCADE, related_name="transaction_events"
    )
    event_type = models.CharField(max_length=64)
    title = models.CharField(max_length=255)
    status = models.CharField(max_length=32, blank=True)
    entity_type = models.CharField(max_length=40, blank=True)
    entity_id = models.UUIDField(null=True, blank=True)
    external_id = models.CharField(max_length=120, blank=True)
    details = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField()
    dedupe_key = models.CharField(max_length=180)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "dedupe_key"], name="unique_tx_timeline_dedupe"
            )
        ]
        ordering = ["occurred_at", "created_at"]
