import csv
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Count, Max
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog, OrganizationMember
from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe
from domains.products.models import Product, ProductVariant

from .automation import (
    complete_inventory_sync,
    evaluate_inventory_alerts,
    pull_provider_inventory,
    test_provider_connection,
)
from .managed_inventory import (
    ManagedInventoryError,
    enable_managed_inventory,
    managed_inventory_status,
    managed_inventory_sync_payload,
    run_managed_inventory_sync,
)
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
    MappingSyncStatus,
    SyncRunStatus,
    SyncRunType,
)
from .product_import import import_product_records, parse_product_csv
from .providers import get_inventory_provider
from .providers.base import InventoryProviderError
from .secret_store import SecretStoreError, get_secret_store
from .serializers import (
    ExternalSkuMappingCreateSerializer,
    ExternalSkuMappingSerializer,
    ExternalSystemConnectionSerializer,
    IntegrationMappingErrorSerializer,
    IntegrationScheduleSerializer,
    IntegrationSyncRequestSerializer,
    IntegrationSyncRunSerializer,
    IntegrationWebhookInboxSerializer,
    InventoryAlertRuleSerializer,
    InventoryAlertSerializer,
    InventoryDisplayPolicySerializer,
    InventorySnapshotSerializer,
)
from .services import auto_map_exact_skus, import_inventory_records, parse_inventory_csv
from .tasks import process_inventory_webhook, sync_inventory_connection

WRITE_ROLES = {"OWNER", "ADMIN"}
MANAGED_INVENTORY_WRITE_ROLES = {"OWNER"}


def _safe_csv_text(value):
    text = str(value or "")
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


def _product_import_error_csv(errors):
    response = HttpResponse(
        status=status.HTTP_400_BAD_REQUEST,
        content_type="text/csv; charset=utf-8",
    )
    response["Content-Disposition"] = 'attachment; filename="showra-product-import-errors.csv"'
    response["X-Import-Error-Count"] = str(len(errors))
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(["row", "field", "message", "original_row"])
    for error in errors:
        original_row = error.get("original_row", {})
        writer.writerow(
            [
                error.get("row", ""),
                _safe_csv_text(error.get("field", "__row__")),
                _safe_csv_text(error.get("message", "")),
                _safe_csv_text(json.dumps(original_row, ensure_ascii=False, sort_keys=True)),
            ]
        )
    return response


def _normalize_import_error(error):
    original_row = error.get("original_row", {})
    try:
        row_number = int(error.get("row", 0))
    except (TypeError, ValueError):
        row_number = 0
    return {
        "row": row_number,
        "field": str(error.get("field", "__row__")),
        "message": str(error.get("message", "")),
        "original_row": {str(key): str(value) for key, value in original_row.items()}
        if isinstance(original_row, dict)
        else {},
    }


def _connection_queryset(organization):
    return ExternalSystemConnection.objects.filter(organization=organization).annotate(
        mapping_count=Count("sku_mappings", distinct=True),
        snapshot_count=Count("inventory_snapshots", distinct=True),
        sync_run_count=Count("sync_runs", distinct=True),
    )


def _managed_inventory_error_response(organization, error):
    messages = {
        "MANAGED_INVENTORY_NOT_ENABLED": "请先启用托管仓库。",
        "MANAGED_INVENTORY_SYNC_BUSY": "库存正在同步，请稍后再试。",
        "MANAGED_INVENTORY_UNAVAILABLE": "托管仓库暂时不可用，请重试或联系平台服务人员。",
    }
    return Response(
        {
            "code": error.code,
            "message": messages.get(
                error.code,
                "托管仓库操作失败，请稍后重试。",
            ),
            **managed_inventory_status(organization),
        },
        status=error.http_status,
    )


class ManagedInventoryStatusView(OrganizationContextMixin, APIView):
    def get(self, request):
        return Response(managed_inventory_status(request.organization))


class ManagedInventoryEnableView(OrganizationContextMixin, APIView):
    required_roles = MANAGED_INVENTORY_WRITE_ROLES

    def post(self, request):
        def create():
            try:
                _, run = enable_managed_inventory(
                    organization=request.organization,
                    actor=request.user,
                )
            except ManagedInventoryError as error:
                return _managed_inventory_error_response(request.organization, error)
            return Response(
                {
                    **managed_inventory_status(request.organization),
                    "sync": managed_inventory_sync_payload(run),
                }
            )

        return idempotent_create(request, create, organization=request.organization)


class ManagedInventorySyncView(OrganizationContextMixin, APIView):
    required_roles = MANAGED_INVENTORY_WRITE_ROLES

    def post(self, request):
        def create():
            try:
                run = run_managed_inventory_sync(
                    organization=request.organization,
                    actor=request.user,
                )
            except ManagedInventoryError as error:
                return _managed_inventory_error_response(request.organization, error)
            return Response(
                {
                    **managed_inventory_status(request.organization),
                    "sync": managed_inventory_sync_payload(run),
                }
            )

        return idempotent_create(request, create, organization=request.organization)


