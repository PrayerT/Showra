from rest_framework import serializers

from .models import (
    OutboundClaim,
    OutboundClaimStatus,
    OutboundClaimType,
    ProductPromotionProfile,
)


class PromotionEvidenceRefSerializer(serializers.Serializer):
    evidence_id = serializers.UUIDField()
    content_hash = serializers.RegexField(r"^sha256:[0-9a-f]{64}$")


class PromotionClaimDraftSerializer(serializers.Serializer):
    claim_key = serializers.SlugField(max_length=120)
    claim_type = serializers.ChoiceField(choices=OutboundClaimType.values)
    language = serializers.CharField(max_length=16, default="zh-CN")
    draft_text = serializers.CharField(allow_blank=False)
    evidence_refs = PromotionEvidenceRefSerializer(many=True, min_length=1)


class PromotionProfileDraftSerializer(serializers.Serializer):
    draft_document = serializers.JSONField()
    claims = PromotionClaimDraftSerializer(many=True, min_length=1)
    generation_job_id = serializers.UUIDField(required=False, allow_null=True)
    model_run_id = serializers.UUIDField(required=False, allow_null=True)
    prompt_version = serializers.CharField(
        max_length=80,
        required=False,
        allow_blank=True,
        default="",
    )

    def validate_draft_document(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("draft_document 必须是对象。")
        return value


class PromotionProfileGenerateSerializer(serializers.Serializer):
    cost_confirmed = serializers.BooleanField()

    def validate_cost_confirmed(self, value):
        if value is not True:
            raise serializers.ValidationError("必须确认本次 AI 草稿生成会产生模型调用费用。")
        return value


class PromotionProfileBatchGenerateSerializer(PromotionProfileGenerateSerializer):
    product_ids = serializers.ListField(
        child=serializers.UUIDField(),
        required=False,
        max_length=50,
    )

    def validate_product_ids(self, values):
        if len(values) != len(set(values)):
            raise serializers.ValidationError("product_ids 不能重复。")
        return values


class PromotionClaimDecisionSerializer(serializers.Serializer):
    claim_id = serializers.UUIDField()
    decision = serializers.ChoiceField(choices=["APPROVE", "REJECT"])
    confirmed_text = serializers.CharField(required=False, allow_blank=False)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=240)

    def validate(self, attrs):
        if attrs["decision"] == "APPROVE" and not attrs.get("confirmed_text"):
            # The domain service may use the draft text when omitted, but requiring
            # an explicit text here makes the enterprise confirmation unambiguous.
            raise serializers.ValidationError(
                {"confirmed_text": "批准 Claim 时必须明确提交最终外发表述。"}
            )
        return attrs


class PromotionProfileConfirmSerializer(serializers.Serializer):
    confirmed_document = serializers.JSONField()
    claim_decisions = PromotionClaimDecisionSerializer(many=True, min_length=1)

    def validate_confirmed_document(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("confirmed_document 必须是对象。")
        return value


class PromotionProfileBatchConfirmItemSerializer(PromotionProfileConfirmSerializer):
    product_id = serializers.UUIDField()
    profile_id = serializers.UUIDField()


class PromotionProfileBatchConfirmSerializer(serializers.Serializer):
    items = PromotionProfileBatchConfirmItemSerializer(
        many=True,
        min_length=1,
        max_length=50,
    )

    def validate_items(self, items):
        product_ids = [item["product_id"] for item in items]
        profile_ids = [item["profile_id"] for item in items]
        if len(product_ids) != len(set(product_ids)):
            raise serializers.ValidationError("同一次批量确认中，每个产品只能提交一个推广档案。")
        if len(profile_ids) != len(set(profile_ids)):
            raise serializers.ValidationError("profile_id 不能重复。")
        return items


class PromotionProfileBatchPublishItemSerializer(serializers.Serializer):
    product_id = serializers.UUIDField()
    profile_id = serializers.UUIDField()


class PromotionProfileBatchPublishSerializer(serializers.Serializer):
    items = PromotionProfileBatchPublishItemSerializer(
        many=True,
        min_length=1,
        max_length=50,
    )
    acknowledge_external_use = serializers.BooleanField()

    def validate_acknowledge_external_use(self, value):
        if value is not True:
            raise serializers.ValidationError("批量发布前必须明确确认这些内容将用于企业外部推广。")
        return value

    def validate_items(self, items):
        product_ids = [item["product_id"] for item in items]
        profile_ids = [item["profile_id"] for item in items]
        if len(product_ids) != len(set(product_ids)):
            raise serializers.ValidationError("同一次批量发布中，每个产品只能发布一个推广档案。")
        if len(profile_ids) != len(set(profile_ids)):
            raise serializers.ValidationError("profile_id 不能重复。")
        return items


class PromotionProfileReasonSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, max_length=240)


class OutboundClaimSerializer(serializers.ModelSerializer):
    class Meta:
        model = OutboundClaim
        fields = [
            "id",
            "ordinal",
            "claim_key",
            "claim_type",
            "language",
            "draft_text",
            "draft_hash",
            "confirmed_text",
            "confirmed_hash",
            "evidence_refs",
            "approval_scope",
            "status",
            "model_run_id",
            "confirmed_by_id",
            "confirmed_at",
            "rejected_by_id",
            "rejected_at",
            "rejection_reason",
            "published_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class ProductPromotionProfileSerializer(serializers.ModelSerializer):
    claims = OutboundClaimSerializer(source="outbound_claims", many=True, read_only=True)

    class Meta:
        model = ProductPromotionProfile
        fields = [
            "id",
            "product_id",
            "version",
            "supersedes_id",
            "source_catalog_snapshot_id",
            "source_truth_hash",
            "schema_version",
            "draft_document",
            "draft_hash",
            "confirmed_document",
            "confirmed_hash",
            "status",
            "generation_job_id",
            "model_run_id",
            "prompt_version",
            "created_by_id",
            "submitted_at",
            "confirmed_by_id",
            "confirmed_at",
            "published_by_id",
            "published_at",
            "published_catalog_snapshot_id",
            "withdrawn_by_id",
            "withdrawn_at",
            "terminal_reason",
            "claims",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class PublishedPromotionProfileSummarySerializer(serializers.ModelSerializer):
    """Safe projection for sales/viewer roles; no rejected drafts or reviewer data."""

    approved_claims = serializers.SerializerMethodField()

    class Meta:
        model = ProductPromotionProfile
        fields = [
            "id",
            "product_id",
            "version",
            "schema_version",
            "confirmed_document",
            "confirmed_hash",
            "status",
            "published_at",
            "published_catalog_snapshot_id",
            "approved_claims",
        ]
        read_only_fields = fields

    def get_approved_claims(self, profile):
        claims = profile.outbound_claims.filter(status=OutboundClaimStatus.PUBLISHED).order_by(
            "ordinal"
        )
        return [
            {
                "claim_id": str(claim.id),
                "key": claim.claim_key,
                "text": claim.confirmed_text,
                "language": claim.language,
                "approval_scope": claim.approval_scope,
            }
            for claim in claims
        ]
