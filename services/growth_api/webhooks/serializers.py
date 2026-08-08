from rest_framework import serializers


class WebhookIngestionResponseSerializer(serializers.Serializer):
    inbox_id = serializers.UUIDField(read_only=True)
    engagement_event_id = serializers.UUIDField(read_only=True)
    provider_event_id = serializers.CharField(read_only=True)
    event_type = serializers.CharField(read_only=True)
    journey_id = serializers.UUIDField(read_only=True)
    journey_status = serializers.CharField(read_only=True)
    created = serializers.BooleanField(read_only=True)
    replayed = serializers.BooleanField(read_only=True)
    stop_event = serializers.BooleanField(read_only=True)
    stop_latch_id = serializers.UUIDField(read_only=True, allow_null=True)
    suppression_id = serializers.UUIDField(read_only=True, allow_null=True)
    handoff_id = serializers.UUIDField(read_only=True, allow_null=True)
    followup_cancelled = serializers.BooleanField(read_only=True)
