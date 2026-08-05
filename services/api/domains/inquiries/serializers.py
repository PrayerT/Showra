from rest_framework import serializers

from domains.products.serializers import ProductSerializer

from .models import BuyerContact, Inquiry, InquiryActivity, InquiryItem, InquiryNote, Lead


class BuyerContactSerializer(serializers.ModelSerializer):
    class Meta:
        model = BuyerContact
        exclude = ["organization"]

    def validate(self, attrs):
        if not attrs.get("email") and not attrs.get("phone"):
            raise serializers.ValidationError("邮箱和电话/WhatsApp 至少填写一项。")
        return attrs


class InquiryItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    product_id = serializers.UUIDField(write_only=True)
    variant_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = InquiryItem
        exclude = ["organization", "inquiry", "variant"]


class InquiryNoteSerializer(serializers.ModelSerializer):
    author_email = serializers.EmailField(source="author.email", read_only=True)

    class Meta:
        model = InquiryNote
        exclude = ["organization", "inquiry", "author"]


class InquiryActivitySerializer(serializers.ModelSerializer):
    actor_email = serializers.EmailField(source="actor.email", read_only=True)
    next_follow_up_at = serializers.DateTimeField(
        required=True,
        allow_null=False,
        error_messages={
            "required": "必须安排下次跟进时间。",
            "null": "必须安排下次跟进时间。",
            "invalid": "下次跟进时间格式无效。",
        },
    )

    class Meta:
        model = InquiryActivity
        exclude = ["organization", "inquiry", "actor"]
        read_only_fields = ["created_at", "updated_at"]

    def validate(self, attrs):
        if not str(attrs.get("result", "")).strip() and not str(attrs.get("note", "")).strip():
            raise serializers.ValidationError("联系结果和备注至少填写一项。")
        return attrs


class InquirySerializer(serializers.ModelSerializer):
    contact = BuyerContactSerializer()
    items = InquiryItemSerializer(many=True)
    notes = InquiryNoteSerializer(many=True, read_only=True)
    activities = InquiryActivitySerializer(many=True, read_only=True)
    assigned_to_email = serializers.EmailField(source="assigned_to.email", read_only=True)
    transaction_timeline = serializers.SerializerMethodField()
    accepted_quote = serializers.SerializerMethodField()

    def get_transaction_timeline(self, obj):
        if not hasattr(obj, "transaction_events"):
            return []
        return [
            {
                "id": str(event.id),
                "event_type": event.event_type,
                "title": event.title,
                "status": event.status,
                "entity_type": event.entity_type,
                "entity_id": str(event.entity_id) if event.entity_id else None,
                "external_id": event.external_id,
                "details": event.details,
                "occurred_at": event.occurred_at,
                "actor_email": event.actor.email if event.actor else None,
            }
            for event in obj.transaction_events.all()
        ]

    def get_accepted_quote(self, obj):
        quote = next((item for item in obj.quotes.all() if item.accepted_version_id), None)
        if not quote:
            return None
        version = quote.accepted_version
        return {
            "quote_id": str(quote.id),
            "number": quote.number,
            "version": version.version,
            "total_amount": version.total_amount,
            "currency": version.currency,
            "accepted_at": version.buyer_decided_at,
            "snapshot_hash": version.snapshot_hash,
        }

    class Meta:
        model = Inquiry
        exclude = ["organization"]
        read_only_fields = [
            "number",
            "intent_score",
            "signal_summary",
            "attribution_source",
            "attribution_campaign",
            "attribution_owner_id",
            "attribution_owner_label",
            "attribution_link_id",
            "attribution_page_id",
            "attribution_page_name",
            "attribution_captured_at",
        ]


class PublicInquirySerializer(serializers.Serializer):
    public_slug = serializers.SlugField(required=False)
    share_token = serializers.CharField(required=False)
    page_password = serializers.CharField(required=False, allow_blank=True, write_only=True)
    access_token = serializers.CharField(required=False, allow_blank=True, write_only=True)
    buyer_session_id = serializers.UUIDField(required=False, allow_null=True)
    contact = BuyerContactSerializer()
    items = InquiryItemSerializer(many=True, min_length=1, max_length=50)
    transaction_mode = serializers.ChoiceField(
        choices=["QUOTE_REQUEST", "DRAFT_ORDER"], default="QUOTE_REQUEST"
    )
    target_delivery = serializers.DateField(required=False, allow_null=True)
    destination = serializers.CharField(max_length=255, required=False, allow_blank=True)
    requirements = serializers.CharField(required=False, allow_blank=True)
    trade_terms = serializers.CharField(max_length=80, required=False, allow_blank=True)


class InquiryStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=Inquiry._meta.get_field("status").choices,
        required=False,
    )
    assigned_to_id = serializers.IntegerField(required=False, allow_null=True, min_value=1)
    next_follow_up_at = serializers.DateTimeField(required=False, allow_null=True)
    lost_reason = serializers.CharField(required=False, allow_blank=True)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("至少提供一个要更新的字段。")
        return attrs


class LeadSerializer(serializers.ModelSerializer):
    contact = BuyerContactSerializer(read_only=True)
    inquiry_number = serializers.CharField(source="inquiry.number", read_only=True)

    class Meta:
        model = Lead
        exclude = ["organization"]
