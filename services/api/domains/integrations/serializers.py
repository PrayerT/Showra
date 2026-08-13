from urllib.parse import urlparse

from rest_framework import serializers

from .config_security import find_sensitive_config_keys, redact_sensitive_config
from .models import (
    ExternalSkuMapping,
    ExternalSystemConnection,
    IntegrationMappingError,
    IntegrationSyncRun,
    IntegrationWebhookInbox,
    InventoryAlert,
    InventoryAlertRule,
    InventoryDisplayPolicy,
    InventorySnapshot,
)
from .secret_store import get_secret_store


class ExternalSystemConnectionSerializer(serializers.ModelSerializer):
    mapping_count = serializers.IntegerField(read_only=True, default=0)
    snapshot_count = serializers.IntegerField(read_only=True, default=0)
    sync_run_count = serializers.IntegerField(read_only=True, default=0)
    credentials = serializers.JSONField(write_only=True, required=False)
    credentials_configured = serializers.SerializerMethodField()

    class Meta:
        model = ExternalSystemConnection
        exclude = ["organization", "secret_ref"]
        read_only_fields = [
            "last_sync_at",
            "last_success_at",
            "last_error_at",
            "last_error_code",
            "tested_at",
            "activated_at",
            "cursor",
            "retry_count",
            "next_retry_at",
            "last_health",
            "schedule_enabled",
            "schedule_interval_minutes",
            "next_scheduled_at",
        ]

    def get_credentials_configured(self, instance):
        return bool(instance.secret_ref)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["config"] = redact_sensitive_config(data.get("config", {}))
        return data

    def validate_credentials(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("连接凭据必须是对象。")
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
        previous_warehouses = list((instance.config or {}).get("selected_warehouse_ids", []))
        credentials = validated_data.pop("credentials", None)
        connection = super().update(instance, validated_data)
        current_warehouses = list((connection.config or {}).get("selected_warehouse_ids", []))
        if previous_warehouses != current_warehouses:
            connection.cursor = ""
            connection.save(update_fields=["cursor", "updated_at"])
        if credentials is not None:
            connection.secret_ref = get_secret_store().put(
                organization=connection.organization,
                payload=credentials,
                ref=connection.secret_ref or None,
            )
            connection.save(update_fields=["secret_ref", "updated_at"])
        return connection

    def validate_config(self, value):
        exposed = find_sensitive_config_keys(value)
        if exposed:
            raise serializers.ValidationError(
                "普通连接配置不能保存明文密钥，请填写 credentials 凭据字段：" + ", ".join(exposed)
            )
        return value

    def validate(self, attrs):
        attrs = super().validate(attrs)
        provider_key = attrs.get(
            "provider_key",
            self.instance.provider_key if self.instance is not None else "",
        )
        config = attrs.get(
            "config",
            self.instance.config if self.instance is not None else {},
        )
        if provider_key == "inventree":
            parsed = urlparse(str((config or {}).get("base_url", "")))
            if parsed.username is not None or parsed.password is not None:
                raise serializers.ValidationError(
                    {"config": {"base_url": "InvenTree 地址不能包含用户名或密码。"}}
                )
            if parsed.query or parsed.fragment:
                raise serializers.ValidationError(
                    {"config": {"base_url": "InvenTree 地址不能包含查询参数或片段。"}}
                )
        return attrs


class ExternalSkuMappingSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_id = serializers.UUIDField(source="variant.product_id", read_only=True)

    class Meta:
        model = ExternalSkuMapping
        exclude = ["organization"]
        read_only_fields = [
            "connection",
            "sync_status",
            "last_exported_at",
            "last_imported_at",
            "last_error_code",
        ]


class ExternalSkuMappingCreateSerializer(serializers.Serializer):
    variant_id = serializers.UUIDField()
    external_sku_id = serializers.CharField(max_length=255)
    external_product_id = serializers.CharField(max_length=255, required=False, allow_blank=True)


class InventorySnapshotSerializer(serializers.ModelSerializer):
    sku = serializers.CharField(source="variant.sku", read_only=True)
    product_id = serializers.UUIDField(source="variant.product_id", read_only=True)

    class Meta:
        model = InventorySnapshot
        exclude = ["organization", "raw_payload"]


class InventoryDisplayPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = InventoryDisplayPolicy
        exclude = ["organization"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_stale_after_minutes(self, value):
        if value < 5 or value > 43200:
            raise serializers.ValidationError("陈旧阈值必须在 5 分钟到 30 天之间。")
        return value


class IntegrationSyncRunSerializer(serializers.ModelSerializer):
    initiated_by_email = serializers.EmailField(
        source="initiated_by.email", read_only=True, allow_null=True
    )

    class Meta:
        model = IntegrationSyncRun
        exclude = ["organization"]


class IntegrationSyncRequestSerializer(serializers.Serializer):
    mode = serializers.ChoiceField(
        choices=("ASYNC", "IMMEDIATE"),
        default="ASYNC",
    )
    auto_map_exact_skus = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if attrs["auto_map_exact_skus"] and attrs["mode"] != "IMMEDIATE":
            raise serializers.ValidationError(
                {"auto_map_exact_skus": "自动精确映射仅支持 IMMEDIATE 同步模式。"}
            )
        return attrs


class IntegrationScheduleSerializer(serializers.Serializer):
    enabled = serializers.BooleanField()
    interval_minutes = serializers.IntegerField(min_value=5, max_value=1440)


class IntegrationMappingErrorSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationMappingError
        exclude = ["organization", "payload"]


class IntegrationWebhookInboxSerializer(serializers.ModelSerializer):
    class Meta:
        model = IntegrationWebhookInbox
        exclude = ["organization", "payload"]


class InventoryAlertRuleSerializer(serializers.ModelSerializer):
    class Meta:
        model = InventoryAlertRule
        exclude = ["organization"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_connection(self, value):
        request = self.context.get("request")
        if value is not None and (
            request is None or value.organization_id != request.organization.id
        ):
            raise serializers.ValidationError("连接不属于当前企业。")
        return value

    def validate(self, attrs):
        rule_type = attrs.get("type", getattr(self.instance, "type", None))
        if (
            rule_type == "LOW_STOCK"
            and attrs.get("threshold", getattr(self.instance, "threshold", 0)) < 0
        ):
            raise serializers.ValidationError({"threshold": "库存阈值不能为负数。"})
        stale = attrs.get(
            "stale_after_minutes",
            getattr(self.instance, "stale_after_minutes", 60),
        )
        if not 5 <= stale <= 43200:
            raise serializers.ValidationError(
                {"stale_after_minutes": "陈旧阈值必须在 5 分钟到 30 天之间。"}
            )
        return attrs


class InventoryAlertSerializer(serializers.ModelSerializer):
    rule_name = serializers.CharField(source="rule.name", read_only=True)
    sku = serializers.CharField(source="variant.sku", read_only=True, allow_null=True)
    assigned_to_email = serializers.EmailField(
        source="assigned_to.email", read_only=True, allow_null=True
    )
    assigned_by_email = serializers.EmailField(
        source="assigned_by.email", read_only=True, allow_null=True
    )

    class Meta:
        model = InventoryAlert
        exclude = ["organization"]
