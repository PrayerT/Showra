import json
import uuid

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from domains.accounts.models import Organization
from domains.common.api import json_safe
from domains.integrations.automation import (
    complete_inventory_sync,
    connection_credentials,
)
from domains.integrations.models import (
    ExternalSystemConnection,
    IntegrationSyncRun,
    SyncRunStatus,
    SyncRunType,
)
from domains.integrations.providers import get_inventory_provider
from domains.integrations.providers.base import InventoryProviderError
from domains.integrations.secret_store import SecretStoreError
from domains.integrations.services import auto_map_exact_skus


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _organization(value):
    organization_id = _uuid(value)
    query = {"id": organization_id} if organization_id else {"slug": value}
    try:
        return Organization.objects.get(**query)
    except Organization.DoesNotExist as error:
        raise CommandError(f"找不到组织：{value}") from error


def _connection(organization, value):
    connection_id = _uuid(value)
    query = {"id": connection_id} if connection_id else {"name": value}
    try:
        return ExternalSystemConnection.objects.get(organization=organization, **query)
    except ExternalSystemConnection.DoesNotExist as error:
        raise CommandError(f"组织 {organization.slug} 中找不到连接：{value}") from error


def _validate_pull_payload(payload):
    if not isinstance(payload, dict):
        raise CommandError("InvenTree inventory.pull 返回值必须是对象。")
    records = payload.get("records")
    if not isinstance(records, list):
        raise CommandError("InvenTree inventory.pull 返回值缺少 records 数组。")
    return records


class Command(BaseCommand):
    help = "Check an InvenTree connection and synchronously pull inventory into Showra."

    def add_arguments(self, parser):
        parser.add_argument(
            "--organization",
            required=True,
            help="Showra organization slug or UUID.",
        )
        parser.add_argument(
            "--connection",
            required=True,
            help="ExternalSystemConnection name or UUID within the organization.",
        )
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument(
            "--check-only",
            action="store_true",
            help="Run health and warehouse discovery without pulling inventory.",
        )
        mode.add_argument(
            "--dry-run",
            action="store_true",
            help="Pull and validate inventory, then roll back all database changes.",
        )
        parser.add_argument(
            "--auto-map-sku",
            action="store_true",
            help=(
                "Create mappings only when an InvenTree external SKU exactly equals a Showra SKU."
            ),
        )

    def handle(self, *args, **options):
        organization = _organization(options["organization"])
        connection = _connection(organization, options["connection"])
        if connection.provider_key != "inventree":
            raise CommandError(
                f"连接 {connection.name} 使用 provider={connection.provider_key}，不是 inventree。"
            )

        try:
            provider = get_inventory_provider(connection.provider_key)
            credentials = connection_credentials(connection)
            health = provider.health(
                config=connection.config or {},
                credentials=credentials,
            )
            warehouses = provider.list_warehouses(
                config=connection.config or {},
                credentials=credentials,
            )
        except (InventoryProviderError, SecretStoreError) as error:
            code = getattr(error, "code", type(error).__name__)
            raise CommandError(f"InvenTree 连接检查失败 [{code}]：{error}") from error
        if not isinstance(health, dict) or health.get("healthy") is not True:
            raise CommandError("InvenTree 连接检查未返回 healthy=true。")

        summary = {
            "organization": organization.slug,
            "connection": connection.name,
            "connection_id": str(connection.id),
            "provider": connection.provider_key,
            "health": health,
            "warehouses": warehouses,
        }
        if options["check_only"]:
            summary["mode"] = "CHECK_ONLY"
            self.stdout.write(json.dumps(json_safe(summary), ensure_ascii=False, sort_keys=True))
            return

        busy = connection.sync_runs.filter(
            status__in=[SyncRunStatus.RUNNING, SyncRunStatus.RETRYING]
        ).exists()
        if busy:
            raise CommandError("该连接已有同步任务正在运行或等待重试。")

        try:
            pulled = provider.pull_inventory(
                config=connection.config or {},
                credentials=credentials,
                cursor=connection.cursor,
            )
            records = _validate_pull_payload(pulled)
            with transaction.atomic():
                run = IntegrationSyncRun.objects.create(
                    organization=organization,
                    connection=connection,
                    type=SyncRunType.PROVIDER_PULL,
                    status=SyncRunStatus.RUNNING,
                )
                auto_mappings_created = (
                    auto_map_exact_skus(
                        connection=connection,
                        records=records,
                    )
                    if options["auto_map_sku"]
                    else 0
                )
                result = complete_inventory_sync(
                    run=run,
                    payloads=records,
                    next_cursor=pulled.get("next_cursor"),
                    replace_existing=bool(pulled.get("full_snapshot", False)),
                )
                if options["dry_run"]:
                    transaction.set_rollback(True)
        except (InventoryProviderError, SecretStoreError) as error:
            code = getattr(error, "code", type(error).__name__)
            raise CommandError(f"InvenTree 库存拉取失败 [{code}]：{error}") from error

        summary.update(
            {
                "mode": "DRY_RUN" if options["dry_run"] else "SYNC",
                "pulled_records": len(records),
                "auto_mappings_created": auto_mappings_created,
                "has_more": bool(pulled.get("has_more", False)),
                "result": result,
            }
        )
        self.stdout.write(json.dumps(json_safe(summary), ensure_ascii=False, sort_keys=True))
