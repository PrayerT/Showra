"""Run a root-only Worker for one known pinned Supervisor build history."""

from __future__ import annotations

import asyncio
import signal
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from growth_runtime.config import RuntimeConfigurationError, RuntimeConnectionSettings
from growth_runtime.live_research_supervisor_compatibility_runtime import (
    LiveResearchCompatibilityConfigurationError,
    build_live_research_supervisor_compatibility_worker_v1,
    connect_live_research_supervisor_compatibility_client_v1,
    require_pinned_supervisor_build_id_v1,
)
from growth_runtime.live_research_supervisor_names import (
    LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1,
    LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
)
from growth_runtime.live_shadow_names import LIVE_SHADOW_NAMESPACE_V1


class Command(BaseCommand):
    help = (
        "Run a temporary root-only LIVE research compatibility Worker for an "
        "explicit historical pinned build. It registers one Supervisor Workflow, "
        "zero Activities, and no business Provider or Django persistence port."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--build-id",
            required=True,
            help="Exact historical live-research-supervisor-v1-<16 hex> build ID.",
        )

    def handle(self, *args: object, **options: object) -> None:
        try:
            build_id = require_pinned_supervisor_build_id_v1(options.get("build_id"))
            configured = RuntimeConnectionSettings.from_environment()
            runtime_settings = RuntimeConnectionSettings(
                address=configured.address,
                namespace=LIVE_SHADOW_NAMESPACE_V1,
                task_queue=LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1,
            )
        except (
            LiveResearchCompatibilityConfigurationError,
            RuntimeConfigurationError,
        ) as exc:
            raise CommandError(str(exc)) from exc

        # Never print the Temporal address, environment values, or credentials.
        self.stdout.write(
            "Starting root-only LIVE research compatibility Worker "
            f"namespace={LIVE_SHADOW_NAMESPACE_V1} "
            f"task_queue={LIVE_RESEARCH_SUPERVISOR_TASK_QUEUE_V1} "
            f"deployment={LIVE_RESEARCH_SUPERVISOR_DEPLOYMENT_NAME_V1} "
            f"build_id={build_id} workflows=1 activities=0 "
            "child_workflows=0 model_execution=0 provider_clients=0 "
            "django_ports=0 database_writes=0 customer_side_effects=0"
        )
        try:
            asyncio.run(self._run(runtime_settings, build_id=build_id))
        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Root-only compatibility Worker stopped."))

    @staticmethod
    async def _run(
        runtime_settings: RuntimeConnectionSettings,
        *,
        build_id: str,
    ) -> None:
        client = await connect_live_research_supervisor_compatibility_client_v1(
            address=runtime_settings.address,
            namespace=runtime_settings.namespace,
        )
        worker = build_live_research_supervisor_compatibility_worker_v1(
            client,
            build_id=build_id,
            task_queue=runtime_settings.task_queue,
        )
        await _run_worker_until_signal(worker)


async def _run_worker_until_signal(worker: Any) -> None:
    """Drain one root poller on SIGINT/SIGTERM and fail if it exits early."""

    loop = asyncio.get_running_loop()
    shutdown_requested = asyncio.Event()
    installed_signals: list[signal.Signals] = []
    for process_signal in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(process_signal, shutdown_requested.set)
        except (NotImplementedError, RuntimeError):
            continue
        installed_signals.append(process_signal)

    worker_task = asyncio.create_task(worker.run())
    shutdown_task = asyncio.create_task(shutdown_requested.wait())
    try:
        done, _ = await asyncio.wait(
            {worker_task, shutdown_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        shutdown_won = shutdown_task in done
        await worker.shutdown()
        result = await asyncio.gather(worker_task, return_exceptions=True)
        if isinstance(result[0], BaseException):
            raise result[0]
        if not shutdown_won:
            raise RuntimeError("root-only LIVE research compatibility poller exited unexpectedly")
    finally:
        shutdown_task.cancel()
        await asyncio.gather(shutdown_task, return_exceptions=True)
        if not worker_task.done():
            worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)
        for process_signal in installed_signals:
            loop.remove_signal_handler(process_signal)


__all__ = ["Command"]
