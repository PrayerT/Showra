import csv
import hashlib
import hmac
import json
from datetime import UTC, datetime
from types import SimpleNamespace

from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from domains.accounts.models import AuditLog
from domains.common.api import OrganizationContextMixin, idempotent_create, json_safe
from domains.integrations.secret_store import SecretStoreError, get_secret_store
from domains.pages.models import SharePage

from .models import (
    CallbackInboxStatus,
    ChannelCallbackInbox,
    ChannelConnection,
    ChannelConnectionStatus,
    ChannelItemStatus,
    ChannelPublication,
    ChannelPublicationItem,
    ChannelPublicationRun,
    ChannelPublicationStatus,
    ChannelRunOperation,
    ChannelRunStatus,
)
from .providers import ChannelProviderError, get_channel_provider
from .serializers import (
    ChannelCallbackInboxSerializer,
    ChannelConnectionSerializer,
    ChannelPublicationActionSerializer,
    ChannelPublicationRequestSerializer,
    ChannelPublicationRunSerializer,
    ChannelPublicationSerializer,
)
from .services import build_channel_content, connection_credentials
from .tasks import execute_channel_publication_run, process_channel_callback

CONNECTION_ROLES = {"OWNER", "ADMIN"}
PREPARE_ROLES = {"OWNER", "ADMIN", "EDITOR"}
PUBLISH_ROLES = {"OWNER", "ADMIN"}


def _connection(request, connection_id, *, active=False):
    query = ChannelConnection.objects.filter(
        id=connection_id,
        organization=request.organization,
    )
    if active:
        query = query.filter(status=ChannelConnectionStatus.ACTIVE)
    return get_object_or_404(query)


def _publication_validation(request, data):
    serializer = ChannelPublicationRequestSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    clean = serializer.validated_data
    connection = _connection(request, clean["connection_id"])
    page = get_object_or_404(
        SharePage,
        id=clean["page_id"],
        organization=request.organization,
    )
    built = build_channel_content(
        connection=connection,
        page=page,
        language=clean["language"],
    )
    if built["valid"]:
        try:
            provider_result = get_channel_provider(connection.provider_key).validate(
                config=connection.config or {},
                credentials=connection_credentials(connection),
                content=built["content"],
            )
        except (ChannelProviderError, SecretStoreError) as error:
            field_errors = getattr(error, "field_errors", {}) or {}
            if field_errors:
                for path, message in field_errors.items():
                    parts = path.split(".")
                    product_id = parts[1] if len(parts) > 2 and parts[0] == "products" else None
                    field = parts[-1]
                    built["errors"].append(
                        {
                            "code": getattr(error, "code", "PROVIDER_VALIDATION_FAILED"),
                            "message": message,
                            "field": field,
                            "product_id": product_id,
                            "language": clean["language"],
                            "fix_url": (
                                f"/products/{product_id}?tab=translations&language="
                                f"{clean['language']}"
                                if product_id
                                else f"/channels/connections/{connection.id}"
                            ),
                        }
                    )
            else:
                built["errors"].append(
                    {
                        "code": getattr(error, "code", "PROVIDER_VALIDATION_FAILED"),
                        "message": str(error),
                        "field": "provider",
                        "product_id": None,
                        "language": clean["language"],
                        "fix_url": f"/channels/connections/{connection.id}",
                    }
                )
            built["valid"] = False
            provider_result = None
    else:
        provider_result = None
    return connection, page, clean["language"], built, provider_result


