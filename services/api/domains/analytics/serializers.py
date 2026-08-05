from rest_framework import serializers

ALLOWED_EVENT_TYPES = {
    "page_view",
    "product_view",
    "spec_expand",
    "gallery_open",
    "document_download",
    "three_d_interaction",
    "compare_add",
    "inquiry_cart_add",
    "sample_request_start",
    "return_visit_7d",
    "inquiry_submit",
}


class TrackingEventInputSerializer(serializers.Serializer):
    event_id = serializers.UUIDField()
    event_type = serializers.ChoiceField(choices=sorted(ALLOWED_EVENT_TYPES))
    page_id = serializers.UUIDField()
    product_id = serializers.UUIDField(required=False, allow_null=True)
    occurred_at = serializers.DateTimeField()
    payload = serializers.JSONField(required=False)

    def validate_payload(self, value):
        forbidden = {"password", "clipboard", "form_fields", "email", "phone"}
        if forbidden.intersection(value):
            raise serializers.ValidationError("事件中包含禁止追踪的数据。")
        return value


class TrackingBatchSerializer(serializers.Serializer):
    anonymous_id = serializers.CharField(max_length=160)
    share_token = serializers.CharField(max_length=64, required=False, allow_blank=True)
    page_password = serializers.CharField(required=False, allow_blank=True, write_only=True)
    access_token = serializers.CharField(required=False, allow_blank=True, write_only=True)
    events = TrackingEventInputSerializer(many=True, min_length=1, max_length=100)

    def validate(self, attrs):
        page_ids = {str(event["page_id"]) for event in attrs["events"]}
        if len(page_ids) != 1:
            raise serializers.ValidationError("单个批次只能包含同一页面的事件。")
        return attrs
