from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from domains.accounts.models import AuditLog
from domains.common.api import json_safe

from .models import (
    CallbackInboxStatus,
    ChannelCallbackInbox,
    ChannelItemStatus,
    ChannelPublication,
    ChannelPublicationItem,
    ChannelPublicationRun,
    ChannelPublicationStatus,
    ChannelRunOperation,
    ChannelRunStatus,
)
from .providers import ChannelProviderError, get_channel_provider
from .services import build_channel_content, connection_credentials


def _fail_or_retry(run, publication, error):
    now = timezone.now()
    run.attempt_count += 1
    run.error_code = str(getattr(error, "code", type(error).__name__))[:80]
    run.error_message = str(error)
    retryable = isinstance(error, ChannelProviderError) and error.retryable
    if retryable and run.attempt_count < 3:
        delay = 60 * (2 ** (run.attempt_count - 1))
        run.status = ChannelRunStatus.RETRYING
        run.next_retry_at = now + timedelta(seconds=delay)
        run.save(
            update_fields=[
                "attempt_count",
                "status",
                "next_retry_at",
                "error_code",
                "error_message",
                "updated_at",
            ]
        )
        execute_channel_publication_run.apply_async(args=[str(run.id)], countdown=delay)
        return
    run.status = ChannelRunStatus.FAILED
    run.next_retry_at = None
    run.finished_at = now
    run.save(
        update_fields=[
            "attempt_count",
            "status",
            "next_retry_at",
            "error_code",
            "error_message",
            "finished_at",
            "updated_at",
        ]
    )
    publication.status = ChannelPublicationStatus.FAILED
    publication.error_code = run.error_code
    publication.error_message = run.error_message
    publication.save(update_fields=["status", "error_code", "error_message", "updated_at"])
    publication.items.exclude(status=ChannelItemStatus.UNPUBLISHED).update(
        status=ChannelItemStatus.FAILED,
        error_code=run.error_code,
        error_message=run.error_message,
    )


def _item_external_id(provider, connection, run, item_content, operation, current=""):
    key = f"{run.id}:{item_content['product_id']}:{run.version}:{operation}"
    kwargs = {
        "config": connection.config or {},
        "credentials": connection_credentials(connection),
        "content": item_content,
        "idempotency_key": key,
    }
    if operation == ChannelRunOperation.PUBLISH:
        return provider.publish(**kwargs)
    return provider.update(external_id=current, **kwargs)