class ChannelConnectionListCreateView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES
    required_roles_by_method = {"POST": CONNECTION_ROLES}

    def get(self, request):
        connections = ChannelConnection.objects.filter(
            organization=request.organization
        ).order_by("name")
        return Response(ChannelConnectionSerializer(connections, many=True).data)

    def post(self, request):
        def create():
            serializer = ChannelConnectionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            try:
                connection = serializer.save(organization=request.organization)
            except IntegrityError as error:
                raise ValidationError({"name": "渠道连接名称已存在。"}) from error
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="channel_connection.created",
                entity_type="ChannelConnection",
                entity_id=connection.id,
                after=json_safe(ChannelConnectionSerializer(connection).data),
            )
            return Response(
                ChannelConnectionSerializer(connection).data,
                status=status.HTTP_201_CREATED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ChannelConnectionDetailView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES
    required_roles_by_method = {"PATCH": CONNECTION_ROLES}

    def get(self, request, connection_id):
        return Response(ChannelConnectionSerializer(_connection(request, connection_id)).data)

    def patch(self, request, connection_id):
        connection = _connection(request, connection_id)
        before = ChannelConnectionSerializer(connection).data
        serializer = ChannelConnectionSerializer(
            connection,
            data=request.data,
            partial=True,
        )
        serializer.is_valid(raise_exception=True)
        connection = serializer.save()
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action="channel_connection.updated",
            entity_type="ChannelConnection",
            entity_id=connection.id,
            before=json_safe(before),
            after=json_safe(ChannelConnectionSerializer(connection).data),
        )
        return Response(ChannelConnectionSerializer(connection).data)


class ChannelConnectionActionView(OrganizationContextMixin, APIView):
    required_roles = CONNECTION_ROLES

    def post(self, request, connection_id, action):
        connection = _connection(request, connection_id)
        now = timezone.now()
        if action in {"test", "activate"}:
            try:
                health = get_channel_provider(connection.provider_key).health(
                    config=connection.config or {},
                    credentials=connection_credentials(connection),
                )
            except (ChannelProviderError, SecretStoreError) as error:
                connection.last_error_code = str(
                    getattr(error, "code", type(error).__name__)
                )[:80]
                connection.last_error_message = str(error)
                connection.last_error_at = now
                connection.tested_at = now
                connection.last_health = {"healthy": False}
                connection.save()
                raise ValidationError(
                    {
                        "connection": "渠道连接测试失败。",
                        "error_code": connection.last_error_code,
                    }
                ) from error
            connection.tested_at = now
            connection.last_health = health
            connection.last_error_code = ""
            connection.last_error_message = ""
            connection.last_error_at = None
            if action == "activate":
                connection.status = ChannelConnectionStatus.ACTIVE
                connection.activated_at = now
                connection.paused_at = None
            connection.save()
        elif action == "pause":
            connection.status = ChannelConnectionStatus.PAUSED
            connection.paused_at = now
            connection.save(update_fields=["status", "paused_at", "updated_at"])
        else:
            raise ValidationError({"action": "不支持的渠道连接操作。"})
        AuditLog.objects.create(
            organization=request.organization,
            actor=request.user,
            action=f"channel_connection.{action}",
            entity_type="ChannelConnection",
            entity_id=connection.id,
            after={"status": connection.status, "healthy": connection.last_health},
        )
        return Response(ChannelConnectionSerializer(connection).data)


class ChannelPublicationValidateView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def post(self, request):
        connection, page, language, built, provider_result = _publication_validation(
            request, request.data
        )
        return Response(
            {
                "valid": built["valid"],
                "connection_id": str(connection.id),
                "page_id": str(page.id),
                "language": language,
                "content_hash": built["content_hash"],
                "product_count": len(built["content"]["products"]),
                "errors": built["errors"],
                "provider": provider_result,
            },
            status=status.HTTP_200_OK if built["valid"] else status.HTTP_400_BAD_REQUEST,
        )


