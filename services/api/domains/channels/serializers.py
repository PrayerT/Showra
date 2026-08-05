from rest_framework import serializers

from domains.integrations.config_security import (
    find_sensitive_config_keys,
    redact_sensitive_config,
)
from domains.integrations.secret_store import get_secret_store

from .models import (
    ChannelCallbackInbox,
    ChannelConnection,
    ChannelPublication,
    ChannelPublicationItem,
    ChannelPublicationRun,
)


class ChannelConnectionSerializer(serializers.ModelSerializer):
    credentials = serializers.JSONField(write_only=True, required=False)
    credentials_configured = serializers.SerializerMethodField()

    class Meta:
        model = ChannelConnection
        exclude = ["organization", "secret_ref"]
        read_only_fields = [
            "status",
            "last_health",
            "tested_at",
            "activated_at",
            "paused_at",
            "last_error_code",
            "last_error_message",
            "last_error_at",
        ]

    def get_credentials_configured(self, instance):
        return bool(instance.secret_ref)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["config"] = redact_sensitive_config(data.get("config", {}))
        return data

    def validate_provider_key(self, value):
        if value != "mock_channel":
            raise serializers.ValidationError("Sandbox 阶段仅支持 mock_channel。")
        return value

    def validate_credentials(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("渠道凭据必须是对象。")
        return value

    def validate_config(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("渠道配置必须是对象。")
        exposed = find_sensitive_config_keys(value)
        if exposed:
            raise serializers.ValidationError(
                "普通渠道配置不能保存明文密钥，请填写 credentials 凭据字段："
                + ", ".join(exposed)
            )
        return value

    def create(self, validated_data):
        credentials = validated_data.pop("credentials", None)
        connection = super().create(validated_data)
        if credentials is not None:
            connection.secret_ref = get_secret_store().put(
                organization=connection.organization,
                payload=credentials,
            )
            connection.save(update_fields=["secret_ref", "updated_at"])
        return connection

    def update(self, instance, validated_data):
        credentials = validated_data.pop("credentials", None)
        connection = super().update(instance, validated_data)
        if credentials is not None:
            connection.secret_ref = get_secret_store().put(
                organization=connection.organization,
                payload=credentials,
                ref=connection.secret_ref or None,
            )
            connection.save(update_fields=["secret_ref", "updated_at"])
        return connection


class ChannelPublicationItemSerializer(serializers.ModelSerializer):
    sku_list = serializers.SerializerMethodField()

    class Meta:
        model = ChannelPublicationItem
        exclude = ["organization"]

    def get_sku_list(self, item):
        return list(item.product.variants.values_list("sku", flat=True))


class ChannelPublicationRunSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChannelPublicationRun
        exclude = ["organization"]


class ChannelPublicationSerializer(serializers.ModelSerializer):
    items = ChannelPublicationItemSerializer(many=True, read_only=True)
    latest_run = serializers.SerializerMethodField()

    class Meta:
        model = ChannelPublication
        exclude = ["organization"]

    def get_latest_run(self, publication):
        run = publication.runs.order_by("-created_at").first()
        return ChannelPublicationRunSerializer(run).data if run else None


class ChannelCallbackInboxSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChannelCallbackInbox
        exclude = ["organization", "payload"]


class ChannelPublicationRequestSerializer(serializers.Serializer):
    connection_id = serializers.UUIDField()
    page_id = serializers.UUIDField()
    language = serializers.CharField(max_length=16)


class ChannelPublicationActionSerializer(serializers.Serializer):
    publication_id = serializers.UUIDField()