@shared_task
def execute_channel_publication_run(run_id):
    with transaction.atomic():
        run = (
            # Lock only the run row. PostgreSQL rejects FOR UPDATE when it is
            # propagated to nullable relations introduced by select_related().
            ChannelPublicationRun.objects.select_for_update(of=("self",))
            .select_related("connection__organization", "publication__page")
            .get(id=run_id)
        )
        if run.status not in {
            ChannelRunStatus.PENDING,
            ChannelRunStatus.RETRYING,
            ChannelRunStatus.RUNNING,
        }:
            return str(run.id)
        publication = ChannelPublication.objects.select_for_update().get(id=run.publication_id)
        run.status = ChannelRunStatus.RUNNING
        run.started_at = run.started_at or timezone.now()
        run.next_retry_at = None
        run.save(update_fields=["status", "started_at", "next_retry_at", "updated_at"])

    connection = run.connection
    provider = get_channel_provider(connection.provider_key)
    try:
        if run.operation == ChannelRunOperation.UNPUBLISH:
            result = provider.unpublish(
                config=connection.config or {},
                credentials=connection_credentials(connection),
                external_id=publication.external_id,
                idempotency_key=str(run.id),
            )
            for item in publication.items.all():
                if item.external_id:
                    provider.unpublish(
                        config=connection.config or {},
                        credentials=connection_credentials(connection),
                        external_id=item.external_id,
                        idempotency_key=f"{run.id}:{item.id}",
                    )
            now = timezone.now()
            publication.status = ChannelPublicationStatus.UNPUBLISHED
            publication.unpublished_at = now
            publication.unpublished_by = run.actor
            publication.error_code = ""
            publication.error_message = ""
            publication.save(
                update_fields=[
                    "status",
                    "unpublished_at",
                    "unpublished_by",
                    "error_code",
                    "error_message",
                    "updated_at",
                ]
            )
            publication.items.update(
                status=ChannelItemStatus.UNPUBLISHED,
                unpublished_at=now,
                unpublished_by=run.actor,
                error_code="",
                error_message="",
            )
        else:
            built = build_channel_content(
                connection=connection,
                page=publication.page,
                language=publication.language,
            )
            if not built["valid"]:
                raise ChannelProviderError(
                    "Channel content validation failed",
                    code="CONTENT_INVALID",
                    field_errors={
                        f"{item['product_id']}:{item['field']}": item["message"]
                        for item in built["errors"]
                    },
                )
            content = built["content"]
            credentials = connection_credentials(connection)
            provider.validate(
                config=connection.config or {},
                credentials=credentials,
                content=content,
            )
            provider_method = (
                provider.publish
                if run.operation == ChannelRunOperation.PUBLISH
                else provider.update
            )
            kwargs = {
                "config": connection.config or {},
                "credentials": credentials,
                "content": content,
                "idempotency_key": str(run.id),
            }
            if run.operation == ChannelRunOperation.UPDATE:
                kwargs["external_id"] = publication.external_id
            result = provider_method(**kwargs)
            now = timezone.now()
            review_pending = result.get("status") == "REVIEW_PENDING"
            publication.external_id = result["external_id"]
            publication.status = (
                ChannelPublicationStatus.REVIEW_PENDING
                if review_pending
                else ChannelPublicationStatus.PUBLISHED
            )
            publication.content_hash = built["content_hash"]
            publication.error_code = ""
            publication.error_message = ""
            publication.updated_by = run.actor
            if run.operation == ChannelRunOperation.PUBLISH:
                publication.published_at = now
                publication.published_by = run.actor
            else:
                publication.channel_updated_at = now
            publication.save()
            existing = {
                str(item.product_id): item for item in publication.items.select_related("product")
            }
            active_product_ids = set()
            for item_content in content["products"]:
                product_id = item_content["product_id"]
                active_product_ids.add(product_id)
                item, _ = ChannelPublicationItem.objects.get_or_create(
                    organization=publication.organization,
                    publication=publication,
                    product_id=product_id,
                    language=publication.language,
                )
                item_result = _item_external_id(
                    provider,
                    connection,
                    run,
                    item_content,
                    run.operation,
                    current=item.external_id,
                )
                item.external_id = item_result["external_id"]
                item.status = (
                    ChannelItemStatus.REVIEW_PENDING
                    if item_result.get("status") == "REVIEW_PENDING"
                    else ChannelItemStatus.PUBLISHED
                )
                item.content_hash = item_content["content_hash"]
                item.version = publication.version
                item.error_code = ""
                item.error_message = ""
                if run.operation == ChannelRunOperation.PUBLISH:
                    item.published_at = now
                    item.published_by = run.actor
                else:
                    item.channel_updated_at = now
                    item.updated_by = run.actor
                item.save()
            for product_id, item in existing.items():
                if product_id not in active_product_ids:
                    item.status = ChannelItemStatus.OUTDATED
                    item.save(update_fields=["status", "updated_at"])

        run.status = (
            ChannelRunStatus.REVIEW_PENDING
            if publication.status == ChannelPublicationStatus.REVIEW_PENDING
            else ChannelRunStatus.SUCCEEDED
        )
        run.result = json_safe(result)
        run.content_hash = publication.content_hash
        run.external_id = publication.external_id
        run.attempt_count += 1
        run.error_code = ""
        run.error_message = ""
        run.finished_at = timezone.now()
        run.save()
    except Exception as error:
        run.refresh_from_db()
        publication.refresh_from_db()
        _fail_or_retry(run, publication, error)
    return str(run.id)