class ChannelPublicationPublishView(OrganizationContextMixin, APIView):
    required_roles = PUBLISH_ROLES

    def post(self, request):
        def create():
            connection, page, language, built, _ = _publication_validation(
                request, request.data
            )
            if not built["valid"]:
                raise ValidationError({"publication": built["errors"]})
            publication, created = ChannelPublication.objects.get_or_create(
                organization=request.organization,
                connection=connection,
                page=page,
                language=language,
                defaults={
                    "created_by": request.user,
                    "updated_by": request.user,
                    "content_hash": built["content_hash"],
                    "status": ChannelPublicationStatus.PUBLISHING,
                },
            )
            if not created and publication.status not in {
                ChannelPublicationStatus.DRAFT,
                ChannelPublicationStatus.UNPUBLISHED,
                ChannelPublicationStatus.FAILED,
            }:
                raise ValidationError(
                    {"publication": "该页面语言已有发布记录，请使用 update。"}
                )
            publication.status = ChannelPublicationStatus.PUBLISHING
            publication.content_hash = built["content_hash"]
            publication.updated_by = request.user
            publication.error_code = ""
            publication.error_message = ""
            publication.save()
            for item_content in built["content"]["products"]:
                ChannelPublicationItem.objects.update_or_create(
                    organization=request.organization,
                    publication=publication,
                    product_id=item_content["product_id"],
                    language=language,
                    defaults={
                        "status": ChannelItemStatus.PENDING,
                        "content_hash": item_content["content_hash"],
                        "version": publication.version,
                    },
                )
            run = ChannelPublicationRun.objects.create(
                organization=request.organization,
                connection=connection,
                publication=publication,
                page=page,
                language=language,
                operation=ChannelRunOperation.PUBLISH,
                status=ChannelRunStatus.PENDING,
                version=publication.version,
                content_hash=built["content_hash"],
                actor=request.user,
            )
            transaction.on_commit(
                lambda: execute_channel_publication_run.delay(str(run.id))
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action="channel_publication.publish_queued",
                entity_type="ChannelPublication",
                entity_id=publication.id,
                after={"run_id": str(run.id), "content_hash": built["content_hash"]},
            )
            return Response(
                {
                    "publication": ChannelPublicationSerializer(publication).data,
                    "run": ChannelPublicationRunSerializer(run).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ChannelPublicationActionView(OrganizationContextMixin, APIView):
    required_roles = PUBLISH_ROLES

    def post(self, request, action):
        def create():
            serializer = ChannelPublicationActionSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            publication = get_object_or_404(
                ChannelPublication.objects.select_related("connection", "page"),
                id=serializer.validated_data["publication_id"],
                organization=request.organization,
            )
            before = {
                "status": publication.status,
                "version": publication.version,
                "content_hash": publication.content_hash,
            }
            if publication.connection.status != ChannelConnectionStatus.ACTIVE:
                raise ValidationError({"connection": "渠道连接尚未激活。"})
            if action == "update":
                built = build_channel_content(
                    connection=publication.connection,
                    page=publication.page,
                    language=publication.language,
                )
                if not built["valid"]:
                    raise ValidationError({"publication": built["errors"]})
                try:
                    get_channel_provider(publication.connection.provider_key).validate(
                        config=publication.connection.config or {},
                        credentials=connection_credentials(publication.connection),
                        content=built["content"],
                    )
                except (ChannelProviderError, SecretStoreError) as error:
                    raise ValidationError(
                        {"provider": str(error), "error_code": getattr(error, "code", "")}
                    ) from error
                publication.version += 1
                publication.content_hash = built["content_hash"]
                publication.status = ChannelPublicationStatus.UPDATE_PENDING
                operation = ChannelRunOperation.UPDATE
                for item_content in built["content"]["products"]:
                    ChannelPublicationItem.objects.update_or_create(
                        organization=request.organization,
                        publication=publication,
                        product_id=item_content["product_id"],
                        language=publication.language,
                        defaults={
                            "status": ChannelItemStatus.PENDING,
                            "content_hash": item_content["content_hash"],
                            "version": publication.version,
                        },
                    )
            elif action == "unpublish":
                if not publication.external_id:
                    raise ValidationError({"publication": "渠道记录尚未发布。"})
                publication.status = ChannelPublicationStatus.UNPUBLISHING
                operation = ChannelRunOperation.UNPUBLISH
            else:
                raise ValidationError({"action": "不支持的发布操作。"})
            publication.updated_by = request.user
            publication.save()
            run = ChannelPublicationRun.objects.create(
                organization=request.organization,
                connection=publication.connection,
                publication=publication,
                page=publication.page,
                language=publication.language,
                external_id=publication.external_id,
                operation=operation,
                status=ChannelRunStatus.PENDING,
                version=publication.version,
                content_hash=publication.content_hash,
                actor=request.user,
            )
            transaction.on_commit(
                lambda: execute_channel_publication_run.delay(str(run.id))
            )
            AuditLog.objects.create(
                organization=request.organization,
                actor=request.user,
                action=f"channel_publication.{action}_queued",
                entity_type="ChannelPublication",
                entity_id=publication.id,
                before=before,
                after={
                    "status": publication.status,
                    "version": publication.version,
                    "content_hash": publication.content_hash,
                    "run_id": str(run.id),
                },
            )
            return Response(
                {
                    "publication": ChannelPublicationSerializer(publication).data,
                    "run": ChannelPublicationRunSerializer(run).data,
                },
                status=status.HTTP_202_ACCEPTED,
            )

        return idempotent_create(request, create, organization=request.organization)


class ChannelPublicationListView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def get(self, request):
        publications = (
            ChannelPublication.objects.filter(organization=request.organization)
            .select_related("connection", "page")
            .prefetch_related("items__product__variants", "runs")
            .order_by("-updated_at")
        )
        return Response(ChannelPublicationSerializer(publications, many=True).data)


class ChannelPublicationDetailView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def get(self, request, publication_id):
        publication = get_object_or_404(
            ChannelPublication.objects.prefetch_related(
                "items__product__variants", "runs"
            ),
            id=publication_id,
            organization=request.organization,
        )
        return Response(ChannelPublicationSerializer(publication).data)


class ChannelPublicationRunDetailView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def get(self, request, run_id):
        run = get_object_or_404(
            ChannelPublicationRun,
            id=run_id,
            organization=request.organization,
        )
        return Response(ChannelPublicationRunSerializer(run).data)


class ChannelCallbackListView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def get(self, request, connection_id):
        connection = _connection(request, connection_id)
        events = connection.callback_events.order_by("-occurred_at")[:200]
        return Response(ChannelCallbackInboxSerializer(events, many=True).data)


class ChannelFeedCsvView(OrganizationContextMixin, APIView):
    required_roles = PREPARE_ROLES

    def get(self, request):
        serializer = ChannelPublicationRequestSerializer(
            data={
                "connection_id": "00000000-0000-0000-0000-000000000000",
                "page_id": request.query_params.get("page_id"),
                "language": request.query_params.get("language"),
            }
        )
        serializer.is_valid(raise_exception=True)
        page = get_object_or_404(
            SharePage,
            id=serializer.validated_data["page_id"],
            organization=request.organization,
        )
        virtual_connection = SimpleNamespace(
            id="feed-csv",
            organization=request.organization,
            provider_key="feed_csv",
            status="ACTIVE",
            config={"public_origin": request.build_absolute_uri("/").rstrip("/")},
        )
        built = build_channel_content(
            connection=virtual_connection,
            page=page,
            language=serializer.validated_data["language"],
        )
        if not built["valid"]:
            raise ValidationError({"feed": built["errors"]})
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="showra-channel-feed.csv"'
        response["X-Showra-Feed-Type"] = "FALLBACK_CSV_NOT_DIRECT_CONNECTION"
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(
            [
                "product_id",
                "language",
                "name",
                "description",
                "selling_points_json",
                "commercial_terms_json",
                "variants_json",
                "image_urls",
                "content_hash",
            ]
        )
        for item in built["content"]["products"]:
            writer.writerow(
                [
                    item["product_id"],
                    item["language"],
                    item["name"],
                    item["description"],
                    json.dumps(item["selling_points"], ensure_ascii=False),
                    json.dumps(item["commercial_terms"], ensure_ascii=False),
                    json.dumps(item["variants"], ensure_ascii=False),
                    "|".join(asset["content_url"] for asset in item["assets"]),
                    item["content_hash"],
                ]
            )
        return response


class PublicChannelCallbackView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def handle_exception(self, exc):
        if isinstance(exc, AuthenticationFailed):
            return Response(exc.detail, status=status.HTTP_401_UNAUTHORIZED)
        return super().handle_exception(exc)

    def post(self, request, connection_id):
        connection = get_object_or_404(
            ChannelConnection.objects.select_related("organization"),
            id=connection_id,
            status=ChannelConnectionStatus.ACTIVE,
        )
        timestamp_header = request.headers.get("X-Showra-Timestamp", "")
        event_id = request.headers.get("X-Showra-Event-ID", "").strip()
        signature = request.headers.get("X-Showra-Signature", "").removeprefix("sha256=")
        try:
            timestamp = int(timestamp_header)
        except ValueError as error:
            raise AuthenticationFailed({"code": "EXPIRED"}) from error
        if not event_id or len(event_id) > 255:
            raise AuthenticationFailed({"code": "BAD_SIGNATURE"})
        try:
            credentials = get_secret_store().get(
                organization=connection.organization,
                ref=connection.secret_ref,
            )
            callback_secret = str(credentials["callback_secret"])
        except (SecretStoreError, KeyError) as error:
            raise AuthenticationFailed({"code": "BAD_SIGNATURE"}) from error
        body = request.body
        expected = hmac.new(
            callback_secret.encode(),
            timestamp_header.encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise AuthenticationFailed({"code": "BAD_SIGNATURE"})
        if abs(timezone.now().timestamp() - timestamp) > 300:
            raise AuthenticationFailed({"code": "EXPIRED"})
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as error:
            raise ValidationError({"body": "Callback body must be JSON."}) from error
        occurred_raw = payload.get("occurred_at")
        try:
            occurred_at = (
                datetime.fromisoformat(str(occurred_raw).replace("Z", "+00:00"))
                if occurred_raw
                else datetime.fromtimestamp(timestamp, tz=UTC)
            )
        except ValueError as error:
            raise ValidationError({"occurred_at": "Callback occurred_at is invalid."}) from error
        if timezone.is_naive(occurred_at):
            raise ValidationError({"occurred_at": "Callback occurred_at must include timezone."})
        payload_hash = hashlib.sha256(body).hexdigest()
        publication = ChannelPublication.objects.filter(
            connection=connection,
            external_id=str(payload.get("external_id", "")),
        ).first()
        rejection = None
        if abs((timezone.now() - occurred_at).total_seconds()) > 300:
            rejection = "EXPIRED"
        elif (
            publication
            and publication.last_callback_at
            and occurred_at <= publication.last_callback_at
        ):
            rejection = "OUT_OF_ORDER"
        try:
            with transaction.atomic():
                inbox = ChannelCallbackInbox.objects.create(
                    organization=connection.organization,
                    connection=connection,
                    publication=publication,
                    event_id=event_id,
                    event_type=str(payload.get("type", "publication.status"))[:80],
                    payload_hash=payload_hash,
                    payload=payload,
                    occurred_at=occurred_at,
                    status=(
                        CallbackInboxStatus.IGNORED
                        if rejection
                        else CallbackInboxStatus.RECEIVED
                    ),
                    error_code=rejection or "",
                    processed_at=timezone.now() if rejection else None,
                )
                if rejection:
                    AuditLog.objects.create(
                        organization=connection.organization,
                        action="channel_callback.ignored",
                        entity_type="ChannelCallbackInbox",
                        entity_id=inbox.id,
                        after={
                            "classification": rejection,
                            "event_id": event_id,
                            "publication_id": str(publication.id) if publication else None,
                        },
                    )
                else:
                    transaction.on_commit(
                        lambda: process_channel_callback.delay(str(inbox.id))
                    )
        except IntegrityError:
            existing = ChannelCallbackInbox.objects.get(
                connection=connection,
                event_id=event_id,
            )
            classification = (
                "DUPLICATE"
                if existing.payload_hash == payload_hash
                else "EVENT_ID_CONFLICT"
            )
            return Response(
                {"accepted": False, "classification": classification},
                status=(
                    status.HTTP_202_ACCEPTED
                    if classification == "DUPLICATE"
                    else status.HTTP_409_CONFLICT
                ),
            )
        if rejection:
            return Response(
                {"accepted": False, "classification": rejection, "inbox_id": str(inbox.id)},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            {"accepted": True, "event_id": event_id, "inbox_id": str(inbox.id)},
            status=status.HTTP_202_ACCEPTED,
        )
