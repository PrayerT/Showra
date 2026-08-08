from collections.abc import Mapping
from decimal import Decimal

from rest_framework import serializers

SAFE_CTA_CAPABILITIES = (
    "DRAWING_UPLOAD",
    "INQUIRY_SUBMISSION",
    "SAMPLE_REQUEST",
    "SPEC_SELECTION",
    "TECHNICAL_CONFIRMATION",
)
CAPACITY_PERIODS = ("DAY", "WEEK", "MONTH", "QUARTER")


class StrictFieldsSerializer(serializers.Serializer):
    """Reject undeclared input instead of silently discarding security-sensitive keys."""

    def to_internal_value(self, data):
        if not isinstance(data, Mapping):
            raise serializers.ValidationError("请求体必须是对象。")
        unknown = sorted(set(data) - set(self.fields))
        if unknown:
            raise serializers.ValidationError({key: "不允许提交未声明字段。" for key in unknown})
        return super().to_internal_value(data)


class AvailableCapacityDeclarationSerializer(StrictFieldsSerializer):
    quantity = serializers.DecimalField(
        max_digits=18,
        decimal_places=6,
        min_value=Decimal("0.000001"),
        coerce_to_string=False,
    )
    unit = serializers.RegexField(r"^[A-Z][A-Z0-9_.\-/]{0,31}$")
    period = serializers.ChoiceField(choices=CAPACITY_PERIODS)
    as_of = serializers.DateTimeField()
    valid_until = serializers.DateTimeField()

    def validate(self, attrs):
        if attrs["valid_until"] <= attrs["as_of"]:
            raise serializers.ValidationError({"valid_until": "valid_until 必须晚于 as_of。"})
        return attrs


class EnterpriseDeclarationSerializer(StrictFieldsSerializer):
    allowed_regions = serializers.ListField(
        child=serializers.RegexField(r"^[A-Z]{2}(?:-[A-Z0-9]{1,3})?$"),
        min_length=1,
        max_length=32,
    )
    moq = serializers.IntegerField(min_value=1, max_value=2_147_483_647)
    lead_time_days = serializers.IntegerField(min_value=1, max_value=365)
    application_scope = serializers.ListField(
        child=serializers.CharField(min_length=1, max_length=240, trim_whitespace=True),
        min_length=1,
        max_length=24,
    )
    engineering_boundary = serializers.ListField(
        child=serializers.CharField(min_length=1, max_length=240, trim_whitespace=True),
        min_length=1,
        max_length=24,
    )
    available_capacity = AvailableCapacityDeclarationSerializer()
    certification_claim_policy = serializers.ChoiceField(choices=("NO_CLAIM",))
    cta_capabilities = serializers.ListField(
        child=serializers.ChoiceField(choices=SAFE_CTA_CAPABILITIES),
        min_length=1,
        max_length=len(SAFE_CTA_CAPABILITIES),
    )
    price_claim_allowed = serializers.BooleanField()
    delivery_commitment_allowed = serializers.BooleanField()

    @staticmethod
    def _require_unique(attrs, key):
        values = attrs[key]
        if len(values) != len(set(values)):
            raise serializers.ValidationError({key: f"{key} 不能包含重复项。"})

    def validate(self, attrs):
        for key in (
            "allowed_regions",
            "application_scope",
            "engineering_boundary",
            "cta_capabilities",
        ):
            self._require_unique(attrs, key)
        if attrs["price_claim_allowed"] is not False:
            raise serializers.ValidationError(
                {"price_claim_allowed": "企业声明入口不允许批准价格 Claim。"}
            )
        if attrs["delivery_commitment_allowed"] is not False:
            raise serializers.ValidationError(
                {
                    "delivery_commitment_allowed": (
                        "lead_time_days 仅是经营规划边界，不构成订单交期承诺。"
                    )
                }
            )
        return attrs