class ExternalSystemConnectionListCreateView(OrganizationContextMixin, APIView):
    def get(self, request):
        connections = _connection_queryset(request.organization).order_by("name")
        return Response(ExternalSystemConnectionSerializer(connections, many=True).data)

    def post(self, request):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可创建系统连接。")

        def create():
            serializer = ExternalSystemConnectionSerializer(
                data=request.data,
                context={"request": request},
            )
            serializer.is_valid(raise_exception=True)
            try:
                connection = serializer.save(organization=request.organization)
            except IntegrityError as error:
                raise ValidationError({"name": "连接名称已存在。"}) from error
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="integration.created",
                entity_type="ExternalSystemConnection",
                entity_id=connection.id,
                after=json_safe(ExternalSystemConnectionSerializer(connection).data),
            )
            return Response(
                ExternalSystemConnectionSerializer(connection).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ExternalSystemConnectionDetailView(OrganizationContextMixin, APIView):
    def get_object(self, request, connection_id):
        return get_object_or_404(_connection_queryset(request.organization), id=connection_id)

    def get(self, request, connection_id):
        connection = self.get_object(request, connection_id)
        return Response(ExternalSystemConnectionSerializer(connection).data)

    def patch(self, request, connection_id):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可修改系统连接。")
        connection = self.get_object(request, connection_id)
        before = ExternalSystemConnectionSerializer(connection).data
        serializer = ExternalSystemConnectionSerializer(
            connection,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        connection = serializer.save()
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="integration.updated",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            before=json_safe(before),
            after=json_safe(ExternalSystemConnectionSerializer(connection).data),
        )
        return Response(ExternalSystemConnectionSerializer(connection).data)


class ExternalSystemConnectionTestView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def post(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        now = timezone.now()
        try:
            health = test_provider_connection(connection)
        except (InventoryProviderError, SecretStoreError) as error:
            connection.tested_at = now
            connection.last_error_at = now
            connection.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
            connection.last_health = {"healthy": False, "error_code": connection.last_error_code}
            connection.save(
                update_fields=[
                    "tested_at",
                    "last_error_at",
                    "last_error_code",
                    "last_health",
                    "updated_at",
                ]
            )
            raise ValidationError(
                {"connection": "连接测试失败。", "error_code": connection.last_error_code}
            ) from error
        connection.tested_at = now
        connection.last_error_code = ""
        connection.last_health = health
        connection.save(update_fields=["tested_at", "last_error_code", "last_health", "updated_at"])
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="integration.tested",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            after={"healthy": True, "provider": connection.provider_key},
        )
        return Response({"healthy": True, "health": health})


class ExternalSystemConnectionActivateView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def post(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        try:
            health = test_provider_connection(connection)
        except (InventoryProviderError, SecretStoreError) as error:
            raise ValidationError({"connection": "连接未通过健康检查，不能激活。"}) from error
        now = timezone.now()
        connection.status = "ACTIVE"
        connection.activated_at = now
        connection.tested_at = now
        connection.last_health = health
        connection.last_error_code = ""
        connection.save(
            update_fields=[
                "status",
                "activated_at",
                "tested_at",
                "last_health",
                "last_error_code",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="integration.activated",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            after={"status": "ACTIVE", "provider": connection.provider_key},
        )
        return Response(ExternalSystemConnectionSerializer(connection).data)


class ExternalSystemConnectionSyncView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def post(self, request, connection_id):
        request_serializer = IntegrationSyncRequestSerializer(data=request.data)
        request_serializer.is_valid(raise_exception=True)
        sync_mode = request_serializer.validated_data["mode"]
        should_auto_map = request_serializer.validated_data["auto_map_exact_skus"]
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
            status="ACTIVE",
        )
        if sync_mode == "IMMEDIATE" and connection.provider_key != "inventree":
            raise ValidationError({"mode": "IMMEDIATE 同步当前仅支持 InvenTree 连接。"})

        def create():
            locked_connection = ExternalSystemConnection.objects.select_for_update().get(
                id=connection.id,
                organization=request.organization,
                status="ACTIVE",
            )
            busy = locked_connection.sync_runs.filter(
                status__in=[SyncRunStatus.RUNNING, SyncRunStatus.RETRYING]
            ).exists()
            if busy:
                raise ValidationError({"sync": "该连接已有同步任务正在运行或等待重试。"})
            run = IntegrationSyncRun.objects.create(
                organization=request.organization,
                connection=locked_connection,
                type=SyncRunType.PROVIDER_PULL,
                status=SyncRunStatus.RUNNING,
                initiated_by=request.user,
            )
            if sync_mode == "ASYNC":
                transaction.on_commit(lambda: sync_inventory_connection.delay(str(run.id)))
                return Response(
                    IntegrationSyncRunSerializer(run).data,
                    status=status.HTTP_202_ACCEPTED,
                )

            try:
                pulled = pull_provider_inventory(locked_connection)
                if not isinstance(pulled, dict) or not isinstance(pulled.get("records"), list):
                    raise InventoryProviderError(
                        "Inventory provider returned an invalid pull response",
                        retryable=True,
                        code="INVALID_RESPONSE",
                    )
                records = pulled["records"]
                with transaction.atomic():
                    auto_mappings_created = (
                        auto_map_exact_skus(
                            connection=locked_connection,
                            records=records,
                        )
                        if should_auto_map
                        else 0
                    )
                    result = complete_inventory_sync(
                        run=run,
                        payloads=records,
                        next_cursor=pulled.get("next_cursor"),
                        replace_existing=bool(pulled.get("full_snapshot", False)),
                    )
            except (InventoryProviderError, SecretStoreError) as error:
                now = timezone.now()
                error_code = str(getattr(error, "code", type(error).__name__))[:80]
                locked_connection.last_error_at = now
                locked_connection.last_error_code = error_code
                locked_connection.last_health = {
                    "healthy": False,
                    "error_code": error_code,
                    "checked_at": now.isoformat(),
                }
                locked_connection.save(
                    update_fields=[
                        "last_error_at",
                        "last_error_code",
                        "last_health",
                        "updated_at",
                    ]
                )
                run.status = SyncRunStatus.FAILED
                run.error_summary = {
                    "code": error_code,
                    "message": str(error),
                }
                run.finished_at = now
                run.save(
                    update_fields=[
                        "status",
                        "error_summary",
                        "finished_at",
                        "updated_at",
                    ]
                )
                response_status = (
                    status.HTTP_502_BAD_GATEWAY
                    if isinstance(error, InventoryProviderError) and error.retryable
                    else status.HTTP_400_BAD_REQUEST
                )
                return Response(
                    {
                        "message": "InvenTree 同步失败，请检查连接配置或服务状态后重试。",
                        "error_code": error_code,
                        "run": IntegrationSyncRunSerializer(run).data,
                    },
                    status=response_status,
                )

            run.result = {
                **result,
                "auto_mappings_created": auto_mappings_created,
                "snapshot_count": InventorySnapshot.objects.filter(
                    organization=request.organization,
                    connection=locked_connection,
                ).count(),
            }
            run.save(update_fields=["result", "updated_at"])
            return Response(
                IntegrationSyncRunSerializer(run).data,
                status=status.HTTP_200_OK,
            )

        return idempotent_create(request, create, organization=request.organization)


class ExternalSystemConnectionScheduleView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def get_connection(self, request, connection_id):
        return get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )

    def get(self, request, connection_id):
        connection = self.get_connection(request, connection_id)
        return Response(
            {
                "enabled": connection.schedule_enabled,
                "interval_minutes": connection.schedule_interval_minutes,
                "next_scheduled_at": connection.next_scheduled_at,
            }
        )

    def patch(self, request, connection_id):
        connection = self.get_connection(request, connection_id)
        serializer = IntegrationScheduleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        connection.schedule_enabled = serializer.validated_data["enabled"]
        connection.schedule_interval_minutes = serializer.validated_data["interval_minutes"]
        connection.next_scheduled_at = timezone.now() if connection.schedule_enabled else None
        connection.save(
            update_fields=[
                "schedule_enabled",
                "schedule_interval_minutes",
                "next_scheduled_at",
                "updated_at",
            ]
        )
        return self.get(request, connection_id)


class ExternalSystemConnectionWarehousesView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def get(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        provider = get_inventory_provider(connection.provider_key)
        try:
            credentials = (
                get_secret_store().get(
                    organization=request.organization,
                    ref=connection.secret_ref,
                )
                if connection.secret_ref
                else {}
            )
            warehouses = provider.list_warehouses(
                config=connection.config or {},
                credentials=credentials,
            )
        except (InventoryProviderError, SecretStoreError) as error:
            raise ValidationError({"connection": "无法读取仓库和库位。"}) from error
        return Response({"warehouses": warehouses})


class IntegrationMappingErrorListView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def get(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        errors = IntegrationMappingError.objects.filter(
            organization=request.organization,
            connection=connection,
        )
        if request.query_params.get("status", "OPEN").upper() == "OPEN":
            errors = errors.filter(resolved_at__isnull=True)
        return Response(
            IntegrationMappingErrorSerializer(
                errors.order_by("-last_seen_at")[:500], many=True
            ).data
        )


class IntegrationWebhookEventListView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def get(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        events = IntegrationWebhookInbox.objects.filter(
            organization=request.organization,
            connection=connection,
        ).order_by("-received_at")[:200]
        return Response(IntegrationWebhookInboxSerializer(events, many=True).data)


def _ingest_inventory_webhook(*, connection, event_id, payload, body, timestamp):
    occurred_at = payload.get("occurred_at")
    try:
        occurred = (
            datetime.fromisoformat(str(occurred_at).replace("Z", "+00:00"))
            if occurred_at
            else datetime.fromtimestamp(timestamp, tz=UTC)
        )
    except ValueError as error:
        raise ValidationError({"occurred_at": "Webhook occurred_at is invalid."}) from error
    if timezone.is_naive(occurred):
        raise ValidationError({"occurred_at": "Webhook occurred_at must include timezone."})

    now = timezone.now()
    latest_source = InventorySnapshot.objects.filter(connection=connection).aggregate(
        value=Max("source_updated_at")
    )["value"]
    rejection = None
    if abs((now - occurred).total_seconds()) > 300:
        rejection = "EXPIRED"
    elif latest_source and occurred <= latest_source:
        rejection = "OUT_OF_ORDER"

    try:
        with transaction.atomic():
            inbox = IntegrationWebhookInbox.objects.create(
                organization=connection.organization,
                connection=connection,
                event_id=event_id,
                event_type=str(payload.get("type", "inventory.updated"))[:80],
                occurred_at=occurred,
                payload_hash=hashlib.sha256(body).hexdigest(),
                payload=payload,
                status=rejection or "QUEUED",
                error_code=rejection or "",
            )
            run = None
            if rejection is None:
                run = IntegrationSyncRun.objects.create(
                    organization=connection.organization,
                    connection=connection,
                    type=SyncRunType.WEBHOOK,
                    status=SyncRunStatus.RUNNING,
                )
                inbox.run = run
                inbox.save(update_fields=["run", "updated_at"])
                transaction.on_commit(lambda: process_inventory_webhook.delay(str(inbox.id)))
    except IntegrityError:
        existing = IntegrationWebhookInbox.objects.get(
            connection=connection,
            event_id=event_id,
        )
        incoming_hash = hashlib.sha256(body).hexdigest()
        if existing.payload_hash != incoming_hash:
            AuditLog.objects.create(
                organization=connection.organization,
                action="integration.webhook_event_id_conflict",
                entity_type="IntegrationWebhookInbox",
                entity_id=existing.id,
                before={"event_id": event_id, "payload_hash": existing.payload_hash},
                after={"event_id": event_id, "payload_hash": incoming_hash},
            )
            return Response(
                {
                    "accepted": False,
                    "classification": "EVENT_ID_CONFLICT",
                    "duplicate": False,
                    "event_id": event_id,
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            {
                "accepted": False,
                "classification": "DUPLICATE",
                "duplicate": True,
                "event_id": event_id,
                "original_status": existing.status,
            },
            status=status.HTTP_202_ACCEPTED,
        )
    if rejection:
        return Response(
            {
                "accepted": False,
                "classification": rejection,
                "duplicate": False,
                "event_id": event_id,
            },
            status=status.HTTP_409_CONFLICT,
        )
    return Response(
        {
            "accepted": True,
            "duplicate": False,
            "event_id": event_id,
            "run_id": str(run.id),
        },
        status=status.HTTP_202_ACCEPTED,
    )


def _record_webhook_rejection(*, connection, event_id, body, timestamp, error_code):
    if not event_id or len(event_id) > 160:
        return
    occurred_at = datetime.fromtimestamp(timestamp, tz=UTC)
    IntegrationWebhookInbox.objects.get_or_create(
        organization=connection.organization,
        connection=connection,
        event_id=event_id,
        defaults={
            "event_type": "rejected",
            "occurred_at": occurred_at,
            "payload_hash": hashlib.sha256(body).hexdigest(),
            "payload": {},
            "status": "REJECTED",
            "error_code": error_code,
        },
    )


class PublicInventoryWebhookView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def handle_exception(self, exc):
        if isinstance(exc, AuthenticationFailed):
            return Response(exc.detail, status=status.HTTP_401_UNAUTHORIZED)
        return super().handle_exception(exc)

    def post(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection.objects.select_related("organization"),
            id=connection_id,
            status="ACTIVE",
        )
        timestamp_header = request.headers.get("X-Showra-Timestamp", "")
        event_id = request.headers.get("X-Showra-Event-ID", "").strip()
        signature = request.headers.get("X-Showra-Signature", "").removeprefix("sha256=")
        try:
            timestamp = int(timestamp_header)
        except ValueError as error:
            raise AuthenticationFailed(
                {"code": "EXPIRED", "message": "Webhook timestamp is invalid."}
            ) from error
        if not event_id or len(event_id) > 160:
            raise AuthenticationFailed(
                {"code": "BAD_SIGNATURE", "message": "Webhook event id is invalid."}
            )
        try:
            credentials = get_secret_store().get(
                organization=connection.organization,
                ref=connection.secret_ref,
            )
            webhook_secret = str(credentials["webhook_secret"])
        except (SecretStoreError, KeyError) as error:
            raise AuthenticationFailed(
                {"code": "BAD_SIGNATURE", "message": "Webhook credentials are unavailable."}
            ) from error
        body = request.body
        expected = hmac.new(
            webhook_secret.encode(),
            timestamp_header.encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            _record_webhook_rejection(
                connection=connection,
                event_id=event_id,
                body=body,
                timestamp=timestamp,
                error_code="BAD_SIGNATURE",
            )
            raise AuthenticationFailed(
                {"code": "BAD_SIGNATURE", "message": "Webhook signature is invalid."}
            )
        if abs(timezone.now().timestamp() - timestamp) > 300:
            raise AuthenticationFailed(
                {"code": "EXPIRED", "message": "Webhook timestamp is outside the replay window."}
            )
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as error:
            raise ValidationError({"body": "Webhook body must be JSON."}) from error
        if not isinstance(payload, dict) or not isinstance(payload.get("inventory", []), list):
            raise ValidationError({"body": "Webhook inventory payload is invalid."})
        return _ingest_inventory_webhook(
            connection=connection,
            event_id=event_id,
            payload=payload,
            body=body,
            timestamp=timestamp,
        )


class FixtureWmsEventView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def post(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
            provider_key="fixture_wms",
        )
        scenario = str(request.data.get("scenario", "update")).strip().lower()
        if scenario == "bad_signature":
            event_id = str(request.data.get("event_id") or f"fixture-rejected-{uuid.uuid4()}")[:160]
            _record_webhook_rejection(
                connection=connection,
                event_id=event_id,
                body=b"",
                timestamp=int(timezone.now().timestamp()),
                error_code="BAD_SIGNATURE",
            )
            return Response(
                {
                    "simulated": True,
                    "classification": "BAD_SIGNATURE",
                    "event_id": event_id,
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )
        if scenario in {"rate_limited", "timeout"}:
            classification = "RATE_LIMITED" if scenario == "rate_limited" else "UPSTREAM_TIMEOUT"
            run = IntegrationSyncRun.objects.create(
                organization=request.organization,
                connection=connection,
                type=SyncRunType.PROVIDER_PULL,
                status=SyncRunStatus.FAILED,
                initiated_by=request.user,
                error_summary={
                    "code": classification,
                    "message": "Fixture WMS simulated provider failure",
                },
                finished_at=timezone.now(),
            )
            audit = AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action=f"fixture_wms.{scenario}",
                entity_type="IntegrationSyncRun",
                entity_id=run.id,
                after={"classification": classification, "run_id": str(run.id)},
            )
            payload = {
                "simulated": True,
                "classification": classification,
                "run_id": str(run.id),
                "evidence_id": str(audit.id),
            }
            if scenario == "rate_limited":
                payload["retry_after"] = 60
                return Response(payload, status=status.HTTP_429_TOO_MANY_REQUESTS)
            return Response(
                payload,
                status=status.HTTP_504_GATEWAY_TIMEOUT,
            )
        if scenario == "provider_down":
            config = dict(connection.config or {})
            config["force_failure"] = True
            connection.config = config
            connection.save(update_fields=["config", "updated_at"])
            run = IntegrationSyncRun.objects.create(
                organization=request.organization,
                connection=connection,
                type=SyncRunType.PROVIDER_PULL,
                status=SyncRunStatus.RUNNING,
                initiated_by=request.user,
            )
            transaction.on_commit(lambda: sync_inventory_connection.delay(str(run.id)))
            return Response(
                {
                    "simulated": True,
                    "classification": "PROVIDER_DOWN",
                    "run_id": str(run.id),
                },
                status=status.HTTP_202_ACCEPTED,
            )
        if scenario == "stale":
            policy, _ = InventoryDisplayPolicy.objects.get_or_create(
                organization=request.organization
            )
            evaluated_at = timezone.now()
            stale_time = evaluated_at - timedelta(
                minutes=policy.stale_after_minutes,
                seconds=1,
            )
            snapshots = InventorySnapshot.objects.filter(connection=connection)
            latest_before = snapshots.aggregate(value=Max("source_updated_at"))["value"]
            updated_count = snapshots.update(source_updated_at=stale_time)
            evaluate_inventory_alerts(connection, connection_failed=False)
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="fixture_wms.stale",
                entity_type="ExternalSystemConnection",
                entity_id=connection.id,
                before={
                    "latest_source_updated_at": (
                        latest_before.isoformat() if latest_before else None
                    )
                },
                after={
                    "classification": "STALE",
                    "source_updated_at": stale_time.isoformat(),
                    "evaluated_at": evaluated_at.isoformat(),
                    "updated_snapshot_count": updated_count,
                },
            )
            return Response(
                {
                    "simulated": True,
                    "classification": "STALE",
                    "stale": True,
                    "source_updated_at": stale_time,
                    "evaluated_at": evaluated_at,
                    "updated_snapshot_count": updated_count,
                }
            )
        if scenario not in {"update", "duplicate", "out_of_order", "recover"}:
            raise ValidationError({"scenario": "不支持的 Fixture WMS 演示场景。"})

        requested_event_id = str(request.data.get("event_id") or "")[:160]
        if scenario == "duplicate":
            if not requested_event_id:
                raise ValidationError({"event_id": "duplicate 场景必须提供 event_id。"})
            original = get_object_or_404(
                IntegrationWebhookInbox,
                connection=connection,
                event_id=requested_event_id,
            )
            duplicate_body = json.dumps(
                original.payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
            result = _ingest_inventory_webhook(
                connection=connection,
                event_id=requested_event_id,
                payload=original.payload,
                body=duplicate_body,
                timestamp=int(timezone.now().timestamp()),
            )
            result.data["simulated"] = True
            result.data["scenario"] = scenario
            return result

        config = dict(connection.config or {})
        if scenario == "recover":
            config.pop("force_failure", None)
            connection.status = "ACTIVE"
            connection.last_error_code = ""
            connection.last_error_at = None
            connection.retry_count = 0
            connection.next_retry_at = None
        raw_inventory = request.data.get("inventory", request.data.get("update", []))
        if isinstance(raw_inventory, dict):
            raw_inventory = [raw_inventory]
        if not isinstance(raw_inventory, list):
            raise ValidationError({"inventory": "inventory/update 必须是库存对象或列表。"})
        if not raw_inventory and scenario == "recover":
            raw_inventory = [
                {
                    "external_sku_id": item.external_sku_id,
                    "warehouse_id": item.warehouse_id,
                    "warehouse_name": item.warehouse_name,
                    "location_id": item.location_id,
                    "location_name": item.location_name,
                    "on_hand_quantity": str(item.on_hand_quantity),
                    "available_quantity": str(item.available_quantity),
                    "reserved_quantity": str(item.reserved_quantity),
                    "inventory_status": item.inventory_status,
                }
                for item in InventorySnapshot.objects.filter(connection=connection)
            ]
        if not raw_inventory and scenario != "recover":
            raise ValidationError({"inventory": "该场景需要至少一条库存更新。"})

        occurred_raw = request.data.get("occurred_at")
        occurred = (
            str(occurred_raw)
            if occurred_raw
            else (
                timezone.now() - timedelta(seconds=1)
                if scenario == "out_of_order"
                else timezone.now()
            ).isoformat()
        )
        fixture = [dict(item) for item in config.get("fixture_inventory", [])]
        max_cursor = max([int(item.get("cursor", 0)) for item in fixture] or [0])
        normalized = []
        for offset, raw in enumerate(raw_inventory, start=1):
            if not isinstance(raw, dict):
                raise ValidationError({"inventory": "每条库存更新必须是对象。"})
            item = dict(raw)
            item.setdefault("source_updated_at", occurred)
            item.setdefault("cursor", max_cursor + offset)
            normalized.append(item)
            identity = (
                str(item.get("external_sku_id", "")),
                str(item.get("warehouse_id", "")),
                str(item.get("location_id", "")),
            )
            fixture = [
                existing
                for existing in fixture
                if (
                    str(existing.get("external_sku_id", "")),
                    str(existing.get("warehouse_id", "")),
                    str(existing.get("location_id", "")),
                )
                != identity
            ]
            fixture.append(item)
        config["fixture_inventory"] = fixture
        connection.config = config
        connection.save()

        event_id = requested_event_id or f"fixture-{uuid.uuid4()}"
        payload = {
            "type": "inventory.updated",
            "occurred_at": occurred,
            "cursor": str(max([int(item.get("cursor", 0)) for item in fixture] or [0])),
            "inventory": normalized,
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        result = _ingest_inventory_webhook(
            connection=connection,
            event_id=event_id,
            payload=payload,
            body=body,
            timestamp=int(timezone.now().timestamp()),
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action=f"fixture_wms.{scenario}",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            after={
                "event_id": event_id,
                "classification": result.data.get("classification", "ACCEPTED"),
                "inventory_count": len(normalized),
            },
        )
        result.data["simulated"] = True
        result.data["scenario"] = scenario
        return result


class ExternalSkuMappingListCreateView(OrganizationContextMixin, APIView):
    def get_connection(self, request, connection_id):
        return get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )

    def get(self, request, connection_id):
        connection = self.get_connection(request, connection_id)
        mappings = ExternalSkuMapping.objects.filter(
            organization=request.organization, connection=connection
        ).select_related("variant")
        return Response(ExternalSkuMappingSerializer(mappings, many=True).data)

    def post(self, request, connection_id):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可维护 SKU 映射。")
        connection = self.get_connection(request, connection_id)

        def create():
            serializer = ExternalSkuMappingCreateSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            data = serializer.validated_data
            variant = get_object_or_404(
                ProductVariant,
                id=data["variant_id"],
                organization=request.organization,
            )
            try:
                mapping = ExternalSkuMapping.objects.create(
                    organization=request.organization,
                    connection=connection,
                    variant=variant,
                    external_sku_id=data["external_sku_id"],
                    external_product_id=data.get("external_product_id", ""),
                    sync_status=MappingSyncStatus.SYNCED,
                )
            except IntegrityError as error:
                raise ValidationError(
                    {"mapping": "该外部 SKU 或 Showra SKU 已在此连接中映射。"}
                ) from error
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="external_sku_mapping.created",
                entity_type="ExternalSkuMapping",
                entity_id=mapping.id,
                after=json_safe(ExternalSkuMappingSerializer(mapping).data),
            )
            return Response(
                ExternalSkuMappingSerializer(mapping).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class InventorySnapshotListView(OrganizationContextMixin, APIView):
    def get(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        snapshots = InventorySnapshot.objects.filter(
            organization=request.organization, connection=connection
        ).select_related("variant")
        if request.query_params.get("variant_id"):
            snapshots = snapshots.filter(variant_id=request.query_params["variant_id"])
        return Response(
            InventorySnapshotSerializer(
                snapshots.order_by("-source_updated_at")[:1000], many=True
            ).data
        )


class InventoryCsvImportView(OrganizationContextMixin, APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, connection_id):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可导入库存快照。")
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            raise ValidationError({"file": "请选择库存 CSV 文件。"})
        run = IntegrationSyncRun.objects.create(
            organization=request.organization,
            connection=connection,
            type=SyncRunType.INVENTORY_IMPORT,
            status=SyncRunStatus.RUNNING,
            source_filename=uploaded_file.name[:255],
            initiated_by=request.user,
        )
        try:
            records = parse_inventory_csv(
                uploaded_file,
                organization=request.organization,
                connection=connection,
            )
            run.total_rows = len(records)
            run.save(update_fields=["total_rows", "updated_at"])
            result = import_inventory_records(
                organization=request.organization,
                connection=connection,
                records=records,
            )
        except Exception as error:
            run.status = SyncRunStatus.FAILED
            run.finished_at = timezone.now()
            run.error_summary = json_safe(
                getattr(error, "detail", {"message": type(error).__name__})
            )
            run.save(update_fields=["status", "finished_at", "error_summary", "updated_at"])
            raise
        run.status = SyncRunStatus.SUCCEEDED
        run.processed_rows = len(records)
        run.result = json_safe(result)
        run.finished_at = timezone.now()
        run.save(
            update_fields=[
                "status",
                "processed_rows",
                "result",
                "finished_at",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="inventory_snapshot.imported",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            after=json_safe(result),
        )
        return Response({"run_id": str(run.id), **result})


class ProductCsvImportView(OrganizationContextMixin, APIView):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, connection_id):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可导入商品。")
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            raise ValidationError({"file": "请选择商品 CSV 文件。"})
        conflict_policy = request.data.get("conflict_policy", "FILL_MISSING")
        dry_run = str(request.data.get("dry_run", "false")).lower() in {
            "1",
            "true",
            "yes",
        }
        wants_csv = (
            request.query_params.get("error_format", "").lower() == "csv"
            or str(request.data.get("error_format", "")).lower() == "csv"
        )
        if dry_run:
            try:
                _, preview = parse_product_csv(
                    uploaded_file,
                    organization=request.organization,
                    connection=connection,
                    conflict_policy=conflict_policy,
                )
            except ValidationError as error:
                errors = error.detail.get("rows", []) if isinstance(error.detail, dict) else []
                normalized = [_normalize_import_error(item) for item in errors]
                if wants_csv and normalized:
                    return _product_import_error_csv(normalized)
                if normalized:
                    return Response(
                        {"dry_run": True, "errors": normalized},
                        status=status.HTTP_400_BAD_REQUEST,
                    )
                raise
            return Response({"dry_run": True, **preview})

        run = IntegrationSyncRun.objects.create(
            organization=request.organization,
            connection=connection,
            type=SyncRunType.PRODUCT_IMPORT,
            status=SyncRunStatus.RUNNING,
            conflict_policy=conflict_policy,
            source_filename=uploaded_file.name[:255],
            initiated_by=request.user,
        )
        try:
            records, preview = parse_product_csv(
                uploaded_file,
                organization=request.organization,
                connection=connection,
                conflict_policy=conflict_policy,
            )
            run.total_rows = preview["total_rows"]
            run.save(update_fields=["total_rows", "updated_at"])
            result = import_product_records(
                organization=request.organization,
                connection=connection,
                records=records,
                conflict_policy=conflict_policy,
                actor_id=request.user.id,
            )
        except Exception as error:
            run.status = SyncRunStatus.FAILED
            run.finished_at = timezone.now()
            run.error_summary = json_safe(
                getattr(error, "detail", {"message": type(error).__name__})
            )
            run.save(update_fields=["status", "finished_at", "error_summary", "updated_at"])
            errors = error.detail.get("rows", []) if isinstance(error, ValidationError) else []
            normalized = [_normalize_import_error(item) for item in errors]
            if normalized:
                if wants_csv:
                    response = _product_import_error_csv(normalized)
                    response["X-Import-Run-ID"] = str(run.id)
                    return response
                return Response(
                    {
                        "dry_run": False,
                        "run_id": str(run.id),
                        "errors": normalized,
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            raise
        run.status = SyncRunStatus.SUCCEEDED
        run.processed_rows = result["processed_rows"]
        run.result = json_safe(result)
        run.finished_at = timezone.now()
        run.save(
            update_fields=[
                "status",
                "processed_rows",
                "result",
                "finished_at",
                "updated_at",
            ]
        )
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="products.imported",
            entity_type="ExternalSystemConnection",
            entity_id=connection.id,
            after=json_safe({"run_id": str(run.id), **result}),
        )
        return Response({"run_id": str(run.id), **result})


class IntegrationSyncRunListView(OrganizationContextMixin, APIView):
    def get(self, request, connection_id):
        connection = get_object_or_404(
            ExternalSystemConnection,
            id=connection_id,
            organization=request.organization,
        )
        runs = (
            IntegrationSyncRun.objects.filter(
                organization=request.organization,
                connection=connection,
            )
            .select_related("initiated_by")
            .order_by("-started_at")[:100]
        )
        return Response(IntegrationSyncRunSerializer(runs, many=True).data)


class InventoryDisplayPolicyView(OrganizationContextMixin, APIView):
    def get_object(self, request):
        policy, _ = InventoryDisplayPolicy.objects.get_or_create(organization=request.organization)
        return policy

    def get(self, request):
        return Response(InventoryDisplayPolicySerializer(self.get_object(request)).data)

    def patch(self, request):
        if request.organization_membership.role not in WRITE_ROLES:
            self.permission_denied(request, message="仅企业所有者或管理员可修改库存展示策略。")
        policy = self.get_object(request)
        serializer = InventoryDisplayPolicySerializer(policy, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        policy = serializer.save()
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="inventory_display_policy.updated",
            entity_type="InventoryDisplayPolicy",
            entity_id=policy.id,
            after=json_safe(InventoryDisplayPolicySerializer(policy).data),
        )
        return Response(InventoryDisplayPolicySerializer(policy).data)


class InventoryAlertRuleListCreateView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def get(self, request):
        rules = (
            InventoryAlertRule.objects.filter(organization=request.organization)
            .select_related("connection")
            .order_by("name")
        )
        return Response(InventoryAlertRuleSerializer(rules, many=True).data)

    def post(self, request):
        serializer = InventoryAlertRuleSerializer(
            data=request.data,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        rule = serializer.save(organization=request.organization)
        connections = (
            [rule.connection]
            if rule.connection_id
            else list(ExternalSystemConnection.objects.filter(organization=request.organization))
        )
        for connection in connections:
            evaluate_inventory_alerts(
                connection,
                connection_failed=connection.status == "ERROR",
            )
        return Response(
            InventoryAlertRuleSerializer(rule).data,
            status=status.HTTP_201_CREATED,
        )


class InventoryAlertRuleDetailView(OrganizationContextMixin, APIView):
    required_roles = WRITE_ROLES

    def patch(self, request, rule_id):
        rule = get_object_or_404(
            InventoryAlertRule,
            id=rule_id,
            organization=request.organization,
        )
        serializer = InventoryAlertRuleSerializer(
            rule,
            data=request.data,
            partial=True,
            context={"request": request},
        )
        serializer.is_valid(raise_exception=True)
        rule = serializer.save()
        if not rule.enabled:
            InventoryAlert.objects.filter(rule=rule, status="OPEN").update(
                status="RESOLVED",
                resolved_at=timezone.now(),
                last_observed_at=timezone.now(),
            )
        connections = (
            [rule.connection]
            if rule.connection_id
            else list(ExternalSystemConnection.objects.filter(organization=request.organization))
        )
        for connection in connections:
            evaluate_inventory_alerts(
                connection,
                connection_failed=connection.status == "ERROR",
            )
        return Response(InventoryAlertRuleSerializer(rule).data)


class InventoryAlertListView(OrganizationContextMixin, APIView):
    def get(self, request):
        alerts = InventoryAlert.objects.filter(organization=request.organization).select_related(
            "rule", "variant", "connection", "assigned_to", "assigned_by"
        )
        if request.organization_membership.role not in {"OWNER", "ADMIN", "SALES"}:
            alerts = alerts.filter(assigned_to=request.user)
        if request.query_params.get("status"):
            alerts = alerts.filter(status=request.query_params["status"].upper())
        if request.query_params.get("connection_id"):
            alerts = alerts.filter(connection_id=request.query_params["connection_id"])
        return Response(
            InventoryAlertSerializer(alerts.order_by("-opened_at")[:500], many=True).data
        )


class InventoryAlertAcknowledgeView(OrganizationContextMixin, APIView):
    def post(self, request, alert_id):
        alert = get_object_or_404(
            InventoryAlert,
            id=alert_id,
            organization=request.organization,
        )
        if (
            request.organization_membership.role not in {"OWNER", "ADMIN", "SALES"}
            and alert.assigned_to_id != request.user.id
        ):
            self.permission_denied(request, message="仅负责人或库存管理角色可确认告警。")
        if alert.acknowledged_at is None:
            alert.acknowledged_by = request.user
            alert.acknowledged_at = timezone.now()
            alert.save(update_fields=["acknowledged_by", "acknowledged_at", "updated_at"])
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="inventory_alert.acknowledged",
                entity_type="InventoryAlert",
                entity_id=alert.id,
                after={"acknowledged_at": alert.acknowledged_at.isoformat()},
            )
        return Response(InventoryAlertSerializer(alert).data)


class InventoryAlertAssignView(OrganizationContextMixin, APIView):
    required_roles = {"OWNER", "ADMIN"}

    def post(self, request, alert_id):
        alert = get_object_or_404(
            InventoryAlert,
            id=alert_id,
            organization=request.organization,
        )
        assigned_to_id = request.data.get("assigned_to_id")
        assignee = None
        if assigned_to_id not in (None, ""):
            membership = get_object_or_404(
                OrganizationMember.objects.select_related("user"),
                organization=request.organization,
                user_id=assigned_to_id,
                is_active=True,
            )
            assignee = membership.user
        before = {"assigned_to_id": alert.assigned_to_id}
        alert.assigned_to = assignee
        alert.assigned_by = request.user
        alert.assigned_at = timezone.now()
        alert.save(update_fields=["assigned_to", "assigned_by", "assigned_at", "updated_at"])
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="inventory_alert.assigned",
            entity_type="InventoryAlert",
            entity_id=alert.id,
            before=before,
            after={
                "assigned_to_id": alert.assigned_to_id,
                "assigned_at": alert.assigned_at.isoformat(),
            },
        )
        return Response(InventoryAlertSerializer(alert).data)


class ProductCsvExportView(OrganizationContextMixin, APIView):
    def get(self, request):
        connection_id = request.query_params.get("connection_id", "").strip()
        connection = None
        if connection_id:
            connection = get_object_or_404(
                ExternalSystemConnection,
                id=connection_id,
                organization=request.organization,
            )
        products = (
            Product.objects.filter(organization=request.organization)
            .select_related("category")
            .prefetch_related(
                "attributes",
                "assets",
                "variants__attribute_values__attribute_definition",
                "variants__external_mappings__connection",
            )
            .order_by("created_at")
        )
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="showra-products.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(
            [
                "product_id",
                "external_product_id",
                "external_sku_id",
                "product_name",
                "model_number",
                "description",
                "category_key",
                "category",
                "product_status",
                "sku",
                "sku_status",
                "product_attributes_json",
                "variant_attributes_json",
                "moq",
                "price",
                "currency",
                "lead_time_days",
                "external_sku_mappings_json",
                "asset_ids",
                "updated_at",
            ]
        )
        for product in products:
            variants = list(product.variants.all()) or [None]
            product_attributes = {
                attribute.key: {
                    "value": attribute.value,
                    "unit": attribute.unit,
                    "source_type": attribute.source_type,
                }
                for attribute in product.attributes.all()
            }
            asset_ids = ";".join(
                str(asset.id) for asset in product.assets.all() if asset.qa_status != "FAILED"
            )
            for variant in variants:
                selected_mapping = (
                    next(
                        (
                            mapping
                            for mapping in variant.external_mappings.all()
                            if connection is not None and mapping.connection_id == connection.id
                        ),
                        None,
                    )
                    if variant
                    else None
                )
                variant_attributes = (
                    {
                        value.attribute_definition.key: {
                            "value": value.value,
                            "unit": value.unit,
                        }
                        for value in variant.attribute_values.all()
                    }
                    if variant
                    else {}
                )
                mappings = (
                    [
                        {
                            "connection": mapping.connection.name,
                            "external_sku_id": mapping.external_sku_id,
                            "external_product_id": mapping.external_product_id,
                        }
                        for mapping in variant.external_mappings.all()
                    ]
                    if variant
                    else []
                )
                writer.writerow(
                    [
                        product.id,
                        _safe_csv_text(
                            selected_mapping.external_product_id if selected_mapping else ""
                        ),
                        _safe_csv_text(
                            selected_mapping.external_sku_id if selected_mapping else ""
                        ),
                        _safe_csv_text(product.name.get("value", "")),
                        _safe_csv_text(product.model_number.get("value", "")),
                        _safe_csv_text(product.description.get("value", "")),
                        product.category.key if product.category else "",
                        _safe_csv_text(product.category.display_name if product.category else ""),
                        product.status,
                        _safe_csv_text(variant.sku if variant else ""),
                        variant.status if variant else "",
                        json.dumps(product_attributes, ensure_ascii=False, default=str),
                        json.dumps(variant_attributes, ensure_ascii=False, default=str),
                        variant.moq if variant else "",
                        variant.price if variant else "",
                        variant.currency if variant else "",
                        variant.lead_time_days if variant else "",
                        json.dumps(mappings, ensure_ascii=False),
                        asset_ids,
                        product.updated_at.isoformat(),
                    ]
                )
        return response
