import asyncio
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from temporalio.api.workflowservice.v1 import DescribeNamespaceRequest
from temporalio.service import RPCError

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.runtime import connect_runtime_client


class Command(BaseCommand):
    help = "Connect to Temporal and verify the configured Growth namespace."

    def handle(self, *args: object, **options: object) -> None:
        try:
            settings = RuntimeConnectionSettings.from_environment()
            asyncio.run(self._check(settings))
        except (RuntimeConfigurationError, RPCError, OSError, RuntimeError) as exc:
            raise CommandError(f"Growth runtime check failed: {exc}") from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Growth runtime ready namespace={settings.namespace} "
                f"task_queue={settings.task_queue}"
            )
        )

    @staticmethod
    async def _check(settings: RuntimeConnectionSettings) -> None:
        client = await connect_runtime_client(settings)
        response = await client.workflow_service.describe_namespace(
            DescribeNamespaceRequest(namespace=settings.namespace),
            retry=False,
            timeout=timedelta(seconds=5),
        )
        if response.namespace_info.name != settings.namespace:
            raise RuntimeError("Temporal returned a different namespace")
