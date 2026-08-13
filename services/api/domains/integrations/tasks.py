from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .automation import (
    complete_inventory_sync,
    evaluate_inventory_alerts,
    pull_provider_inventory,
)
from .models import (
    ExternalSystemConnection,
    IntegrationSyncRun,
    IntegrationWebhookInbox,
    SyncRunStatus,
    SyncRunType,
)
from .providers.base import InventoryProviderError


def _record_failure(run, error):
    connection = run.connection
    now = timezone.now()
    connection.retry_count += 1
    connection.last_error_at = now
    connection.last_error_code = str(getattr(error, "code", type(error).__name__))[:80]
    connection.last_health = {
        "healthy": False,
        "error_code": connection.last_error_code,
        "checked_at": now.isoformat(),
    }
    retryable = isinstance(error, InventoryProviderError) and error.retryable
    if retryable and connection.retry_count < 3:
        delay_seconds = 60 * (2 ** (connection.retry_count - 1))
        connection.next_retry_at = now + timedelta(seconds=delay_seconds)
        run.status = SyncRunStatus.RETRYING
        run.error_summary = {
            "code": connection.last_error_code,
            "message": str(error),
            "retry_count": connection.retry_count,
        }
        run.save(update_fields=["status", "error_summary", "updated_at"])
        connection.save(
            update_fields=[
                "retry_count",
                "last_error_at",
                "last_error_code",
                "next_retry_at",
                "last_health",
                "updated_at",
            ]
        )
        sync_inventory_connection.apply_async(args=[str(run.id)], countdown=delay_seconds)
        return
    connection.status = "ERROR"
    connection.next_retry_at = None
    connection.save(
        update_fields=[
            "status",
            "retry_count",
            "last_error_at",
            "last_error_code",
            "next_retry_at",
            "last_health",
            "updated_at",
        ]
    )
    run.status = SyncRunStatus.FAILED
    run.error_summary = {"code": connection.last_error_code, "message": str(error)}
    run.finished_at = now
    run.save(update_fields=["status", "error_summary", "finished_at", "updated_at"])
    evaluate_inventory_alerts(connection, connection_failed=True)


@shared_task
def sync_inventory_connection(run_id):
    run = IntegrationSyncRun.objects.select_related("connection__organization").get(id=run_id)
    if run.status not in {SyncRunStatus.RUNNING, SyncRunStatus.RETRYING}:
        return str(run.id)
    try:
        result = pull_provider_inventory(run.connection)
        complete_inventory_sync(
            run=run,
            payloads=result.get("records", []),
            next_cursor=result.get("next_cursor"),
            replace_existing=bool(result.get("full_snapshot", False)),
        )
    except Exception as error:
        _record_failure(run, error)
    return str(run.id)


@shared_task
def process_inventory_webhook(inbox_id):
    inbox = IntegrationWebhookInbox.objects.select_related("run__connection").get(id=inbox_id)
    if inbox.status in {"PROCESSED", "FAILED"}:
        return str(inbox.id)
    try:
        records = inbox.payload.get("inventory", [])
        complete_inventory_sync(
            run=inbox.run,
            payloads=records,
            next_cursor=inbox.payload.get("cursor"),
        )
        inbox.status = "PROCESSED"
        inbox.error_code = ""
    except Exception as error:
        inbox.status = "FAILED"
        inbox.error_code = str(getattr(error, "code", type(error).__name__))[:80]
        _record_failure(inbox.run, error)
    inbox.save(update_fields=["status", "error_code", "updated_at"])
    return str(inbox.id)


@shared_task
def run_scheduled_inventory_syncs():
    now = timezone.now()
    connections = ExternalSystemConnection.objects.filter(
        status="ACTIVE",
        schedule_enabled=True,
        next_scheduled_at__lte=now,
    )
    created = 0
    for connection in connections:
        with transaction.atomic():
            locked = ExternalSystemConnection.objects.select_for_update().get(id=connection.id)
            busy = locked.sync_runs.filter(
                status__in=[SyncRunStatus.RUNNING, SyncRunStatus.RETRYING]
            ).exists()
            locked.next_scheduled_at = now + timedelta(minutes=locked.schedule_interval_minutes)
            locked.save(update_fields=["next_scheduled_at", "updated_at"])
            if busy:
                continue
            run = IntegrationSyncRun.objects.create(
                organization=locked.organization,
                connection=locked,
                type=SyncRunType.PROVIDER_PULL,
                status=SyncRunStatus.RUNNING,
            )
            transaction.on_commit(
                lambda run_id=str(run.id): sync_inventory_connection.delay(run_id)
            )
            created += 1
    return created


@shared_task
def evaluate_inventory_connection_alerts():
    for connection in ExternalSystemConnection.objects.filter(status__in=["ACTIVE", "ERROR"]):
        evaluate_inventory_alerts(
            connection,
            connection_failed=connection.status == "ERROR",
        )