@shared_task
def process_channel_callback(inbox_id):
    inbox = ChannelCallbackInbox.objects.select_related(
        "connection__organization", "publication"
    ).get(id=inbox_id)
    if inbox.status in {CallbackInboxStatus.PROCESSED, CallbackInboxStatus.IGNORED}:
        return str(inbox.id)
    publication = inbox.publication
    if publication is None:
        publication = ChannelPublication.objects.filter(
            connection=inbox.connection,
            external_id=str(inbox.payload.get("external_id", "")),
        ).first()
    if publication is None:
        inbox.status = CallbackInboxStatus.FAILED
        inbox.error_code = "PUBLICATION_NOT_FOUND"
        inbox.error_message = "Callback does not match a publication"
        inbox.processed_at = timezone.now()
        inbox.save()
        return str(inbox.id)
    if publication.last_callback_at and inbox.occurred_at <= publication.last_callback_at:
        inbox.publication = publication
        inbox.status = CallbackInboxStatus.IGNORED
        inbox.error_code = "OUT_OF_ORDER"
        inbox.processed_at = timezone.now()
        inbox.save()
        AuditLog.objects.create(
            organization=inbox.organization,
            action="channel_callback.ignored",
            entity_type="ChannelCallbackInbox",
            entity_id=inbox.id,
            after={"classification": "OUT_OF_ORDER", "event_id": inbox.event_id},
        )
        return str(inbox.id)

    channel_status = str(inbox.payload.get("status", "")).upper()
    mapping = {
        "APPROVED": ChannelPublicationStatus.PUBLISHED,
        "PUBLISHED": ChannelPublicationStatus.PUBLISHED,
        "REJECTED": ChannelPublicationStatus.FAILED,
        "FAILED": ChannelPublicationStatus.FAILED,
        "UNPUBLISHED": ChannelPublicationStatus.UNPUBLISHED,
    }
    if channel_status not in mapping:
        inbox.status = CallbackInboxStatus.FAILED
        inbox.error_code = "UNSUPPORTED_CALLBACK_STATUS"
        inbox.processed_at = timezone.now()
        inbox.save()
        return str(inbox.id)
    previous_status = publication.status
    publication.status = mapping[channel_status]
    publication.last_callback_at = inbox.occurred_at
    publication.error_code = (
        str(inbox.payload.get("error_code", "CHANNEL_REJECTED"))
        if publication.status == ChannelPublicationStatus.FAILED
        else ""
    )
    publication.error_message = str(inbox.payload.get("error_message", ""))
    publication.save()
    AuditLog.objects.create(
        organization=publication.organization,
        action="channel_callback.applied",
        entity_type="ChannelPublication",
        entity_id=publication.id,
        before={"status": previous_status},
        after={
            "status": publication.status,
            "event_id": inbox.event_id,
            "occurred_at": inbox.occurred_at.isoformat(),
        },
    )
    item_status = {
        ChannelPublicationStatus.PUBLISHED: ChannelItemStatus.PUBLISHED,
        ChannelPublicationStatus.FAILED: ChannelItemStatus.FAILED,
        ChannelPublicationStatus.UNPUBLISHED: ChannelItemStatus.UNPUBLISHED,
    }[publication.status]
    publication.items.update(
        status=item_status,
        error_code=publication.error_code,
        error_message=publication.error_message,
    )
    ChannelPublicationRun.objects.create(
        organization=publication.organization,
        connection=publication.connection,
        publication=publication,
        page=publication.page,
        language=publication.language,
        external_id=publication.external_id,
        operation=ChannelRunOperation.CALLBACK,
        status=(
            ChannelRunStatus.FAILED
            if publication.status == ChannelPublicationStatus.FAILED
            else ChannelRunStatus.SUCCEEDED
        ),
        result=json_safe(inbox.payload),
        started_at=timezone.now(),
        finished_at=timezone.now(),
    )
    inbox.publication = publication
    inbox.status = CallbackInboxStatus.PROCESSED
    inbox.error_code = ""
    inbox.error_message = ""
    inbox.processed_at = timezone.now()
    inbox.save()
    return str(inbox.id)
