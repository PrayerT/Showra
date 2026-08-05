from rest_framework import serializers

from .models import (
    ApprovalPolicy,
    ApprovalRequest,
    ContractEnvelope,
    ExternalEntityMapping,
    ExternalOrder,
    OrchestrationStep,
    PaymentAttempt,
    Quote,
    QuoteLine,
    QuoteVersion,
    Shipment,
    TransactionProviderConfig,
    TransactionTimelineEvent,
    WebhookReceipt,
)


class QuoteLineSerializer(serializers.ModelSerializer):
    class Meta:
        model = QuoteLine
        exclude = ["organization", "version"]


class ApprovalRequestSerializer(serializers.ModelSerializer):
    submitted_by_email = serializers.EmailField(source="submitted_by.email", read_only=True)
    decided_by_email = serializers.EmailField(source="decided_by.email", read_only=True)

    class Meta:
        model = ApprovalRequest
        exclude = ["organization", "version"]


class QuoteVersionSerializer(serializers.ModelSerializer):
    lines = QuoteLineSerializer(many=True, read_only=True)
    approval = ApprovalRequestSerializer(read_only=True)
    is_frozen = serializers.SerializerMethodField()
    orchestration_steps = serializers.SerializerMethodField()
    contract = serializers.SerializerMethodField()
    payments = serializers.SerializerMethodField()
    external_order = serializers.SerializerMethodField()

    class Meta:
        model = QuoteVersion
        exclude = ["organization", "pdf_content"]

    def get_is_frozen(self, obj):
        return obj.frozen_at is not None or obj.status != "DRAFT"

    def get_orchestration_steps(self, obj):
        return OrchestrationStepSerializer(obj.orchestration_steps.all(), many=True).data

    def get_contract(self, obj):
        try:
            return ContractSerializer(obj.contract).data
        except ContractEnvelope.DoesNotExist:
            return None

    def get_payments(self, obj):
        return PaymentSerializer(obj.payments.all(), many=True).data

    def get_external_order(self, obj):
        try:
            return OrderSerializer(obj.external_order).data
        except ExternalOrder.DoesNotExist:
            return None


class OrchestrationStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrchestrationStep
        exclude = ["organization", "version"]


class PublicQuoteVersionSerializer(serializers.ModelSerializer):
    lines = serializers.SerializerMethodField()

    class Meta:
        model = QuoteVersion
        fields = [
            "version",
            "status",
            "currency",
            "subtotal",
            "tax_amount",
            "shipping_amount",
            "total_amount",
            "deposit_percent",
            "trade_terms",
            "payment_terms",
            "valid_until",
            "notes",
            "snapshot_hash",
            "pdf_hash",
            "lines",
        ]

    def get_lines(self, obj):
        return [
            {
                "product_name": line.product_name,
                "model_number": line.model_number,
                "sku": line.sku,
                "quantity": line.quantity,
                "unit_price": line.unit_price,
                "moq": line.moq,
                "lead_time_days": line.lead_time_days,
            }
            for line in obj.lines.all()
        ]


class QuoteSerializer(serializers.ModelSerializer):
    latest_version = serializers.SerializerMethodField()

    class Meta:
        model = Quote
        exclude = ["organization", "buyer_token_hash"]

    def get_latest_version(self, obj):
        version = obj.versions.order_by("-version").first()
        return QuoteVersionSerializer(version).data if version else None


class ApprovalPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = ApprovalPolicy
        exclude = ["organization"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_amount_threshold(self, value):
        if value < 0:
            raise serializers.ValidationError("金额阈值不能为负数。")
        return value

    def validate_discount_threshold_percent(self, value):
        if not 0 <= value <= 100:
            raise serializers.ValidationError("折扣阈值必须在 0 到 100 之间。")
        return value

    def validate_margin_floor_percent(self, value):
        if not 0 <= value <= 100:
            raise serializers.ValidationError("毛利底线必须在 0 到 100 之间。")
        return value


class ProviderConfigSerializer(serializers.ModelSerializer):
    production_ready = serializers.SerializerMethodField()
    state_label = serializers.SerializerMethodField()

    class Meta:
        model = TransactionProviderConfig
        exclude = ["organization"]
        read_only_fields = ["id", "last_health_at", "created_at", "updated_at"]

    def get_production_ready(self, obj):
        return False

    def get_state_label(self, obj):
        return "Sandbox 已启用" if obj.enabled else "未启用"


class ContractSerializer(serializers.ModelSerializer):
    class Meta:
        model = ContractEnvelope
        exclude = ["organization"]


class PaymentSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentAttempt
        exclude = ["organization"]


class OrderSerializer(serializers.ModelSerializer):
    shipments = serializers.SerializerMethodField()

    class Meta:
        model = ExternalOrder
        exclude = ["organization"]

    def get_shipments(self, obj):
        return ShipmentSerializer(obj.shipments.all(), many=True).data


class ShipmentSerializer(serializers.ModelSerializer):
    class Meta:
        model = Shipment
        exclude = ["organization"]


class MappingSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExternalEntityMapping
        exclude = ["organization"]


class TimelineSerializer(serializers.ModelSerializer):
    actor_email = serializers.EmailField(source="actor.email", read_only=True)

    class Meta:
        model = TransactionTimelineEvent
        exclude = ["organization", "dedupe_key"]


class WebhookReceiptSerializer(serializers.ModelSerializer):
    class Meta:
        model = WebhookReceipt
        exclude = ["organization", "payload"]
